"""Replace Bulgarian text with English in the existing five tables."""

import argparse
import hashlib
import json
import logging
import re
import sqlite3
import time
from pathlib import Path

from .engine import CYRILLIC, LocalTranslator, ROOT

# These are readable fields. IDs, monetary values, dates and technical codes are excluded.
FIELDS = {
    'entities': ('entity_id', ('entity_name','entity_address','entity_city','entity_municipality','entity_district')),
    'projects': ('project_id', ('source_of_funding','name','description','status','place_of_execution','priority_axes')),
    'contract_records': ('record_id', ('entity_type','description')),
    'commercial_profiles': ('entity_id', ('registered_name','registered_municipality','registered_address','legal_form','subject_of_activity')),
}
JSON_FIELDS = {'place_of_execution', 'priority_axes'}
JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
GLOSSARY = {
    'ЕФРР': 'ERDF', 'ФСП': 'JTF',
    'гр.София': 'Sofia', 'гр. София': 'Sofia', 'София': 'Sofia',
    'София-Област': 'Sofia-Oblast',
    'София-Град': 'Sofia City', 'Столична': 'Sofia Municipality',
    'В изпълнение (от дата на стартиране)': 'In progress (from the start date)',
    'В изпълнение (временно спрян)': 'In progress (temporarily suspended)',
    'Приключен (към датата на приключване)': 'Completed (as of the completion date)',
    'Прекратен (към дата на прекратяване)': 'Terminated (as of the termination date)',
}


# Official district names must not be translated as ordinary words (e.g. Shumen).
from territorial_statistics.geography import DISTRICTS, BY_CODE, district_code
for district in DISTRICTS:
    for alias in district['aliases']:
        if CYRILLIC.search(alias):
            GLOSSARY.setdefault(alias, district['name'])


def text_parts(value, column):
    if not isinstance(value, str):
        return []
    if column not in JSON_FIELDS:
        return [value] if CYRILLIC.search(value) else []
    json.loads(value)  # Reject malformed JSON before editing anything.
    return [json.loads(match.group()) for match in JSON_STRING.finditer(value)
            if not value[match.end():].lstrip().startswith(':') and CYRILLIC.search(json.loads(match.group()))]


def replace_text(value, column, translations):
    if column not in JSON_FIELDS:
        if column == 'entity_district' and isinstance(value, str) and CYRILLIC.search(value):
            code = district_code(value)
            if code:
                return BY_CODE[code]['name']
        return translations.get(value, value)
    if value is None:
        return None
    # Replace string values only; JSON keys and numeric literals retain their exact bytes.
    def replace(match):
        if value[match.end():].lstrip().startswith(':'):
            return match.group()
        original = json.loads(match.group())
        return json.dumps(translations[original], ensure_ascii=False) if original in translations else match.group()
    return JSON_STRING.sub(replace, value)


def run(database, translator=None, cache_path=None, log=None):
    log = log or logging.getLogger('translation')
    db = sqlite3.connect(database.resolve().as_uri()+'?mode=rw', uri=True, timeout=30)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        if db.execute('PRAGMA application_id').fetchone()[0] != 1163218259:
            raise ValueError('Expected a shared pipeline database.')
        planned = []
        unique = set()
        names = set()
        for table, (key, columns) in FIELDS.items():
            # Translation can also run on a database that has not had the new field added yet.
            if table == 'commercial_profiles':
                available = {row[1] for row in db.execute('PRAGMA table_info(commercial_profiles)')}
                columns = tuple(c for c in columns if c != 'subject_of_activity' or c in available)
            for record in db.execute(f'SELECT {key},{",".join(columns)} FROM {table}'):
                values = dict(zip(columns, record[1:]))
                names.update(value for column, value in values.items() if table in ('entities', 'commercial_profiles') and column != 'subject_of_activity' and isinstance(value, str))
                parts = [text for column, value in values.items() for text in text_parts(value, column)]
                if parts:
                    unique.update(parts)
                    planned.append((table, key, record[0], values))
        if not unique:
            db.rollback()
            log.info('No Bulgarian text remains in readable fields.')
            return {'unique_texts': 0, 'updated_rows': 0}
        translator = translator or LocalTranslator(names=names)
        cache = {}
        if cache_path and cache_path.exists():
            cache = json.loads(cache_path.read_text(encoding='utf-8'))
        def cache_key(text):
            return hashlib.sha256((translator.version+'\0'+text).encode()).hexdigest()
        translations = {}
        missing = []
        for text in sorted(unique):
            value = GLOSSARY.get(text, cache.get(cache_key(text)))
            if isinstance(value, str) and value.strip() and not CYRILLIC.search(value):
                translations[text] = value
            else:
                missing.append(text)
        log.info('Unique texts=%s; new translations=%s', len(unique), len(missing))
        print(f'Translation: {len(missing)} new texts; {len(unique)-len(missing)} reused.', flush=True)
        for offset in range(0, len(missing), 32):
            batch = missing[offset:offset+32]
            results = translator.translate_many(batch)
            if len(results) != len(batch):
                raise ValueError('Translation returned an incomplete batch.')
            for source, result in zip(batch, results):
                if not isinstance(result, str) or not result.strip() or CYRILLIC.search(result):
                    raise ValueError('Translation returned empty or untranslated text.')
                translations[source] = result
                cache[cache_key(source)] = result
            # Save completed work outside SQLite, so retries do not repeat model inference.
            if cache_path:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = cache_path.with_suffix('.tmp')
                temporary.write_text(json.dumps(cache, ensure_ascii=False), encoding='utf-8')
                temporary.replace(cache_path)
            progress = min(offset+32, len(missing))
            print(f'Translation: {progress}/{len(missing)}', flush=True)
        for table, key, identity, values in planned:
            changed = {column: replace_text(value, column, translations) for column, value in values.items()
                       if text_parts(value, column)}
            sql = f'UPDATE {table} SET '+','.join(f'{column}=?' for column in changed)+f' WHERE {key}=?'
            db.execute(sql, [*changed.values(), identity])
        if db.execute('PRAGMA foreign_key_check').fetchone() or db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Database validation failed after translation.')
        db.commit()
        counts = {'unique_texts': len(unique), 'updated_rows': len(planned),
                  'transliterated_fragments': getattr(translator, 'transliterated_fragments', 0)}
        log.info('SUCCESS %s', counts)
        return counts
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Translate the readable fields of the shared database into English.')
    parser.add_argument('--database', type=Path, default=ROOT/'data/combined.sqlite')
    args = parser.parse_args(argv)
    log_path = ROOT/'data/translation.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger('translation')
    logger.setLevel(logging.INFO)
    handler = logging.FileHandler(log_path, encoding='utf-8')
    formatter = logging.Formatter('%(asctime)sZ %(levelname)s %(message)s')
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    try:
        logger.info('START offline Bulgarian-to-English translation')
        run(args.database, cache_path=ROOT/'data/translation-cache.json', log=logger)
        print('English database ready.', flush=True)
        return 0
    except Exception as exc:
        detail = 'Install the project requirements in this Python environment.' if isinstance(exc, ImportError) else str(exc)
        logger.error('FAILED %s: %s; database changes rolled back', type(exc).__name__, detail)
        print(f'Translation failed: {detail} The previous database text was preserved.', flush=True)
        return 1
    finally:
        logger.removeHandler(handler)
        handler.close()
