"""Translate text while keeping identifiers, decimal values and history intact."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from translation.pipeline import run, replace_text
from translation.engine import LocalTranslator

ROOT = Path(__file__).resolve().parents[2]


class FakeTranslator:
    version = 'test-v1'
    def __init__(self):
        self.calls = []
    def translate_many(self, texts):
        self.calls.extend(texts)
        return ['English translation '+str(len(text)) for text in texts]


class TranslationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root/'combined.sqlite'
        with sqlite3.connect(self.path) as db:
            for file in ('eumis/schema.sql','commercial_registry/schema.sql','employment_registry/schema.sql'):
                db.executescript((ROOT/file).read_text())
            db.execute('PRAGMA application_id=1163218259')
            db.execute("INSERT INTO entities(entity_id,entity_uin,entity_name,entity_city) VALUES ('id-1','000000001','Име на организация','София')")
            db.execute('INSERT INTO projects(project_id,beneficiary_entity_id,name,total_value,actually_paid_amounts,place_of_execution) VALUES (?,?,?,?,?,?)',
                       ('project-1','id-1','Български проект','12345678901234567890.1234','[{"value":1234.9500}]','[{"municipality":"София","value":1.2300}]'))
            db.execute("INSERT INTO contract_records(record_id,contract_id,project_id,entity_id,description,amount) VALUES (1,'BG-ОА-ФСД-30','project-1','id-1','Описание на договора','100.0000')")
            db.execute("INSERT INTO commercial_profiles(entity_id,registry_identifier,registered_name,capital_amount,capital_currency,lookup_status,retrieved_at) VALUES ('id-1','000000001','Име на организация','100.00','EUR','ok','2026-10-01')")
            db.execute("INSERT INTO employment_snapshots(entity_id,as_of_date,snapshot_status,privacy_status,retrieved_at) VALUES ('id-1','2023-01-31','missing_identifier','not_available','2026-10-01')")
        db.close()

    def tearDown(self):
        self.temp.cleanup()

    def test_text_changes_but_keys_numbers_json_format_and_history_do_not(self):
        engine = FakeTranslator()
        run(self.path, translator=engine)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT total_value,actually_paid_amounts FROM projects').fetchone(),
                             ('12345678901234567890.1234','[{"value":1234.9500}]'))
            self.assertIn('"value":1.2300', db.execute('SELECT place_of_execution FROM projects').fetchone()[0])
            self.assertEqual(db.execute('SELECT contract_id,amount FROM contract_records').fetchone(), ('BG-ОА-ФСД-30','100.0000'))
            self.assertEqual(db.execute('SELECT count(*) FROM employment_snapshots').fetchone()[0],1)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0],5)
            self.assertEqual(db.execute('SELECT entity_name FROM entities').fetchone()[0], db.execute('SELECT registered_name FROM commercial_profiles').fetchone()[0])
        db.close()
        self.assertEqual(engine.calls.count('Име на организация'),1)

    def test_failed_translation_keeps_the_original_database(self):
        before = self.path.read_bytes()
        class Failure(FakeTranslator):
            def translate_many(self, texts):
                raise RuntimeError('translation stopped')
        with self.assertRaises(RuntimeError):
            run(self.path,translator=Failure())
        self.assertEqual(self.path.read_bytes(),before)

    def test_untranslated_or_incomplete_results_are_rejected(self):
        before = self.path.read_bytes()
        class Invalid(FakeTranslator):
            def translate_many(self,texts):
                return ['Български']*len(texts)
        with self.assertRaises(ValueError):
            run(self.path,translator=Invalid())
        self.assertEqual(self.path.read_bytes(),before)

    def test_second_run_does_not_load_a_model_or_translate_again(self):
        run(self.path,translator=FakeTranslator())
        before = self.path.read_bytes()
        with patch('translation.pipeline.LocalTranslator',side_effect=AssertionError('unnecessary model load')):
            self.assertEqual(run(self.path)['unique_texts'],0)
        self.assertEqual(self.path.read_bytes(),before)

    def test_cached_text_is_reused_after_a_fresh_umis_load(self):
        cache = self.root/'cache.json'
        original = self.path.read_bytes()
        first = FakeTranslator()
        run(self.path, translator=first, cache_path=cache)
        self.path.write_bytes(original)
        second = FakeTranslator()
        run(self.path, translator=second, cache_path=cache)
        self.assertEqual(second.calls, [])

    def test_json_keys_and_numeric_literals_are_preserved(self):
        value = '{"София":"София","amount":12345678901234567890.9500,"empty":null}'
        result = replace_text(value,'place_of_execution',{'София':'Sofia'})
        self.assertEqual(result,'{"София":"Sofia","amount":12345678901234567890.9500,"empty":null}')

    def test_long_text_is_split_without_dropping_content(self):
        engine = LocalTranslator.__new__(LocalTranslator)
        class Tokens:
            def encode(self,text):
                return text.split()
        engine.tokenizer = Tokens()
        text = ('Дълъг текст '*700)+'\nПоследен ред.'
        pieces = engine.split(text)
        self.assertEqual(''.join(pieces),text)
        self.assertTrue(all(len(engine.tokenizer.encode(piece))<=240 for piece in pieces))


if __name__ == '__main__':
    unittest.main()
