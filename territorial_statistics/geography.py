"""Explicit EKATTE district mapping; never infer a district from a municipality."""

import json
from pathlib import Path

DISTRICTS = json.loads(Path(__file__).with_name('districts.json').read_text(encoding='utf-8'))
BY_CODE = {d['code']: d for d in DISTRICTS}
BY_SOURCE = {d['source_name']: d for d in DISTRICTS}


def normalise(value):
    return ' '.join(value.strip().split()).casefold() if isinstance(value, str) else ''


ALIASES = {}
for district in DISTRICTS:
    for alias in [district['name'], district['source_name'], *district['aliases']]:
        key = normalise(alias)
        if key in ALIASES and ALIASES[key] != district['code']:
            raise ValueError(f'Ambiguous district alias: {alias}')
        ALIASES[key] = district['code']


def district_code(label):
    return ALIASES.get(normalise(label))


def mapping_report(db):
    mapped = 0
    unmapped = []
    for label, count in db.execute('SELECT entity_district, COUNT(*) FROM entities GROUP BY entity_district'):
        if district_code(label):
            mapped += count
        else:
            unmapped.append({'label': label, 'entities': count})
    return {'mapped_entities': mapped, 'unmapped': unmapped}


def create_mapping_view(db):
    # Preserve all original fields. The view supplies a separate join key for BI.
    # Include exact labels and their normalised forms; SQLite lower() only handles ASCII.
    aliases = {}
    for d in DISTRICTS:
        for label in [d['name'], d['source_name'], *d['aliases']]:
            aliases[label] = d['code']
            aliases[normalise(label)] = d['code']
    quote = lambda s: "'" + s.replace("'", "''") + "'"
    values = ','.join(f'({quote(label)},{quote(code)})' for label, code in sorted(aliases.items()))
    db.execute('DROP VIEW IF EXISTS entity_district_codes')
    db.execute(f'''CREATE VIEW entity_district_codes AS
        WITH aliases(label, code) AS (VALUES {values})
        SELECT e.entity_id, e.entity_district,
               COALESCE(exact.code, folded.code) AS district_code
        FROM entities e
        LEFT JOIN aliases exact ON trim(e.entity_district) = exact.label
        LEFT JOIN aliases folded ON lower(trim(e.entity_district)) = folded.label''')
