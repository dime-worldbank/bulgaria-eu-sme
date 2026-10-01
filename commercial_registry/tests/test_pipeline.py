"""Checks for the independent company-profile pipeline."""

import hashlib
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from shared_database.__main__ import refresh

from commercial_registry.pipeline import main, run
from commercial_registry.runtime import RegistryError
from commercial_registry.source import SyntheticSource, request_payload


class CommercialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.input = self.root / 'umis.sqlite'
        with sqlite3.connect(self.input) as db:
            db.execute('CREATE TABLE entities (entity_id TEXT PRIMARY KEY, entity_uin TEXT, entity_name TEXT, entity_municipality TEXT, entity_address TEXT)')
            db.executemany('INSERT INTO entities VALUES (?,?,?,?,?)', [('one','000000001','Actual UMIS name','Actual municipality','Actual address'),('two',None,'UMIS name without identifier',None,None),('three','1234567890',None,'   ',None)])
        db.close()
        with sqlite3.connect(self.input) as db:
            db.execute('CREATE TABLE projects (project_id TEXT PRIMARY KEY)')
            db.execute('CREATE TABLE contract_records (record_id INTEGER PRIMARY KEY)')
        db.close()
        self.args = Namespace(mode='synthetic', umis_db=self.input, database=self.root/'out/commercial.sqlite', seed=2023)

        refresh(self.input, self.args.database)

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self):
        with sqlite3.connect(self.args.database) as db:
            db.row_factory = sqlite3.Row
            result = [dict(row) for row in db.execute('SELECT * FROM commercial_profiles ORDER BY entity_id')]
        db.close()
        return result

    def test_profiles_use_umis_fields_before_synthetic_fallbacks(self):
        before = self.input.read_bytes()
        run(self.args)
        rows = {row['entity_id']: row for row in self.rows()}
        self.assertEqual(self.input.read_bytes(), before)
        self.assertEqual(rows['one']['registry_identifier'], '000000001')
        self.assertEqual(rows['one']['registered_name'], 'Actual UMIS name')
        self.assertEqual(rows['one']['registered_municipality'], 'Actual municipality')
        self.assertEqual(rows['one']['registered_address'], 'Actual address')
        self.assertEqual(rows['two']['registered_name'], 'UMIS name without identifier')
        self.assertNotIn('data_origin', rows['one'])
        self.assertNotIn('synthetic_seed', rows['one'])
        self.assertEqual(rows['two']['lookup_status'], 'missing_identifier')
        self.assertIn('SYNTHETIC', rows['two']['registered_address'])
        self.assertTrue(rows['three']['registered_municipality'].strip())
        self.assertEqual(rows['three']['lookup_status'], 'unsupported_identifier')

    def test_rerun_updates_profiles_without_duplicates(self):
        run(self.args)
        first = self.rows()
        run(self.args)
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(first[0]['registered_name'], self.rows()[0]['registered_name'])

    def test_unselected_personal_fields_are_not_stored(self):
        class ExtraFields(SyntheticSource):
            def fetch(self, identifier):
                return {**super().fetch(identifier), 'owner_name': 'PRIVATE-MARKER-DO-NOT-STORE'}
        run(self.args, ExtraFields())
        for path in self.args.database.parent.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'PRIVATE-MARKER', path.read_bytes())

    def test_wrong_registry_identity_rolls_back_previous_profile(self):
        run(self.args)
        before = self.rows()
        class WrongIdentifier(SyntheticSource):
            def fetch(self, identifier):
                return {**super().fetch(identifier), 'registry_identifier': 'wrong'}
        with self.assertRaises(RegistryError):
            run(self.args, WrongIdentifier())
        self.assertEqual(self.rows(), before)

    def test_live_mode_and_overwriting_umis_are_blocked(self):
        self.assertEqual(main(['--mode','live','--database',str(self.root/'live.sqlite')]), 1)
        self.assertFalse((self.root/'live.sqlite').exists())
        self.args.database = self.input
        with self.assertRaises(RegistryError):
            run(self.args)

    def test_capital_preserves_decimal_precision_and_missing_values(self):
        class Capital(SyntheticSource):
            def fetch(self, identifier):
                return {**super().fetch(identifier), 'capital_amount': '12345678901234567890.12',
                        'capital_currency': None}
        run(self.args, Capital())
        self.assertTrue(all(row['capital_amount'] == '12345678901234567890.12' for row in self.rows()))
        self.assertTrue(all(row['capital_currency'] is None for row in self.rows()))
        class Missing(Capital):
            def fetch(self, identifier):
                return {**super().fetch(identifier), 'capital_amount': None}
        run(self.args, Missing())
        self.assertTrue(all(row['capital_amount'] is None for row in self.rows()))

    def test_invalid_capital_rolls_back_the_refresh(self):
        run(self.args)
        before = self.rows()
        for bad in ('-1', 'NaN', 'Infinity', '1,000', 'EUR 12'):
            class Invalid(SyntheticSource):
                def fetch(self, identifier):
                    return {**super().fetch(identifier), 'capital_amount': bad}
            with self.assertRaises(RegistryError):
                run(self.args, Invalid())
            self.assertEqual(self.rows(), before)

    def test_request_selects_only_documented_business_fields(self):
        request = request_payload('000000001')
        self.assertEqual(request['UIC'], '000000001')
        self.assertEqual(request['FieldList'], '00010,00020,00030,00050,00061,00310')


if __name__ == '__main__':
    unittest.main()
