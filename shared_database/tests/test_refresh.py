"""Check that UMIS refreshes cannot erase saved registry history."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from shared_database.__main__ import refresh, upgrade
from commercial_registry.pipeline import main as commercial
from employment_registry.pipeline import main as employment


class SharedDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source, self.output = self.root/'umis.sqlite', self.root/'combined.sqlite'
        with sqlite3.connect(self.source) as db:
            db.executescript('''
                CREATE TABLE entities (entity_id TEXT PRIMARY KEY, entity_uin TEXT,
                    entity_name TEXT, entity_municipality TEXT, entity_address TEXT);
                CREATE TABLE projects (project_id TEXT PRIMARY KEY, beneficiary_entity_id TEXT REFERENCES entities(entity_id));
                CREATE TABLE contract_records (record_id INTEGER PRIMARY KEY, project_id TEXT REFERENCES projects(project_id));
                INSERT INTO entities VALUES ('one','000000001','UMIS name','UMIS municipality','UMIS address');
                INSERT INTO projects VALUES ('project','one');
                INSERT INTO contract_records VALUES (1,'project');
            ''')
        db.close()
        refresh(self.source, self.output)
        self.flags = ['--mode','synthetic','--umis-db',str(self.output),'--database',str(self.output)]
        self.assertEqual(commercial(self.flags), 0)
        self.assertEqual(employment(self.flags + ['--through','2023-02']), 0)

    def tearDown(self):
        self.temp.cleanup()

    def rows(self, table):
        with sqlite3.connect(self.output) as db:
            rows = db.execute(f'SELECT * FROM {table}').fetchall()
        db.close()
        return rows

    def test_refresh_updates_umis_and_preserves_both_registry_tables(self):
        profiles = self.rows('commercial_profiles')
        history = self.rows('employment_snapshots')
        with sqlite3.connect(self.source) as db:
            db.execute("UPDATE entities SET entity_name='Updated UMIS name'")
        db.close()
        refresh(self.source, self.output)
        self.assertEqual(self.rows('commercial_profiles'), profiles)
        self.assertEqual(self.rows('employment_snapshots'), history)
        self.assertEqual(self.rows('entities')[0][2], 'Updated UMIS name')
        self.assertEqual(commercial(self.flags), 0)
        self.assertEqual(self.rows('commercial_profiles')[0][2], 'Updated UMIS name')
        self.assertEqual(employment(self.flags + ['--through','2023-03']), 0)
        self.assertEqual(len(self.rows('employment_snapshots')), 3)
        self.assertEqual(self.rows('employment_snapshots')[:2], history)
        with sqlite3.connect(self.output) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0], 5)
        db.close()

    def test_invalid_umis_relationship_rolls_back_refresh(self):
        before = {table:self.rows(table) for table in ('entities','projects','employment_snapshots')}
        with sqlite3.connect(self.source) as db:
            db.execute("UPDATE projects SET beneficiary_entity_id='missing'")
        db.close()
        with self.assertRaises(sqlite3.IntegrityError):
            refresh(self.source, self.output)
        for table, rows in before.items():
            self.assertEqual(self.rows(table), rows)

    def test_legacy_history_is_imported_once_and_metadata_is_removed(self):
        legacy = self.root/'legacy.sqlite'
        with sqlite3.connect(self.output) as source, sqlite3.connect(legacy) as dest:
            source.backup(dest)
        source.close(); dest.close()
        with sqlite3.connect(legacy) as db:
            db.execute('ALTER TABLE employment_snapshots ADD COLUMN synthetic_seed INTEGER DEFAULT 2023')
            db.execute('ALTER TABLE employment_snapshots ADD COLUMN data_origin TEXT DEFAULT "synthetic"')
        db.close()
        target = self.root/'migrated.sqlite'
        result = refresh(self.source, target, employment=legacy)
        self.assertEqual(result['imported']['employment_snapshots'], 2)
        with sqlite3.connect(target) as db:
            self.assertEqual(db.execute('SELECT * FROM employment_snapshots').fetchall(), self.rows('employment_snapshots'))
            self.assertNotIn('synthetic_seed', [row[1] for row in db.execute('PRAGMA table_info(employment_snapshots)')])
        db.close()
        result = refresh(self.source, target, employment=legacy)
        self.assertEqual(result['imported'], {})
        self.assertEqual(result['counts']['employment_snapshots'], 2)

    def test_both_registry_foreign_keys_reject_orphans_and_parent_deletion(self):
        from commercial_registry.runtime import transaction as company_transaction
        from employment_registry.runtime import transaction as employment_transaction
        root = Path(__file__).resolve().parents[2]
        for table, package, transaction in (
            ('commercial_profiles', 'commercial_registry', company_transaction),
            ('employment_snapshots', 'employment_registry', employment_transaction),
        ):
            with transaction(self.output, root/package/'schema.sql') as db:
                self.assertEqual(db.execute('PRAGMA foreign_keys').fetchone()[0], 1)
                links = db.execute(f'PRAGMA foreign_key_list({table})').fetchall()
                self.assertTrue(any(tuple(row)[2:5] == ('entities','entity_id','entity_id') for row in links))
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(f"UPDATE {table} SET entity_id='orphan'")
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("DELETE FROM entities WHERE entity_id='one'")

    def test_disappearing_entities_keep_their_parent_and_history(self):
        history = self.rows('employment_snapshots')
        with sqlite3.connect(self.source) as db:
            db.execute('DELETE FROM contract_records')
            db.execute('DELETE FROM projects')
            db.execute('DELETE FROM entities')
            db.execute("INSERT INTO entities VALUES ('two','000000002','New entity',NULL,NULL)")
        db.close()
        refresh(self.source, self.output)
        self.assertEqual({row[0] for row in self.rows('entities')}, {'one','two'})
        self.assertEqual(self.rows('employment_snapshots'), history)
        with sqlite3.connect(self.output) as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
        db.close()

    def test_existing_unlinked_tables_are_migrated_without_losing_history(self):
        history = self.rows('employment_snapshots')
        with sqlite3.connect(self.output) as db:
            for table in ('commercial_profiles', 'employment_snapshots'):
                sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
                sql = sql.replace(' REFERENCES entities(entity_id) ON UPDATE CASCADE ON DELETE RESTRICT', '')
                if table == 'commercial_profiles':
                    sql = '\n'.join(line for line in sql.splitlines() if 'capital_' not in line)
                db.execute(sql.replace(table, table+'_old', 1))
                names = ','.join(row[1] for row in db.execute(f'PRAGMA table_info({table}_old)'))
                db.execute(f'INSERT INTO {table}_old ({names}) SELECT {names} FROM {table}')
                db.execute(f'DROP TABLE {table}')
                db.execute(f'ALTER TABLE {table}_old RENAME TO {table}')
            db.execute('PRAGMA user_version=1')
        db.close()
        refresh(self.source, self.output)
        self.assertEqual(self.rows('employment_snapshots'), history)
        with sqlite3.connect(self.output) as db:
            for table in ('commercial_profiles', 'employment_snapshots'):
                self.assertTrue(db.execute(f'PRAGMA foreign_key_list({table})').fetchall())
            self.assertIsNone(db.execute('SELECT capital_amount FROM commercial_profiles').fetchone()[0])
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
        db.close()
        refresh(self.source, self.output)
        self.assertEqual(self.rows('employment_snapshots'), history)

    def test_upgrade_uses_only_the_shared_database(self):
        before = {table:self.rows(table) for table in
                  ('entities','projects','contract_records','commercial_profiles','employment_snapshots')}
        self.source.unlink()
        result = upgrade(self.output)
        self.assertEqual(result['counts']['employment_snapshots'], 2)
        for table, rows in before.items():
            self.assertEqual(self.rows(table), rows)

    def test_upgrade_does_not_create_an_empty_database(self):
        missing = self.root/'missing.sqlite'
        with self.assertRaises(sqlite3.OperationalError):
            upgrade(missing)
        self.assertFalse(missing.exists())

    def test_activity_column_upgrade_preserves_existing_profiles_and_history(self):
        history = self.rows('employment_snapshots')
        with sqlite3.connect(self.output) as db:
            db.execute('ALTER TABLE commercial_profiles DROP COLUMN subject_of_activity')
            fields = [row[1] for row in db.execute('PRAGMA table_info(commercial_profiles)')]
            before = db.execute('SELECT * FROM commercial_profiles').fetchall()
        upgrade(self.output)
        upgrade(self.output)
        with sqlite3.connect(self.output) as db:
            self.assertEqual(db.execute(f'SELECT {",".join(fields)} FROM commercial_profiles').fetchall(), before)
            self.assertIsNone(db.execute('SELECT subject_of_activity FROM commercial_profiles').fetchone()[0])
        self.assertEqual(self.rows('employment_snapshots'), history)

    def test_replacing_the_staging_file_is_rejected(self):
        before = self.source.read_bytes()
        with self.assertRaises(ValueError):
            refresh(self.source, self.source)
        self.assertEqual(self.source.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
