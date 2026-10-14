"""Build and publish the shared database, with optional English translation."""

import argparse
import hashlib
import logging
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from eumis.priorities import PROJECT_ID, PROGRAMME_NAME

ROOT = Path(__file__).resolve().parent


def fingerprint(path):
    if not path.exists():
        return None
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_programme(path):
    """Never reuse registry history from another programme."""
    if not path.exists():
        return
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True) as db:
        ids = [row[0] for row in db.execute('SELECT project_id FROM projects')]
    if not ids or any(not PROJECT_ID.fullmatch(value) for value in ids):
        raise ValueError(f'The saved database is not for {PROGRAMME_NAME}. Run with --fresh to switch programmes without retaining old registry history.')


def backup_database(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    incoming = sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True)
    target = sqlite3.connect(destination)
    try:
        incoming.backup(target)
    finally:
        target.close()
        incoming.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Update the shared database, including official NSI district employment, with English translation enabled by default. Entity registry data remains synthetic.')
    source_mode = parser.add_mutually_exclusive_group()
    source_mode.add_argument('--skip-umis', action='store_true',
                        help='Use the UMIS data already in combined.sqlite and update the registries')
    source_mode.add_argument('--fresh', action='store_true',
                        help='Download UMIS and rebuild all tables without reusing saved registry history')
    parser.add_argument('--skip-translation', action='store_true',
                        help='Skip English translation; previously translated text is not restored')
    args = parser.parse_args(argv)
    data = ROOT/'data'
    output = data/'combined.sqlite'
    if args.skip_umis and not output.exists():
        print('Run the full pipeline once before using --skip-umis.', flush=True)
        return 1
    if not args.fresh:
        try:
            check_programme(output)
        except (ValueError, sqlite3.Error) as exc:
            print(f'Pipeline stopped: {exc}', flush=True)
            return 1
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8]
    staging = data/'runs'/('update-'+run_id)
    staging.mkdir(parents=True)
    candidate = staging/'combined.sqlite'
    steps = [
        ('Update shared database', 'shared_database', '--database', str(candidate)),
        ('Refresh commercial profiles', 'commercial_registry', '--umis-db', str(candidate), '--database', str(candidate), '--mode', 'synthetic'),
        ('Update employment history', 'employment_registry', '--umis-db', str(candidate), '--database', str(candidate), '--mode', 'synthetic'),
        ('Refresh NSI district employment', 'territorial_statistics', '--database', str(candidate), '--archive-dir', str(staging/'territorial_statistics')),
    ]
    if not args.fresh:
        steps[-1] = (*steps[-1], '--allow-cached')
    if not args.skip_translation:
        steps.append(('Translate database into English', 'translation', '--database', str(candidate)))
    if not args.skip_umis:
        steps[0] = (*steps[0], '--umis-db', str(staging/'regions.sqlite'))
        if args.fresh:
            steps[0] = (*steps[0], '--no-history-import')
        steps.insert(0, ('Download UMIS', 'eumis', '--require-priorities', '--output', str(staging)))

    logger = logging.getLogger('run_pipeline')
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.FileHandler(data/'update.log', encoding='utf-8')
    formatter = logging.Formatter('%(asctime)sZ %(levelname)s %(message)s')
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    try:
        logger.info('START run=%s fresh=%s skip_umis=%s skip_translation=%s; registry mode=synthetic',
                    run_id, args.fresh, args.skip_umis, args.skip_translation)
        if args.skip_translation:
            logger.info('SKIPPED step=translation; requested by --skip-translation')
        original_hash = fingerprint(output)
        if args.fresh and output.exists():
            backup = data/'backups'/f'combined-before-fresh-{run_id}.sqlite'
            backup_database(output, backup)
            logger.info('BACKUP database=%s', backup)
            print(f'Previous database backed up: {backup}', flush=True)
        if output.exists() and not args.fresh:
            # Start with the saved history, while leaving the published file available.
            source = sqlite3.connect(output.resolve().as_uri()+'?mode=ro', uri=True)
            target = sqlite3.connect(candidate)
            try:
                source.backup(target)
            finally:
                source.close()
                target.close()
        used_cached_districts = False
        for number, (label, module, *options) in enumerate(steps, 1):
            print(f'\n[{number}/{len(steps)}] {label}', flush=True)
            logger.info('START step=%s', module)
            result = subprocess.run([sys.executable, '-m', module, *options], cwd=ROOT)
            if module == 'territorial_statistics' and result.returncode == 2:
                used_cached_districts = True
                logger.warning('NSI download unavailable; retained validated saved district observations. See %s', staging/'territorial_statistics/summary.json')
                continue
            if result.returncode:
                logger.error('FAILED step=%s exit_code=%s; previous shared file preserved', module, result.returncode)
                print(f'\nStopped: {label} failed. The previous shared database is unchanged.', flush=True)
                return result.returncode if result.returncode > 0 else 1
            logger.info('SUCCESS step=%s', module)
        # Refresh geography aliases after translation changes district labels.
        from territorial_statistics.geography import create_mapping_view
        with sqlite3.connect(candidate) as db:
            create_mapping_view(db)
        # Do not overwrite edits made to the published file while this run was working.
        if fingerprint(output) != original_hash:
            raise ValueError('The shared database changed during this run. Run again after other writers finish.')
        check = sqlite3.connect(candidate.resolve().as_uri()+'?mode=ro', uri=True)
        try:
            if check.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or check.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('The completed database did not pass validation.')
        finally:
            check.close()
        os.replace(candidate, output)
        logger.info('SUCCESS published database=%s', output)
        print(f'\nReady: {output}', flush=True)
        if used_cached_districts:
            print('WARNING: NSI district figures were retained from the previous successful import; this run did not refresh them.', flush=True)
        return 0
    except KeyboardInterrupt:
        logger.warning('INTERRUPTED; previous shared file preserved')
        print('\nStopped by user.', flush=True)
        return 130
    except (OSError, sqlite3.Error, ValueError) as exc:
        logger.error('FAILED %s; previous shared file preserved', type(exc).__name__)
        print(f'Pipeline failed: {exc}', flush=True)
        return 1
    finally:
        # Keep logs and raw responses, but remove intermediate database files.
        for name in ('regions.sqlite', 'combined.sqlite'):
            try:
                (staging/name).unlink(missing_ok=True)
            except OSError:
                logger.warning('Could not remove temporary database: %s', staging/name)
        logger.removeHandler(handler)
        handler.close()


if __name__ == '__main__':
    raise SystemExit(main())
