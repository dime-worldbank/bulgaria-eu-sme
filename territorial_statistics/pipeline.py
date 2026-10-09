"""Archive, validate and upsert official district observations atomically."""

import argparse
import hashlib
import json
import logging
import sqlite3
import time
import urllib.error
import uuid
from datetime import datetime, timezone
from pathlib import Path

from eumis.source import Client, archive, read_file, utc_now
from shared_database.__main__ import APPLICATION_ID
from .geography import create_mapping_view, mapping_report
from .source import DataError, SOURCE_URL, parse_workbook, validate_records

ROOT = Path(__file__).resolve().parents[1]


def connect(database):
    db = sqlite3.connect(database.resolve().as_uri() + '?mode=rw', uri=True, timeout=30)
    if db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
        db.close()
        raise DataError('Expected an existing shared pipeline database')
    db.execute('PRAGMA foreign_keys=ON')
    return db


def cached_summary(database):
    db = connect(database)
    try:
        records = db.execute('SELECT district_code,district_name,as_of_date,employee_count FROM district_employment').fetchall()
        summary = validate_records(records)
        if db.execute("SELECT 1 FROM district_employment WHERE length(source_hash)!=64 OR source_url='' OR retrieved_at='' LIMIT 1").fetchone():
            raise DataError('Cached provenance is incomplete')
        return summary
    finally:
        db.close()


def load(database, records, retrieved_at, source_url, source_hash):
    validate_records(records)
    db = connect(database)
    try:
        db.execute('BEGIN IMMEDIATE')
        # Execute each statement without executescript(), which would commit early.
        for statement in Path(__file__).with_name('schema.sql').read_text().split(';'):
            if statement.strip():
                db.execute(statement)
        old = {(code, day): (name, count) for code, name, day, count in db.execute(
            'SELECT district_code,district_name,as_of_date,employee_count FROM district_employment')}
        incoming = {(code, day): (name, count) for code, name, day, count in records}
        first, latest = min(day for _, day in incoming), max(day for _, day in incoming)
        if old and latest < max(day for _, day in old):
            raise DataError('Source ends earlier than the saved series; refusing stale input')
        if any(first <= day <= latest and (code, day) not in incoming for code, day in old):
            raise DataError('Source would omit saved observations inside its date range')
        inserted = sum(key not in old for key in incoming)
        revised = sum(key in old and value != old[key] for key, value in incoming.items())
        db.executemany('''INSERT INTO district_employment VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(district_code,as_of_date) DO UPDATE SET
                district_name=excluded.district_name, employee_count=excluded.employee_count,
                retrieved_at=excluded.retrieved_at, source_url=excluded.source_url,
                source_hash=excluded.source_hash''',
            [(code, name, day, count, retrieved_at, source_url, source_hash) for code, name, day, count in records])
        create_mapping_view(db)
        summary = validate_records(db.execute('SELECT district_code,district_name,as_of_date,employee_count FROM district_employment').fetchall())
        mapping = mapping_report(db)
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise DataError('Database checks failed')
        db.commit()
        return {**summary, 'inserted': inserted, 'revised': revised, 'entity_mapping': mapping}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def run(database, directory, input_path=None, source_url=SOURCE_URL, ca_file=None, timeout=30, attempts=3):
    directory.mkdir(parents=True, exist_ok=True)
    client = Client(directory, timeout=timeout, attempts=attempts, ca_file=ca_file)
    receipts = client.receipts
    try:
        if input_path:
            body = read_file(input_path)
            receipts.append({'url': source_url, 'input_file': str(input_path.resolve()),
                             'retrieved_at': utc_now(), **archive(body, directory/'district-employment.xlsx.gz')})
        else:
            body = client.get(source_url, 'district-employment.xlsx',
                              'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        records, source_summary = parse_workbook(body)
        result = load(database, records, receipts[-1]['retrieved_at'], source_url,
                      hashlib.sha256(body).hexdigest())
        result['source'] = source_summary
        (directory/'summary.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        return result
    finally:
        (directory/'receipts.json').write_text(json.dumps(receipts, ensure_ascii=False, indent=2), encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Import official NSI month-end district employment; entity employment stays unchanged.')
    parser.add_argument('--database', type=Path, default=ROOT/'data/combined.sqlite')
    parser.add_argument('--archive-dir', type=Path)
    parser.add_argument('--input', type=Path, help='Read a saved official workbook instead of downloading it')
    parser.add_argument('--source-url', default=SOURCE_URL)
    parser.add_argument('--ca-file', help='Optional trusted CA bundle; HTTPS verification remains enabled')
    parser.add_argument('--timeout', type=float, default=30)
    parser.add_argument('--attempts', type=int, default=3)
    parser.add_argument('--allow-cached', action='store_true',
                        help='On download failure only, validate and retain saved observations (exit code 2)')
    args = parser.parse_args(argv)
    if args.timeout <= 0 or args.attempts < 1:
        parser.error('--timeout and --attempts must be positive')
    directory = args.archive_dir or ROOT/'data/territorial_statistics/runs'/(
        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger('territorial_statistics')
    logger.setLevel(logging.INFO)
    handler = logging.FileHandler(directory/'territorial_statistics.log', encoding='utf-8')
    formatter = logging.Formatter('%(asctime)sZ %(levelname)s %(message)s')
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    download_logger = logging.getLogger('eumis')
    old_level = download_logger.level
    download_logger.setLevel(logging.INFO)
    download_logger.addHandler(handler)
    try:
        try:
            result = run(args.database, directory, args.input, args.source_url,
                         args.ca_file, args.timeout, args.attempts)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if not args.allow_cached or args.input:
                raise
            result = cached_summary(args.database)
            result.update({'cached': True, 'download_error': str(exc)})
            (directory/'summary.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
            logger.warning('DOWNLOAD FAILED; retained validated NSI data: %s', result)
            print(f"WARNING: NSI download failed ({exc}). Retained saved district data through {result['latest_month']}.", flush=True)
            return 2
        logger.info('SUCCESS %s', result)
        print(f"NSI district employment: {result['rows']} observations, {result['districts']} districts, "
              f"{result['first_month']} to {result['latest_month']}; {result['inserted']} added, {result['revised']} revised.", flush=True)
        if result['entity_mapping']['unmapped']:
            logger.warning('Unmapped entity districts: %s', result['entity_mapping']['unmapped'])
            print(f"WARNING: Unmapped entity district labels: {result['entity_mapping']['unmapped']}", flush=True)
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.exception('FAILED; district import not completed')
        print(f'NSI district import failed: {exc}. Existing observations retained.', flush=True)
        return 1
    finally:
        logger.removeHandler(handler)
        download_logger.removeHandler(handler)
        download_logger.setLevel(old_level)
        handler.close()
