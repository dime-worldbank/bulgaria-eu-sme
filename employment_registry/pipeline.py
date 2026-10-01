"""Add completed monthly snapshots while preserving earlier employment history."""

import argparse
import calendar
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from .runtime import ROOT, RegistryError, fingerprint, now, read_entities, run_log, save_row, transaction
from .source import DOCUMENTATION, LiveSource, SyntheticSource
from .transform import METRICS, aggregate, apply_privacy


def month_end(value):
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}', value):
        raise RegistryError('Months must use YYYY-MM, for example 2023-01.')
    try:
        year, month = map(int, value.split('-'))
        return date(year, month, calendar.monthrange(year, month)[1])
    except ValueError:
        raise RegistryError('The requested month is not valid.') from None


def completed_month(today=None):
    today = today or date.today()
    return today.replace(day=1) - timedelta(days=1)


def reference_dates(args):
    # Default to all completed months since January 2023, including missed months.
    last = completed_month()
    first = month_end(args.month or args.start)
    final = month_end(args.month or args.through or last.strftime('%Y-%m'))
    if first < date(2023, 1, 31) or first > final or final > last:
        raise RegistryError('Choose completed months from January 2023 onwards, in chronological order.')
    result = []
    while first <= final:
        result.append(first)
        following = first + timedelta(days=1)
        first = month_end(following.strftime('%Y-%m'))
    return result


def run(args, source=None):
    if args.mode != 'synthetic':
        LiveSource()
    dates = reference_dates(args)
    database = args.database.resolve()
    details = {'input_database': str(args.umis_db.resolve()), 'source_documentation': DOCUMENTATION,
               'requested_from': dates[0].isoformat(), 'requested_through': dates[-1].isoformat(),
               'minimum_cell_size': args.min_cell_size,
               'raw_responses_retained': False, 'refresh_existing': args.refresh}
    with run_log(database, 'employment_registry', details) as (manifest, log):
        entities = read_entities(args.umis_db)
        manifest['input_sha256'] = fingerprint(args.umis_db)
        manifest['source_entities'] = len(entities)
        source = source or SyntheticSource(2023)
        totals = Counter()
        with transaction(database, Path(__file__).with_name('schema.sql')) as db:
            identifiers = {}
            for old in db.execute('SELECT DISTINCT entity_id, registry_identifier FROM employment_snapshots WHERE registry_identifier IS NOT NULL'):
                identifiers.setdefault(old['entity_id'], set()).add(old['registry_identifier'])
            for entity_id, identifier, status in entities:
                if identifier and entity_id in identifiers and identifiers[entity_id] != {identifier}:
                    raise RegistryError('An organisation identifier changed. Review its historical link before continuing.')
            for reference in dates:
                existing = {row['entity_id']: row for row in db.execute('SELECT entity_id, snapshot_status FROM employment_snapshots WHERE as_of_date=?', (reference.isoformat(),))}
                month_counts = Counter()
                for entity_id, identifier, status in entities:
                    # Existing successful rows stay stable. Newly linked organisations can fill gaps.
                    old = existing.get(entity_id)
                    if old and not args.refresh and (old['snapshot_status'] == 'ok' or status != 'eligible'):
                        month_counts['skipped_existing'] += 1
                        continue
                    row = {name: None for name in METRICS}
                    row.update(hours_distribution=None, source_report_date=None)
                    privacy = 'not_available'
                    if status == 'eligible':
                        row = aggregate(source, identifier, reference, args.page_size)
                        privacy = apply_privacy(row, args.min_cell_size)
                        status = 'ok'
                    row.update(entity_id=entity_id, registry_identifier=identifier, as_of_date=reference.isoformat(),
                               snapshot_status=status, privacy_status=('available' if privacy == 'synthetic_only' else privacy),
                               retrieved_at=now())
                    save_row(db, 'employment_snapshots', row, ['entity_id', 'as_of_date'])
                    month_counts['updated' if old else 'inserted'] += 1
                    month_counts[status] += 1
                    if privacy == 'suppressed':
                        month_counts['suppressed'] += 1
                totals.update(month_counts)
                # Only dates and organisation-level processing counts enter the log.
                log.info('MONTH %s %s', reference.isoformat(), dict(month_counts))
            manifest['stored_snapshots'] = db.execute('SELECT count(*) FROM employment_snapshots').fetchone()[0]
            manifest['processed'] = dict(totals)
        log.info('COMMITTED %s snapshots; synthetic figures', manifest['stored_snapshots'])
    return database


def main(argv=None):
    parser = argparse.ArgumentParser(description='Monthly employment history (synthetic until RegiX access and privacy rules are verified).')
    parser.add_argument('--mode', choices=('synthetic', 'live'), required=True)
    parser.add_argument('--umis-db', type=Path, default=ROOT / 'data/combined.sqlite')
    parser.add_argument('--database', type=Path, default=ROOT / 'data/combined.sqlite')
    parser.add_argument('--from-month', dest='start', default='2023-01')
    parser.add_argument('--through', help='Last reference month, YYYY-MM; defaults to the last completed month')
    parser.add_argument('--month', help='Process only this completed month, YYYY-MM')
    parser.add_argument('--refresh', action='store_true', help='Recalculate existing rows for the requested months')
    parser.add_argument('--page-size', type=int, default=100)
    parser.add_argument('--min-cell-size', type=int, default=0, help='Synthetic suppression demonstration; 0 disables it, or choose 2 or more')
    args = parser.parse_args(argv)
    if not 1 <= args.page_size <= 1000 or args.min_cell_size < 0 or args.min_cell_size == 1:
        parser.error('page-size must be 1..1000; min-cell-size must be 0 or at least 2')
    if args.month and (args.through or args.start != '2023-01'):
        parser.error('Use --month alone, or --from-month with --through')
    try:
        database = run(args)
        print(f'SYNTHETIC employment snapshots ready: {database}')
        return 0
    except RegistryError as exc:
        print(f'Employment pipeline failed: {exc}')
    except (OSError, sqlite3.Error):
        print('Employment pipeline failed: check input/output paths, database compatibility and whether another writer is running.')
    except Exception:
        print('Employment pipeline failed. Response details were not logged; inspect the code and sanitised run receipt.')
    return 1
