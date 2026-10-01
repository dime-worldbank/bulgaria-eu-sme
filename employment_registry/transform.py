"""Convert transient contract pages into an organisation-level summary."""

import json
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .runtime import RegistryError

DEFINITION_VERSION = 'employment-summary-v1'
# Only unambiguous duration codes are mapped. Amendment codes remain unknown.
TERM_CODES = {'001': 'permanent', '002': 'fixed_term', '003': 'fixed_term',
              '004': 'fixed_term', '005': 'fixed_term', '006': 'fixed_term', '017': 'fixed_term'}
METRICS = ('employee_count', 'active_contract_count', 'permanent_count', 'fixed_term_count',
           'other_term_count', 'unknown_term_count', 'full_time_count', 'part_time_count',
           'other_hours_count', 'unknown_hours_count', 'hours_reported_count', 'hours_missing_count')


def hours_bucket(code, value):
    # CodeHours gives the unit, not a full-time/part-time status.
    unit = {'1': 'daily', '2': 'weekly'}.get(str(code))
    if unit is None or value is None or isinstance(value, bool):
        return None
    try:
        hours = Decimal(str(value))
    except InvalidOperation:
        return None
    if not hours.is_finite() or hours <= 0 or hours > (8 if unit == 'daily' else 40):
        return None
    return unit + ':' + format(hours.normalize(), 'f')


def aggregate(source, identifier, as_of_date, page_size=100):
    # Employee identifiers and relationship keys exist only during this one summary.
    people, relationships = set(), set()
    missing_people = False
    terms, hours = Counter(), Counter()
    missing_hours, total, report_date, expected = 0, 0, None, None
    for page_number in range(10000):
        page = source.fetch_page(identifier, as_of_date, page_number, page_size)
        if (page.status != 'ok' or page.identifier != identifier or page.as_of_date != as_of_date.isoformat()
                or page.page != page_number or page.size != page_size or page.contracts_filter != 'Active'
                or type(page.last_page) is not bool):
            raise RegistryError('Employment page metadata does not match the requested snapshot.')
        if len(page.records) != len(page.record_keys) or len(page.records) > page_size:
            raise RegistryError('Employment page has inconsistent record metadata.')
        if not page.last_page and not page.records:
            raise RegistryError('Employment pagination made no progress.')
        if page.total_records is not None:
            if type(page.total_records) is not int or page.total_records < 0:
                raise RegistryError('Employment page has an invalid total.')
            if expected is not None and expected != page.total_records:
                raise RegistryError('Employment totals changed while reading pages.')
            expected = page.total_records
        try:
            datetime.fromisoformat(page.report_date.replace('Z', '+00:00'))
        except (ValueError, AttributeError):
            raise RegistryError('Employment report timestamp is invalid.') from None
        report_date = max(report_date or page.report_date, page.report_date)
        for record, key in zip(page.records, page.record_keys):
            if not isinstance(key, str) or not key or key in relationships:
                raise RegistryError('A relationship key is missing or repeated; refusing to double-count.')
            relationships.add(key)
            if record.get('ContractorBulstat') != identifier:
                raise RegistryError('Employment record belongs to a different organisation.')
            # The source adapter must resolve amendments and the exact end-date boundary.
            try:
                begin = date.fromisoformat(record['BeginDate'])
                end = date.fromisoformat(record['EndDate']) if record.get('EndDate') else None
            except (ValueError, KeyError, TypeError):
                raise RegistryError('Employment record has an invalid effective date.') from None
            if begin > as_of_date or end is not None and end <= as_of_date:
                raise RegistryError('A supposedly active relationship is outside its effective dates.')
            person = record.get('IndividualEIK')
            if isinstance(person, str) and person:
                people.add(person)
            else:
                missing_people = True
            terms[TERM_CODES.get(record.get('ContractGroundsCode'), 'unknown_term')] += 1
            bucket = hours_bucket(record.get('CodeHours'), record.get('WorkingHours'))
            if bucket is None:
                missing_hours += 1
            else:
                hours[bucket] += 1
            total += 1
        if page.last_page:
            break
    else:
        raise RegistryError('Employment pagination exceeded the permitted number of pages.')
    if expected is not None and total != expected:
        raise RegistryError('The employment response was incomplete.')
    row = {name: 0 for name in METRICS}
    row.update(employee_count=None if missing_people else len(people), active_contract_count=total,
               permanent_count=terms['permanent'], fixed_term_count=terms['fixed_term'],
               unknown_term_count=terms['unknown_term'], unknown_hours_count=total,
               hours_reported_count=sum(hours.values()), hours_missing_count=missing_hours,
               hours_distribution=json.dumps(dict(sorted(hours.items())), separators=(',', ':')),
               source_report_date=report_date)
    # No legal working-time norm is supplied: all full/part-time classifications are unknown.
    assert sum(row[name] for name in ('permanent_count', 'fixed_term_count', 'other_term_count', 'unknown_term_count')) == total
    assert row['hours_reported_count'] + row['hours_missing_count'] == total
    return row


def apply_privacy(row, minimum):
    # Demonstration only: suppress the entire row when any positive cell is small.
    # This also avoids revealing suppressed cells by subtracting from stored totals.
    cells = [row[name] for name in METRICS if row[name] is not None]
    cells += list(json.loads(row['hours_distribution']).values())
    if minimum and any(0 < count < minimum for count in cells):
        row.update({name: None for name in METRICS})
        row['hours_distribution'] = None
        return 'suppressed'
    return 'synthetic_only'
