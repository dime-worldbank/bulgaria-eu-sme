"""Broader official NACE labels derived from the unchanged four-digit class."""
import csv
from functools import lru_cache
from pathlib import Path
from .runtime import RegistryError

HIERARCHY_FIELDS = ('nace_section_code', 'nace_section', 'nace_division_code',
                    'nace_division', 'nace_group_code', 'nace_group', 'nace_class')


@lru_cache(maxsize=1)
def hierarchy():
    with Path(__file__).with_name('nace_rev2_hierarchy.csv').open(encoding='utf-8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    lookup = {row['economic_activity_code']: row for row in rows}
    if len(rows) != 615 or len(lookup) != len(rows) or any(not row.get(field) for row in rows for field in HIERARCHY_FIELDS):
        raise RegistryError('The bundled NACE Rev. 2 hierarchy is incomplete.')
    return lookup


def activity_fields(code):
    if code is None:
        return {field: None for field in (*HIERARCHY_FIELDS, 'subject_of_activity')}
    row = hierarchy().get(code)
    if row is None:
        raise RegistryError(f'Unknown NACE Rev. 2 class: {code!r}')
    return {**{field: row[field] for field in HIERARCHY_FIELDS},
            'subject_of_activity': row['nace_section']}


def ensure_activity_columns(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(commercial_profiles)')}
    for field in ('subject_of_activity', *HIERARCHY_FIELDS):
        if field not in columns:
            db.execute(f'ALTER TABLE commercial_profiles ADD COLUMN {field} TEXT')


def backfill_activities(db):
    """Upgrade saved profiles without regenerating synthetic assignments."""
    ensure_activity_columns(db)
    fields = ('subject_of_activity', *HIERARCHY_FIELDS)
    for entity, code in db.execute('SELECT entity_id,economic_activity_code FROM commercial_profiles').fetchall():
        values = activity_fields(code)
        db.execute('UPDATE commercial_profiles SET '+','.join(f'{field}=?' for field in fields)+' WHERE entity_id=?',
                   [*(values[field] for field in fields), entity])
