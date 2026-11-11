"""Refresh UMIS tables without replacing the file that holds employment history."""

import argparse
import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from eumis.project_links import create_views

ROOT = Path(__file__).resolve().parent.parent
APPLICATION_ID = 1163218259
UMIS_TABLES = ('entities', 'projects', 'contract_records')
REGISTRIES = {'commercial_profiles': 'commercial_registry',
              'employment_snapshots': 'employment_registry'}


def open_input(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)


def preserve_entity(db, entity_id, identifier):
    # Older history may refer to an entity no longer present in the current UMIS extract.
    # Keep its known identifier; leave unknown names and locations empty.
    db.execute('INSERT INTO entities (entity_id, entity_uin) VALUES (?,?) '
               'ON CONFLICT(entity_id) DO NOTHING', (entity_id, identifier))


def create_registry(db, table):
    schema = (ROOT / REGISTRIES[table] / 'schema.sql').read_text()
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    columns = [row[1] for row in db.execute(f'PRAGMA table_info({table})')]
    links = db.execute(f'PRAGMA foreign_key_list({table})').fetchall()
    linked = any(row[2:5] == ('entities', 'entity_id', 'entity_id') for row in links)
    needs_migration = exists and (not linked or (table == 'commercial_profiles' and 'capital_amount' not in columns))
    if needs_migration:
        for entity_id, identifier in db.execute(f'SELECT DISTINCT entity_id, registry_identifier FROM {table}').fetchall():
            preserve_entity(db, entity_id, identifier)
        # Rebuild only this table inside the refresh transaction; every existing value is retained.
        temporary = table + '_new'
        db.execute(schema.split(';')[0].replace(table, temporary, 1))
        selected = ','.join(columns)
        db.execute(f'INSERT INTO {temporary} ({selected}) SELECT {selected} FROM {table}')
        db.execute(f'DROP TABLE {table}')
        db.execute(f'ALTER TABLE {temporary} RENAME TO {table}')
    for statement in schema.split(';'):
        if statement.strip():
            db.execute(statement)

    # Keep the shared upgrade command compatible with profiles created before activity text.
    if table == 'commercial_profiles':
        from commercial_registry.activity import backfill_activities
        backfill_activities(db)


def import_history(db, path, table):
    # Import the previous files once, keeping counts and dates exactly as stored.
    if not path.exists():
        return 0
    old = open_input(path)
    try:
        old.row_factory = sqlite3.Row
        columns = [row[1] for row in db.execute(f'PRAGMA table_info({table})')]
        placeholders = ','.join('?' for _ in columns)
        count = 0
        for record in old.execute(f'SELECT * FROM {table}'):
            row = dict(record)
            for name in ('lookup_status', 'snapshot_status'):
                if row.get(name) == 'synthetic_ok':
                    row[name] = 'ok'
            if row.get('privacy_status') == 'synthetic_only':
                row['privacy_status'] = 'available'
            preserve_entity(db, row['entity_id'], row['registry_identifier'])
            db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                       [row.get(name) for name in columns])
            count += 1
        return count
    finally:
        old.close()


def refresh(source, output, commercial=None, employment=None):
    source, output = source.resolve(), output.resolve()
    if source == output:
        raise ValueError('Keep the UMIS staging file separate from the shared output.')
    output.parent.mkdir(parents=True, exist_ok=True)
    incoming = open_input(source)
    db = sqlite3.connect(output, timeout=30)
    try:
        # Hold a consistent input snapshot and one transaction for the entire refresh.
        incoming.execute('BEGIN')
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if existing and db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
            raise ValueError('The output is not a shared pipeline database. Choose a new output file.')
        for table in UMIS_TABLES:
            schema = incoming.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not schema:
                raise ValueError(f'The UMIS input has no {table} table.')
            if table not in existing:
                db.execute(schema[0])
            expected = incoming.execute(f'PRAGMA table_info({table})').fetchall()
            actual = db.execute(f'PRAGMA table_info({table})').fetchall()
            additions = expected[len(actual):]
            if (table == 'entities' and additions and expected[:len(actual)] == actual
                    and all(column[1] in ('company_legal_status', 'company_legal_status_review')
                            and column[2] == 'TEXT' for column in additions)):
                for column in additions:
                    db.execute(f'ALTER TABLE entities ADD COLUMN {column[1]} TEXT')
                actual = db.execute('PRAGMA table_info(entities)').fetchall()
            if actual != expected:
                raise ValueError(f'The {table} schema changed; review it before refreshing.')
        if incoming.execute('SELECT count(*) FROM entities').fetchone()[0] == 0:
            raise ValueError('Refusing to refresh from an empty UMIS entity list.')
        if incoming.execute('PRAGMA foreign_key_check').fetchone():
            raise sqlite3.IntegrityError('The UMIS input contains broken relationships.')
        # Replace current projects and contracts, but retain the entity catalogue for history.
        for table in ('contract_records', 'projects'):
            db.execute(f'DELETE FROM {table}')
        rows = incoming.execute('SELECT * FROM entities')
        columns = [column[0] for column in rows.description]
        marks = ','.join('?' for _ in columns)
        updates = ','.join(f'{name}=excluded.{name}' for name in columns if name != 'entity_id')
        db.executemany(f"INSERT INTO entities ({','.join(columns)}) VALUES ({marks}) "
                       f'ON CONFLICT(entity_id) DO UPDATE SET {updates}', rows)
        for table in ('projects', 'contract_records'):
            rows = incoming.execute(f'SELECT * FROM {table}')
            marks = ','.join('?' for _ in rows.description)
            db.executemany(f'INSERT INTO {table} VALUES ({marks})', rows)
        for (sql,) in incoming.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"):
            db.execute(sql.replace('CREATE INDEX ', 'CREATE INDEX IF NOT EXISTS ', 1))
        # Roles and scope are defined with the UMIS data, then rebuilt over the refreshed tables.
        create_views(db)
        imported = {}
        for table, path in (('commercial_profiles', commercial), ('employment_snapshots', employment)):
            create_registry(db, table)
            if table not in existing and path is not None:
                imported[table] = import_history(db, path, table)
        if db.execute('PRAGMA foreign_key_check').fetchone() or db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Shared database validation failed.')
        db.execute(f'PRAGMA application_id={APPLICATION_ID}')
        db.execute('PRAGMA user_version=2')
        counts = {table: db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                  for table in (*UMIS_TABLES, *REGISTRIES)}
        db.commit()
        return {'counts': counts, 'imported': imported}
    except BaseException:
        db.rollback()
        raise
    finally:
        incoming.close()
        db.close()


def upgrade(output):
    # Without a new extract, upgrade the existing shared file in place.
    # mode=rw prevents accidentally creating an empty file when no dataset exists yet.
    db = sqlite3.connect(output.resolve().as_uri() + '?mode=rw', uri=True, timeout=30)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        if db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
            raise ValueError('The output is not a shared pipeline database.')
        for table in REGISTRIES:
            create_registry(db, table)
        create_views(db)
        if db.execute('PRAGMA foreign_key_check').fetchone() or db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Shared database validation failed.')
        counts = {table: db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                  for table in (*UMIS_TABLES, *REGISTRIES)}
        db.execute('PRAGMA user_version=2')
        db.commit()
        return {'counts': counts, 'imported': {}}
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Refresh the shared SQLite file while retaining registry history.')
    parser.add_argument('--umis-db', type=Path, help='Optional fresh UMIS extract to merge; otherwise check and upgrade the shared file')
    parser.add_argument('--database', type=Path, default=ROOT / 'data/combined.sqlite')
    parser.add_argument('--commercial-history', type=Path,
                        default=ROOT / 'data/synthetic/commercial/commercial.sqlite')
    parser.add_argument('--employment-history', type=Path,
                        default=ROOT / 'data/synthetic/employment/employment.sqlite')
    parser.add_argument('--no-history-import', action='store_true',
                        help='Create tables without importing older separate registry files')
    args = parser.parse_args(argv)
    args.database.parent.mkdir(parents=True, exist_ok=True)
    # One short log beside the database records refreshes and the initial history import.
    logger = logging.getLogger('shared_database')
    handler = logging.FileHandler(args.database.parent / 'shared_database.log', encoding='utf-8')
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    timestamp = datetime.now(timezone.utc).isoformat()
    try:
        if args.umis_db is None:
            result = upgrade(args.database)
        else:
            result = refresh(args.umis_db, args.database,
                             None if args.no_history_import else args.commercial_history,
                             None if args.no_history_import else args.employment_history)
        logger.info('%s SUCCESS %s', timestamp, json.dumps(result))
        print(f'Shared database ready: {args.database}\nRows: {result["counts"]}')
        return 0
    except (ValueError, sqlite3.Error, OSError):
        logger.error('%s FAILED; database changes rolled back. Check paths, schemas and input integrity.', timestamp)
        print('Shared database refresh failed. Run the full pipeline to create it first, or check paths, schemas and input integrity. Previous tables were preserved.')
        return 1
    finally:
        logger.removeHandler(handler)
        handler.close()


if __name__ == '__main__':
    raise SystemExit(main())
