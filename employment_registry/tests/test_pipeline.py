"""History, classification and privacy checks using only fictional people."""

import json
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from datetime import date
from pathlib import Path
from shared_database.__main__ import refresh
from unittest.mock import patch

from employment_registry.pipeline import completed_month, main, month_end, reference_dates, run
from employment_registry.runtime import RegistryError
from employment_registry.source import ContractPage, SyntheticSource, request_payload
from employment_registry.transform import METRICS, aggregate, apply_privacy


class EmploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.input = self.root/'umis.sqlite'
        with sqlite3.connect(self.input) as db:
            db.execute('CREATE TABLE entities (entity_id TEXT PRIMARY KEY, entity_uin TEXT)')
            db.executemany('INSERT INTO entities VALUES (?,?)', [('one','000000001'),('two',None)])
        db.close()
        with sqlite3.connect(self.input) as db:
            db.execute('CREATE TABLE projects (project_id TEXT PRIMARY KEY)')
            db.execute('CREATE TABLE contract_records (record_id INTEGER PRIMARY KEY)')
        db.close()
        self.args = Namespace(mode='synthetic', umis_db=self.input, database=self.root/'out/employment.sqlite',
                              seed=2023, start='2023-01', through='2023-02', month=None, refresh=False,
                              page_size=7, min_cell_size=0)

        refresh(self.input, self.args.database)

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self):
        with sqlite3.connect(self.args.database) as db:
            db.row_factory = sqlite3.Row
            rows = [dict(row) for row in db.execute('SELECT * FROM employment_snapshots ORDER BY as_of_date, entity_id')]
        db.close()
        return rows

    def test_monthly_history_and_rerun_do_not_duplicate(self):
        before = self.input.read_bytes()
        run(self.args)
        original = self.rows()
        self.assertEqual(len(original), 4)
        self.assertEqual([r['as_of_date'] for r in original[::2]], ['2023-01-31','2023-02-28'])
        run(self.args)
        self.assertEqual(self.rows(), original)
        self.args.through = '2023-03'
        run(self.args)
        self.assertEqual(len(self.rows()), 6)
        self.assertEqual(self.rows()[:4], original)
        self.assertEqual(self.input.read_bytes(), before)

    def test_missing_identifier_is_null_not_zero(self):
        run(self.args)
        for row in self.rows():
            if row['entity_id'] == 'two':
                self.assertEqual(row['snapshot_status'], 'missing_identifier')
                self.assertTrue(all(row[name] is None for name in METRICS))

    def test_history_survives_an_entity_disappearing_from_umis(self):
        run(self.args)
        with sqlite3.connect(self.input) as db:
            db.execute("DELETE FROM entities WHERE entity_id='one'")
        db.close()
        self.args.month, self.args.through = '2023-03', None
        run(self.args)
        self.assertEqual(sum(row['entity_id']=='one' for row in self.rows()), 2)

    def test_new_identifier_can_fill_previous_missing_rows(self):
        run(self.args)
        with sqlite3.connect(self.input) as db:
            db.execute("UPDATE entities SET entity_uin='000000002' WHERE entity_id='two'")
        db.close()
        run(self.args)
        self.assertEqual(len(self.rows()), 4)
        self.assertTrue(all(row['snapshot_status']=='ok' for row in self.rows()))

    def test_changed_identifier_requires_review(self):
        run(self.args)
        before = self.rows()
        with sqlite3.connect(self.input) as db:
            db.execute("UPDATE entities SET entity_uin='000000099' WHERE entity_id='one'")
        db.close()
        with self.assertRaises(RegistryError):
            run(self.args)
        self.assertEqual(self.rows(), before)

    def test_failed_refresh_rolls_back_and_does_not_log_sensitive_exception(self):
        run(self.args)
        before = self.rows()
        self.args.refresh = True
        class Failure(SyntheticSource):
            def fetch_page(self, *args):
                raise RuntimeError('PRIVATE-EMPLOYEE-NAME-AND-ID')
        with self.assertRaises(RuntimeError):
            run(self.args, Failure())
        self.assertEqual(self.rows(), before)
        for path in self.args.database.parent.rglob('*'):
            if path.is_file():
                body = path.read_bytes()
                self.assertNotIn(b'PRIVATE-EMPLOYEE', body)
                self.assertNotIn(b'SYNTHETIC-PERSON', body)
                self.assertNotIn(b'IndividualNames', body)
                self.assertNotIn(b'IndividualEIK', body)

    def test_table_has_no_generation_metadata(self):
        run(self.args)
        for name in ('synthetic_seed', 'data_origin', 'generator_version', 'definition_version', 'minimum_cell_size'):
            self.assertNotIn(name, self.rows()[0])

    def test_dates_handle_leap_years_and_closed_months(self):
        self.assertEqual(month_end('2024-02'), date(2024,2,29))
        self.assertEqual(completed_month(date(2026,1,1)), date(2025,12,31))
        self.args.through='2026-09'
        with patch('employment_registry.pipeline.completed_month', return_value=date(2026,9,30)):
            self.assertEqual(len(reference_dates(self.args)), 45)
            self.args.through='2026-10'
            with self.assertRaises(RegistryError): reference_dates(self.args)

    def test_live_mode_cannot_create_fake_production_database(self):
        self.assertEqual(main(['--mode','live','--database',str(self.root/'live.sqlite')]), 1)
        self.assertFalse((self.root/'live.sqlite').exists())


class TransformationTests(unittest.TestCase):
    def source(self, records, keys=None, total=None):
        class OnePage:
            def fetch_page(self, identifier, as_of, page, size):
                return ContractPage(identifier, as_of.isoformat(), page, size, records,
                                    keys or [f'relation-{i}' for i in range(len(records))], True,
                                    '2026-10-01T00:00:00+00:00', len(records) if total is None else total)
        return OnePage()

    def record(self, **changes):
        return {'ContractorBulstat':'000000001', 'IndividualEIK':'fictional-person',
                'BeginDate':'2023-01-01', 'EndDate':None, 'ContractGroundsCode':'001',
                'CodeHours':'1', 'WorkingHours':'7', **changes}

    def count(self, source):
        return aggregate(source, '000000001', date(2023,1,31), 10)

    def test_people_and_contracts_are_different_and_hours_are_not_guessed(self):
        row=self.count(self.source([self.record(), self.record(ContractGroundsCode='002')]))
        self.assertEqual(row['employee_count'],1)
        self.assertEqual(row['active_contract_count'],2)
        self.assertEqual((row['permanent_count'],row['fixed_term_count']),(1,1))
        self.assertEqual(row['part_time_count'],0)
        self.assertEqual(row['unknown_hours_count'],2)
        self.assertEqual(json.loads(row['hours_distribution']),{'daily:7':2})

    def test_amendment_code_is_unknown_and_daily_weekly_hours_stay_separate(self):
        row=self.count(self.source([self.record(ContractGroundsCode='019'), self.record(CodeHours='2',WorkingHours='35')]))
        self.assertEqual(row['unknown_term_count'],1)
        self.assertEqual(json.loads(row['hours_distribution']),{'daily:7':1,'weekly:35':1})

    def test_missing_person_does_not_produce_a_false_headcount(self):
        row=self.count(self.source([self.record(IndividualEIK=None)]))
        self.assertIsNone(row['employee_count'])
        self.assertEqual(row['active_contract_count'],1)

    def test_verified_empty_result_means_zero(self):
        row=self.count(self.source([]))
        self.assertEqual(row['employee_count'],0)
        self.assertEqual(row['active_contract_count'],0)

    def test_duplicate_relationship_and_incomplete_response_fail(self):
        with self.assertRaises(RegistryError):
            self.count(self.source([self.record(),self.record()],keys=['same','same']))
        with self.assertRaises(RegistryError):
            self.count(self.source([self.record()],total=2))

    def test_wrong_employer_and_wrong_period_fail(self):
        with self.assertRaises(RegistryError):
            self.count(self.source([self.record(ContractorBulstat='other')]))
        with self.assertRaises(RegistryError):
            self.count(self.source([self.record(BeginDate='2023-02-01')]))

    def test_small_cells_suppress_all_counts_and_totals(self):
        row=self.count(self.source([self.record()]))
        self.assertEqual(apply_privacy(row,5),'suppressed')
        self.assertTrue(all(row[name] is None for name in METRICS))
        self.assertIsNone(row['hours_distribution'])

    def test_pagination_is_independent_of_page_size(self):
        source=SyntheticSource()
        a=aggregate(source,'000000001',date(2023,1,31),1)
        b=aggregate(source,'000000001',date(2023,1,31),100)
        a.pop('source_report_date'); b.pop('source_report_date')
        self.assertEqual(a,b)
        payload=request_payload('000000001',date(2023,1,31),0,100)
        self.assertEqual(payload['DateTo'],'2023-01-31')
        self.assertEqual(payload['ContractsFilter'],'Active')


if __name__ == '__main__':
    unittest.main()
