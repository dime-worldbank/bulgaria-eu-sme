"""Official beneficiary status from UMIS project exports, never synthetic profiles."""
import re
from .source import DataError, xml_root


def parse_statuses(body):
    tables = xml_root(body).findall('./Tables/Table')
    rows = [[cell.findtext('Value', '') for cell in row.findall('./Cells/Cell')]
            for row in tables[1].findall('./Rows/Row')]
    required = ('Project proposal number', 'Beneficiary', 'Company legal status')
    if not rows or any(name not in rows[0] for name in required):
        raise DataError('UMIS export has no official beneficiary legal-status columns')
    result = {}
    for values in rows[1:]:
        if len(values) != len(rows[0]):
            raise DataError('Malformed legal-status export row')
        row = dict(zip(rows[0], values))
        project = re.sub(r'-C\d+$', '', row['Project proposal number'].strip())
        identifier = re.match(r'^(\d{9}(?:\d{4})?)\s', row['Beneficiary'].strip())
        status = row['Company legal status'].strip()
        if status not in ('Public', 'Private', ''):
            raise DataError(f'Unrecognised official company legal status: {status!r}')
        value = {'uin': identifier.group(1) if identifier else None, 'status': status or None}
        if project in result and result[project] != value:
            raise DataError(f'Conflicting beneficiary legal status for {project}')
        result[project] = value
    return result


def entity_statuses(entities, projects, records):
    if not isinstance(records, dict):
        raise DataError('Official legal statuses are missing; download fresh UMIS priority exports')
    result = {}
    for project, row in projects.items():
        record = records.get(project)
        if not record:
            raise DataError(f'Official beneficiary status record missing for {project}')
        entity = row['projectBeneficiary']['entityId']
        status = record.get('status')
        if status not in ('Public', 'Private', None):
            raise DataError('Invalid beneficiary legal status')
        # A project match and identifier match are both required for an assignment.
        if not record.get('uin') or not entities[entity].get('entityUin'):
            continue
        if record['uin'] != entities[entity]['entityUin']:
            raise DataError(f'Beneficiary identifier mismatch for {project}')
        if status:
            if entity in result and result[entity] != status:
                result[entity] = None  # Conflicting official records: retain as unknown.
            elif entity not in result:
                result[entity] = status
    return result
