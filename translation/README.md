# English database output

The main command includes translation by default:

```sh
python3 run_pipeline.py
```

To update the database without translation:

```sh
python3 run_pipeline.py --skip-translation
```

This skips the model and translation cache. It does not undo previously saved
translations. You can combine it with `--skip-umis` to keep the existing UMIS data.

To translate an existing shared database without downloading or regenerating data:

```sh
python3 -m translation
```

The step replaces readable Bulgarian text in the existing columns of
`data/combined.sqlite`. It adds no tables, columns, views or separate translated
database. The six-table structure and foreign keys stay the same.

## What changes

Organisation names, addresses, municipalities, districts, project titles and
descriptions, contract descriptions, statuses, funding labels and location text
inside JSON are translated into English. Text already written in English stays
unchanged. Common funding/status labels and known geographic names have fixed
translations. District fields use canonical labels, preserving the distinction
between Sofia City and Sofia district and avoiding mistranslations such as
Shumen becoming "Noise". Official `company_legal_status` and its review flag are
already English and are not machine-translated.

Identifiers, registry numbers, contract codes, dates, monetary fields, employee
counts and technical status values are never translated. A contract identifier may
therefore still contain Cyrillic characters: changing it would change the source
identifier. JSON keys, references and numeric literals retain their exact format.

This is machine translation, not a verified official English rendering. Names and
acronyms that remain untranslated are written in Latin characters; organisation
names and long descriptions should be reviewed before external publication.
The original source response remains in the extraction archives, not in extra
database columns.

## Setup and operation

Install the project requirements in the existing virtual environment:

```sh
python3 -m pip install -r requirements.txt
```

The translator uses the open-source Argos Bulgarian-to-English 1.9 model with
CTranslate2 and SentencePiece. The approximately 73 MB model is downloaded once
from the Argos project and checked against a pinned SHA-256 checksum. Later runs
work offline. Database text is never sent to a translation service. No API key or
per-use translation fee is needed.

- Model files: `data/translation-model/`.
- Run summary: `data/translation.log`.
- Reusable translations: `data/translation-cache.json` (source-text hashes and
  English results, not another database).

Repeated text is translated once, including text shared by entities and commercial
profiles. Long text is split at sentence or word boundaries to avoid model input
truncation. Empty, incomplete and still-Cyrillic results stop the operation.

A standalone translation uses one SQLite transaction: failure leaves previous
values in place. The main runner works on a temporary copy containing saved history
and publishes it only after extraction, enrichment, validation and any requested translation
all succeed. It refuses to overwrite a shared file changed by another writer while
the run was working. Temporary SQLite files are removed; logs and extraction
archives remain.

Syntax check: `python3 -m compileall -q translation`. The current checkout does not
contain the former `translation/tests` directory.

Model index: https://github.com/argosopentech/argospm-index
Inference documentation: https://opennmt.net/CTranslate2/
