"""Add completed monthly snapshots while preserving earlier employment history."""

import argparse
import calendar
import re
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from .runtime import ROOT, RegistryError, fingerprint, now, read_entities, run_log, save_row, transaction
from .source import DOCUMENTATION, LiveSource, MockSource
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
    # This is the available date range; each entity has its own start within it.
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


def observation_starts(path):
    # Find the earliest linked project, whether the entity received or helped deliver it.
    first_projects = {}
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='entity_projects'").fetchone():
            raise RegistryError('The input has no entity_projects view. Run python3 -m shared_database to add it.')
        # entity_projects holds only in-scope recipient links, as defined with the UMIS data.
        for entity_id, value in db.execute("""
                SELECT link.entity_id, project.initial_date
                FROM entity_projects AS link
                JOIN projects AS project ON project.project_id = link.project_id
                WHERE project.initial_date IS NOT NULL
                """):
            try:
                started = datetime.fromisoformat(value).date()
            except (TypeError, ValueError):
                raise RegistryError('A project start date is invalid. Employment history was not changed.') from None
            first_projects[entity_id] = min(first_projects.get(entity_id, started), started)
    finally:
        db.close()
    if not first_projects:
        raise RegistryError('No dated entity-project links were found. Employment history was not changed.')
    starts = {}
    for entity_id, started in first_projects.items():
        # Count calendar months, then use the last day of the observation month.
        month_index = started.year * 12 + started.month - 1 - 6
        year, month = divmod(month_index, 12)
        if year < 1:
            raise RegistryError('A project start date is outside the supported calendar.')
        first = date(year, month + 1, calendar.monthrange(year, month + 1)[1])
        starts[entity_id] = max(first, date(2023, 1, 31))
    return starts


def run(args, source=None):
    if args.mode != 'mock':
        LiveSource()
    dates = reference_dates(args)
    database = args.database.resolve()
    details = {'input_database': str(args.umis_db.resolve()), 'source_documentation': DOCUMENTATION,
               'requested_from': dates[0].isoformat(), 'requested_through': dates[-1].isoformat(),
               'minimum_cell_size': args.min_cell_size,
               'raw_responses_retained': False, 'refresh_existing': args.refresh}
    with run_log(database, 'employment_registry', details) as (manifest, log):
        entities = read_entities(args.umis_db)
        with sqlite3.connect(args.umis_db.resolve().as_uri() + '?mode=ro', uri=True) as classification:
            views = {r[0] for r in classification.execute("SELECT name FROM sqlite_master WHERE type='view'")}
            if not {'entity_projects', 'project_participants'} <= views:
                raise RegistryError('The input has no participant views. Run python3 -m shared_database to add them.')
            public ={r[0] for r in classification.execute("SELECT entity_id FROM entities WHERE company_legal_status='Public'")}
            unknown = classification.execute('SELECT COUNT(*) FROM entities WHERE company_legal_status IS NULL').fetchone()[0]
            # Intermediaries and public suppliers are out of scope, like Public entities,
            # unless the same organisation is also a recipient in another project.
            out_of_scope = dict(classification.execute("""
                SELECT entity_id, group_concat(DISTINCT link_type) FROM project_participants
                WHERE link_type IN ('intermediary', 'public_supplier')
                  AND entity_id NOT IN (SELECT entity_id FROM entity_projects)
                GROUP BY entity_id""").fetchall())
            manifest['entity_project_links'] = classification.execute('SELECT count(*) FROM entity_projects').fetchone()[0]
        manifest['excluded_public_entities'] = len(public)
        manifest['excluded_out_of_scope_entities'] = dict(Counter(out_of_scope.values()))
        manifest['unknown_legal_status_entities_retained'] = unknown
        manifest['population_rule'] = ('Exclude official UMIS Public entities, and intermediaries and public suppliers '
                                       'with no recipient link; retain Private and unknown status.')
        entities = [entity for entity in entities if entity[0] not in public and entity[0] not in out_of_scope]
        starts = observation_starts(args.umis_db)
        entity_ids = {entity_id for entity_id, _, _ in entities}
        if not starts.keys() <= entity_ids:
            raise RegistryError('A project participant has no matching entity. Employment history was not changed.')
        manifest['entities_with_dated_projects'] = len(starts)

        # A later UMIS extract can omit an old project. Keep that entity's saved window.
        retained = 0
        if database.exists():
            saved = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)
            try:
                has_history = saved.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='employment_snapshots'"
                ).fetchone()
                if has_history:
                    for entity_id, first in saved.execute(
                            'SELECT entity_id, min(as_of_date) FROM employment_snapshots GROUP BY entity_id'):
                        if entity_id in entity_ids and entity_id not in starts:
                            starts[entity_id] = date.fromisoformat(first)
                            retained += 1
            finally:
                saved.close()
        manifest['entities_retained_from_history'] = retained
        manifest['entities_without_observation_window'] = len(entity_ids - starts.keys())
        manifest['input_sha256'] = fingerprint(args.umis_db)
        manifest['source_entities'] = len(entities)
        entities = [entity for entity in entities if entity[0] in starts]
        manifest['tracked_entities'] = len(entities)
        manifest['observation_rule'] = 'Six calendar months before the earliest in-scope linked project across all roles, no earlier than January 2023; continue after project end and retain saved windows for former participants.'
        source = source or MockSource(2023)
        totals = Counter()
        with transaction(database, Path(__file__).with_name('schema.sql')) as db:
            # Remove rows before the observation window in the same transaction as new rows.
            # Even a single-month run enforces the observation window across saved history.
            db.execute('CREATE TEMP TABLE observation_windows (entity_id TEXT PRIMARY KEY, starts_on TEXT NOT NULL)')
            db.executemany('INSERT INTO observation_windows VALUES (?, ?)',
                           [(entity_id, first.isoformat()) for entity_id, first in starts.items()])
            removed = db.execute(
                'DELETE FROM employment_snapshots WHERE NOT EXISTS '
                '(SELECT 1 FROM observation_windows w WHERE w.entity_id=employment_snapshots.entity_id '
                'AND employment_snapshots.as_of_date>=w.starts_on)').rowcount
            manifest['removed_outside_observation_window'] = removed
            log.info('OBSERVATION_WINDOWS entities=%s retained_from_history=%s without_window=%s removed_snapshots=%s',
                     len(entities), retained, manifest['entities_without_observation_window'], removed)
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
                    if reference < starts[entity_id]:
                        month_counts['before_observation_window'] += 1
                        continue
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
                               snapshot_status=status, privacy_status=('available' if privacy == 'mock_only' else privacy),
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
        log.info('COMMITTED %s snapshots; mock figures', manifest['stored_snapshots'])
    return database


def main(argv=None):
    parser = argparse.ArgumentParser(description='Monthly employment history (mock until RegiX access and privacy rules are verified).')
    parser.add_argument('--mode', choices=('mock', 'live'), required=True)
    parser.add_argument('--umis-db', type=Path, default=ROOT / 'data/combined.sqlite')
    parser.add_argument('--database', type=Path, default=ROOT / 'data/combined.sqlite')
    parser.add_argument('--from-month', dest='start', default='2023-01')
    parser.add_argument('--through', help='Last reference month, YYYY-MM; defaults to the last completed month')
    parser.add_argument('--month', help='Process only this completed month, YYYY-MM')
    parser.add_argument('--refresh', action='store_true', help='Recalculate existing rows for the requested months')
    parser.add_argument('--page-size', type=int, default=100)
    parser.add_argument('--min-cell-size', type=int, default=0, help='Mock suppression demonstration; 0 disables it, or choose 2 or more')
    args = parser.parse_args(argv)
    if not 1 <= args.page_size <= 1000 or args.min_cell_size < 0 or args.min_cell_size == 1:
        parser.error('page-size must be 1..1000; min-cell-size must be 0 or at least 2')
    if args.month and (args.through or args.start != '2023-01'):
        parser.error('Use --month alone, or --from-month with --through')
    try:
        database = run(args)
        print(f'MOCK employment snapshots ready: {database}')
        return 0
    except RegistryError as exc:
        print(f'Employment pipeline failed: {exc}')
    except (OSError, sqlite3.Error):
        print('Employment pipeline failed: check input/output paths, database compatibility and whether another writer is running.')
    except Exception:
        print('Employment pipeline failed. Response details were not logged; inspect the code and sanitised run receipt.')
    return 1
