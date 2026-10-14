"""Refresh selected company details in the shared database."""

import argparse
import sqlite3
import re
from decimal import Decimal
from collections import Counter
from pathlib import Path

from .runtime import ROOT, RegistryError, fingerprint, now, read_entities, run_log, save_row, transaction
from .activity import HIERARCHY_FIELDS, activity_fields
from .source import DOCUMENTATION, NACE_SOURCE, NACE_VERSION, LiveSource, SyntheticSource

COLUMNS = ('registered_name', 'legal_form', 'economic_activity_code', 'subject_of_activity', 'registered_municipality', 'registered_address', 'capital_amount', 'capital_currency', *HIERARCHY_FIELDS)


def run(args, source=None):
    if args.mode != 'synthetic':
        LiveSource()
    database = args.database.resolve()
    details = {'input_database': str(args.umis_db.resolve()), 'source_documentation': DOCUMENTATION,
               'activity_classification': NACE_VERSION, 'activity_source': NACE_SOURCE,
               'activity_assignment': 'synthetic; subject_of_activity uses the official English section; full hierarchy retained',
               'field_sources': 'UMIS name, municipality and address when populated; official NACE hierarchy with synthetic entity assignments; remaining profile values synthetic'}
    with run_log(database, 'commercial_registry', details) as (manifest, log):
        entities = read_entities(args.umis_db)
        manifest['input_sha256'] = fingerprint(args.umis_db)
        # Use the actual UMIS names and location wherever they are populated.
        with sqlite3.connect(args.umis_db.resolve().as_uri() + '?mode=ro', uri=True) as input_db:
            umis_details = {row[0]: row[1:] for row in input_db.execute(
                'SELECT entity_id, entity_name, entity_municipality, entity_address FROM entities')}
        input_db.close()
        source = source or SyntheticSource()
        counts = Counter()
        with transaction(database, Path(__file__).with_name('schema.sql')) as db:
            for entity_id, identifier, status in entities:
                # Fictional values fill only gaps; they never replace populated UMIS fields.
                key = identifier or entity_id
                profile = source.fetch(key)
                if profile.get('registry_identifier') != key:
                    raise RegistryError('Commercial response does not match the requested organisation.')
                row = {name: profile.get(name) for name in COLUMNS}
                row.update(activity_fields(row["economic_activity_code"]))
                if any(value is not None and not isinstance(value, str) for value in row.values()):
                    raise RegistryError('Commercial response has an invalid selected field.')
                for name, value in zip(('registered_name', 'registered_municipality', 'registered_address'),
                                       umis_details[entity_id]):
                    if isinstance(value, str) and value.strip():
                        row[name] = value
                # Store exact decimal text, like the monetary fields in UMIS.
                amount = row['capital_amount']
                if amount is not None:
                    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', amount):
                        raise RegistryError('Capital must be a non-negative decimal amount.')
                    row['capital_amount'] = format(Decimal(amount), 'f')
                currency = row['capital_currency']
                if currency is not None and not re.fullmatch(r'[A-Z]{3}', currency):
                    raise RegistryError('Capital currency must use a three-letter code.')
                status = 'ok' if status == 'eligible' else status
                row.update(entity_id=entity_id, registry_identifier=identifier, lookup_status=status,
                           retrieved_at=now())
                save_row(db, 'commercial_profiles', row, ['entity_id'])
                counts[status] += 1
            manifest['stored_profiles'] = db.execute('SELECT count(*) FROM commercial_profiles').fetchone()[0]
        manifest['processed'] = dict(counts)
        log.info('Profiles processed=%s; status_counts=%s', len(entities), dict(counts))
    return database


def main(argv=None):
    parser = argparse.ArgumentParser(description='Commercial Registry enrichment (synthetic until RegiX access is configured).')
    parser.add_argument('--mode', choices=('synthetic', 'live'), required=True)
    parser.add_argument('--umis-db', type=Path, default=ROOT / 'data/combined.sqlite')
    parser.add_argument('--database', type=Path, default=ROOT / 'data/combined.sqlite')
    args = parser.parse_args(argv)
    try:
        database = run(args)
        print(f'Commercial profiles ready (UMIS + synthetic fields): {database}')
        return 0
    except RegistryError as exc:
        print(f'Commercial pipeline failed: {exc}')
    except (OSError, sqlite3.Error):
        print('Commercial pipeline failed: check the input database, output permissions and whether another writer is running.')
    except Exception:
        print('Commercial pipeline failed. Response details were not logged; inspect the code and sanitised run receipt.')
    return 1
