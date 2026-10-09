"""Read NSI's published multi-year XLSX table with the Python standard library."""

import calendar
import io
import posixpath
import re
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from .geography import BY_SOURCE

SOURCE_URL = 'https://www.nsi.bg/sites/default/files/files/data/timeseries/Labour_1.1.1.2_EN.xlsx'
TITLE = 'EMPLOYEES UNDER LABOUR CONTRACT AT THE END OF THE MONTH BY STATISTICAL REGIONS AND DISTRICTS'
NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
REL_ID = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
MONTHS = {s: i for i, s in enumerate(('I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI', 'XII'), 1)}
GROUPS = {
    'Severozapaden': {'VID', 'VRC', 'LOV', 'MON', 'PVN'},
    'Severen tsentralen': {'VTR', 'GAB', 'RAZ', 'RSE', 'SLS'},
    'Severoiztochen': {'VAR', 'DOB', 'TGV', 'SHU'},
    'Yugoiztochen': {'BGS', 'SLV', 'SZR', 'JAM'},
    'Yugozapaden': {'BLG', 'KNL', 'PER', 'SFO', 'SOF'},
    'Yuzhen tsentralen': {'KRZ', 'PAZ', 'PDV', 'SML', 'HKV'},
}


class DataError(ValueError):
    """Source does not match the agreed series or cannot be loaded safely."""


def xml(body):
    if b'<!DOCTYPE' in body.upper() or b'<!ENTITY' in body.upper():
        raise DataError('XML declarations are not supported')
    return ET.fromstring(body)


def column_number(cell):
    match = re.fullmatch(r'([A-Z]+)[1-9][0-9]*', cell or '')
    if not match:
        raise DataError(f'Invalid XLSX cell reference: {cell}')
    value = 0
    for letter in match[1]:
        value = value * 26 + ord(letter) - ord('A') + 1
    return value


def read_sheet(archive, path, strings):
    rows = {}
    for row in xml(archive.read(path)).findall('m:sheetData/m:row', NS):
        row_id = int(row.get('r'))
        if row_id in rows:
            raise DataError('Duplicate worksheet row')
        cells = {}
        for cell in row.findall('m:c', NS):
            column = column_number(cell.get('r'))
            if column in cells:
                raise DataError('Duplicate worksheet cell')
            if cell.find('m:f', NS) is not None:
                raise DataError('Expected published values, not formulas')
            kind = cell.get('t')
            value = cell.find('m:v', NS)
            if kind == 'inlineStr':
                value = ''.join(t.text or '' for t in cell.findall('m:is//m:t', NS))
            elif value is None:
                value = None
            elif kind == 's':
                value = strings[int(value.text)]
            elif kind in (None, 'n', 'str'):
                value = value.text
            else:
                raise DataError(f'Unsupported XLSX cell type: {kind}')
            cells[column] = value
        rows[row_id] = cells
    return rows


def employee_count(value):
    # Explicit missing markers remain NULL; blank published cells are an error.
    if value in (':', '..'):
        return None
    if value is None or not str(value).strip():
        raise DataError('Missing cell in a published district/month')
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise DataError(f'Invalid employee count: {value}') from exc
    if not number.is_finite() or number < 0 or number != number.to_integral_value():
        raise DataError(f'Employee counts must be nonnegative whole numbers: {value}')
    if number > 2**63 - 1:
        raise DataError('Employee count exceeds SQLite integer range')
    return int(number)


def validate_records(records, today=None):
    today = today or date.today()
    expected = {d['code'] for d in BY_SOURCE.values()}
    by_month = {}
    for code, name, day, count in records:
        observed = date.fromisoformat(day)
        if day != observed.isoformat() or observed.day != calendar.monthrange(observed.year, observed.month)[1] or observed >= today.replace(day=1):
            raise DataError(f'Expected a completed month-end: {day}')
        district = next((d for d in BY_SOURCE.values() if d['code'] == code), None)
        if district is None or name != district['name']:
            raise DataError(f'Unknown district code/name: {code}/{name}')
        if count is not None and (type(count) is not int or count < 0):
            raise DataError('Invalid cached employee count')
        codes = by_month.setdefault(day, set())
        if code in codes:
            raise DataError(f'Duplicate district/month: {code}/{day}')
        codes.add(code)
    if not by_month or any(codes != expected for codes in by_month.values()):
        raise DataError('Every published month must contain all 28 districts')
    months = sorted(by_month)
    ordinals = [date.fromisoformat(day).year * 12 + date.fromisoformat(day).month for day in months]
    if ordinals != list(range(ordinals[0], ordinals[-1] + 1)):
        raise DataError('Missing month in the published series')
    return {'rows': len(records), 'districts': len(expected), 'months': len(months), 'first_month': months[0], 'latest_month': months[-1]}


def parse_workbook(body, today=None):
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            if sum(info.file_size for info in archive.infolist()) > 32 * 1024 * 1024:
                raise DataError('Uncompressed workbook exceeds 32 MiB')
            strings = []
            if 'xl/sharedStrings.xml' in archive.namelist():
                strings = [''.join(t.text or '' for t in item.findall('.//m:t', NS))
                           for item in xml(archive.read('xl/sharedStrings.xml'))]
            links = {r.get('Id'): r.get('Target') for r in xml(archive.read('xl/_rels/workbook.xml.rels'))}
            candidates = []
            for sheet in xml(archive.read('xl/workbook.xml')).findall('m:sheets/m:sheet', NS):
                target = links[sheet.get(REL_ID)]
                path = posixpath.normpath(target.lstrip('/') if target.startswith('/') else 'xl/' + target)
                if not path.startswith('xl/worksheets/'):
                    raise DataError('Unexpected worksheet path')
                rows = read_sheet(archive, path, strings)
                # Read the multi-year sheet once. Annual tabs repeat the same values.
                headers = rows.get(4, {})
                years = [v for c, v in headers.items() if c > 1 and re.fullmatch(r'20\d{2}\*?', str(v))]
                if len(years) > 1:
                    candidates.append((sheet.get('name'), rows))
    except (zipfile.BadZipFile, ET.ParseError, KeyError, IndexError, TypeError) as exc:
        raise DataError('Invalid or unsupported NSI XLSX workbook') from exc
    if len(candidates) != 1:
        raise DataError('Expected exactly one multi-year employment table')
    sheet_name, rows = candidates[0]
    if rows.get(2, {}).get(1) != TITLE or str(rows.get(3, {}).get(1)).strip() != '(Numbers)' or rows.get(4, {}).get(1) != 'Statistical regions':
        raise DataError('Unexpected series title, units or geography header')
    periods = {}
    year = None
    for column, label in sorted(rows.get(5, {}).items()):
        if column == 1 or label is None:
            continue
        heading = rows[4].get(column)
        if heading is not None:
            if not re.fullmatch(r'20\d{2}\*?', str(heading)):
                raise DataError('Invalid year header')
            year = int(str(heading).rstrip('*'))
        if year is None or label not in MONTHS:
            raise DataError('Invalid year/month header')
        month = MONTHS[label]
        periods[column] = date(year, month, calendar.monthrange(year, month)[1]).isoformat()
    if not periods or list(periods) != list(range(2, max(periods) + 1)) or len(set(periods.values())) != len(periods):
        raise DataError('Duplicate or missing month headers')
    records, seen, totals = [], set(), {}
    for row_id, cells in sorted(rows.items()):
        if row_id <= 5:
            continue
        label = str(cells.get(1) or '').strip()
        if label.startswith('-'):
            label = label[1:].strip()
            district = BY_SOURCE.get(label)
            if district is None or district['code'] in seen:
                raise DataError(f'Unknown or duplicate district row: {label}')
            seen.add(district['code'])
            for column, day in periods.items():
                records.append((district['code'], district['name'], day, employee_count(cells.get(column))))
        elif label in GROUPS:
            if label in totals:
                raise DataError('Duplicate statistical region')
            totals[label] = {day: employee_count(cells.get(column)) for column, day in periods.items()}
        elif any(value is not None for column, value in cells.items() if column > 1):
            raise DataError(f'Unexpected data row: {label}')
    summary = validate_records(records, today)
    if set(totals) != set(GROUPS):
        raise DataError('Missing statistical region control totals')
    values = {(code, day): count for code, _, day, count in records}
    for region, codes in GROUPS.items():
        for day, total in totals[region].items():
            counts = [values[code, day] for code in codes]
            if total is not None and all(n is not None for n in counts) and sum(counts) != total:
                raise DataError(f'Districts do not reconcile to {region}/{day}')
    return records, {**summary, 'sheet': sheet_name}
