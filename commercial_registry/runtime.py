"""Small local helpers; this pipeline does not import the other pipelines."""

import hashlib
import json
import logging
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class RegistryError(ValueError):
    """Messages contain only safe operational details, never source records."""


def now():
    return datetime.now(timezone.utc).isoformat()


def fingerprint(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_entities(path):
    # Open UMIS read-only. The original identifiers and leading zeros are preserved.
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
        rows = db.execute('SELECT entity_id, entity_uin FROM entities ORDER BY entity_id').fetchall()
    db.close()
    if not rows or len({r[0] for r in rows}) != len(rows):
        raise RegistryError('The UMIS entity list is empty or contains duplicate IDs.')
    entities = []
    for entity_id, uin in rows:
        if not isinstance(entity_id, str) or not entity_id:
            raise RegistryError('The UMIS entity list contains an invalid entity ID.')
        identifier = uin.strip() if isinstance(uin, str) else ''
        # This is a synthetic-data eligibility filter, not official identity validation.
        if not identifier:
            identifier, status = None, 'missing_identifier'
        elif not re.fullmatch(r'(?:[0-9]{9}|[0-9]{13})', identifier):
            identifier, status = None, 'unsupported_identifier'
        else:
            status = 'eligible'
        entities.append((entity_id, identifier, status))
    return entities


@contextmanager
def run_log(database, pipeline, details):
    # Keep separate, sanitised run receipts; never log response bodies or exceptions.
    folder = database.parent / 'runs' / (datetime.now().strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True, exist_ok=False)
    logger = logging.getLogger(pipeline + '.' + folder.name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.FileHandler(folder / 'pipeline.log', encoding='utf-8')
    formatter = logging.Formatter('%(asctime)sZ %(levelname)s %(message)s')
    import time
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    manifest = {'pipeline': pipeline, 'run_id': folder.name, 'started_at': now(),
                'mode': 'synthetic', 'database': str(database.resolve()),
                'status': 'running', **details}
    logger.info('START synthetic run %s', folder.name)
    try:
        yield manifest, logger
        manifest['status'] = 'success'
    except Exception:
        manifest['status'] = 'failed'
        manifest['error'] = 'Run failed; uncommitted database changes were rolled back. No response details retained.'
        logger.error('%s', manifest['error'])
        raise
    finally:
        manifest['finished_at'] = now()
        (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
        logger.info('FINISH status=%s', manifest['status'])
        logger.removeHandler(handler)
        handler.close()


@contextmanager
def transaction(database, schema_file):
    # SQLite serialises writers. Commit the whole requested batch, or none of it.
    db = sqlite3.connect(database, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        current_id = db.execute('PRAGMA application_id').fetchone()[0]
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if (current_id != 1163218259 or db.execute('PRAGMA user_version').fetchone()[0] != 2
                or not {'entities', 'projects', 'contract_records'} <= tables):
            raise RegistryError('Prepare the shared database first: python3 -m shared_database')
        # Execute our simple schema without executescript, which would commit early.
        for statement in schema_file.read_text(encoding='utf-8').split(';'):
            if statement.strip():
                db.execute(statement)
        # Older databases gain the new field without rebuilding their saved profiles.
        columns = {row[1] for row in db.execute('PRAGMA table_info(commercial_profiles)')}
        if 'subject_of_activity' not in columns:
            db.execute('ALTER TABLE commercial_profiles ADD COLUMN subject_of_activity TEXT')
        db.execute('PRAGMA application_id = 1163218259')
        db.execute('PRAGMA user_version = 2')
        yield db
        if db.execute('PRAGMA foreign_key_check').fetchone():
            raise RegistryError('A registry row has no matching entity.')
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RegistryError('SQLite integrity validation failed.')
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def save_row(db, table, row, keys):
    # All column names come from our own allowlisted row, not source payloads.
    columns = list(row)
    updates = ', '.join(f'{c}=excluded.{c}' for c in columns if c not in keys)
    sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) ON CONFLICT ({','.join(keys)}) DO UPDATE SET {updates}"
    db.execute(sql, [row[c] for c in columns])
