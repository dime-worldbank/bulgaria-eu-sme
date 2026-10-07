"""The published database must survive any failed pipeline step."""

import contextlib
import io
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import run_pipeline


class RunnerTests(unittest.TestCase):
    def check_run(self, skip=False, failed_module=None, existing=True, concurrent_edit=False, skip_translation=False, fresh=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root/'data/combined.sqlite'
            output.parent.mkdir()
            if existing:
                with sqlite3.connect(output) as db:
                    db.execute('CREATE TABLE marker (value TEXT)')
                    db.execute("INSERT INTO marker VALUES ('previous')")
                db.close()
            before = output.read_bytes() if existing else None
            calls = []
            def child(command, cwd):
                calls.append(command)
                self.assertEqual(command[0], sys.executable)
                self.assertEqual(cwd, root)
                module = command[2]
                if module == 'eumis':
                    stage = Path(command[command.index('--output')+1])
                    (stage/'regions.sqlite').write_bytes(b'temporary UMIS output')
                    (stage/'pipeline.log').write_text('keep extraction log')
                else:
                    candidate = Path(command[command.index('--database')+1])
                    self.assertNotEqual(candidate, output)
                    if module == 'shared_database' and fresh:
                        self.assertFalse(candidate.exists())
                        self.assertIn('--no-history-import', command)
                    with sqlite3.connect(candidate) as db:
                        db.execute('CREATE TABLE IF NOT EXISTS marker (value TEXT)')
                        db.execute('DELETE FROM marker')
                        db.execute('INSERT INTO marker VALUES (?)', (module,))
                    db.close()
                if concurrent_edit and module == ('employment_registry' if skip_translation else 'translation'):
                    with sqlite3.connect(output) as db:
                        db.execute("UPDATE marker SET value='other writer'")
                    db.close()
                return subprocess.CompletedProcess(command, 7 if module == failed_module else 0)
            with patch.object(run_pipeline, 'ROOT', root), patch.object(
                run_pipeline.subprocess, 'run', side_effect=child
            ), contextlib.redirect_stdout(io.StringIO()):
                options = ['--skip-umis'] if skip else []
                if skip_translation:
                    options.append('--skip-translation')
                if fresh:
                    options.append('--fresh')
                code = run_pipeline.main(options)
            modules = [call[2] for call in calls]
            if failed_module:
                self.assertEqual(code, 7)
                self.assertEqual(output.read_bytes(), before)
                self.assertEqual(modules[-1], failed_module)
            elif concurrent_edit:
                self.assertEqual(code, 1)
                with sqlite3.connect(output) as db:
                    self.assertEqual(db.execute('SELECT value FROM marker').fetchone()[0], 'other writer')
                db.close()
            elif skip and not existing:
                self.assertEqual(code, 1)
                self.assertEqual(calls, [])
                self.assertFalse(output.exists())
            else:
                self.assertEqual(code, 0)
                self.assertEqual(modules, ([] if skip else ['eumis']) +
                                 ['shared_database','commercial_registry','employment_registry'] +
                                 ([] if skip_translation else ['translation']))
                with sqlite3.connect(output) as db:
                    last_step = 'employment_registry' if skip_translation else 'translation'
                    self.assertEqual(db.execute('SELECT value FROM marker').fetchone()[0], last_step)
                db.close()
            if calls and skip_translation:
                self.assertNotIn('translation', modules)
                self.assertIn('SKIPPED step=translation', (root/'data/update.log').read_text())
            self.assertEqual(list((root/'data/runs').rglob('*.sqlite')), [])
            if not skip:
                self.assertTrue(list((root/'data/runs').rglob('pipeline.log')))

    def test_translation_is_last_and_only_completed_database_is_published(self):
        self.check_run()

    def test_first_run_can_create_the_shared_database(self):
        self.check_run(existing=False)

    def test_fresh_run_starts_empty_even_when_a_database_exists(self):
        self.check_run(fresh=True)

    def test_fresh_run_also_works_without_a_data_file(self):
        self.check_run(fresh=True, existing=False)

    def test_failed_fresh_run_preserves_the_previous_database(self):
        for module in ('eumis', 'shared_database', 'commercial_registry', 'employment_registry', 'translation'):
            with self.subTest(module=module):
                self.check_run(fresh=True, failed_module=module)

    def test_fresh_run_does_not_overwrite_a_concurrent_edit(self):
        self.check_run(fresh=True, concurrent_edit=True)

    def test_fresh_cannot_reuse_umis_data(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            run_pipeline.main(['--fresh', '--skip-umis'])
        self.assertEqual(raised.exception.code, 2)

    def test_failure_at_every_step_preserves_the_previous_database(self):
        for module in ('eumis','shared_database','commercial_registry','employment_registry','translation'):
            with self.subTest(module=module):
                self.check_run(failed_module=module)

    def test_skip_umis_still_translates(self):
        self.check_run(skip=True)

    def test_skip_umis_requires_an_existing_database(self):
        self.check_run(skip=True, existing=False)

    def test_skip_translation_publishes_with_or_without_existing_data(self):
        for existing in (False, True):
            with self.subTest(existing=existing):
                self.check_run(existing=existing, skip_translation=True)

    def test_both_skip_options_work_together(self):
        self.check_run(skip=True, skip_translation=True)

    def test_failed_registry_step_without_translation_preserves_database(self):
        self.check_run(failed_module='employment_registry', skip_translation=True)

    def test_concurrent_edit_without_translation_is_not_overwritten(self):
        self.check_run(concurrent_edit=True, skip_translation=True)

    def test_concurrent_edit_is_not_overwritten(self):
        self.check_run(concurrent_edit=True)


if __name__ == '__main__':
    unittest.main()
