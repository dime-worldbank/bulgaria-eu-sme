# Official district employment

This module imports NSI's **Employees under labour contract at the end of the
month by statistical regions and districts**. It writes one observation per
district and month to `district_employment` in the existing `data/combined.sqlite`.
It does not change entity employment, projects, company profiles or Power BI files.
No `observation_status` column is added.

## Source and meaning

- [NSI series and metadata](https://www.nsi.bg/en/statistical-data/180/571)
- [Official time-series workbook](https://www.nsi.bg/sites/default/files/files/data/timeseries/Labour_1.1.1.2_EN.xlsx)
- [NSI district classification, Table 1](https://www.nsi.bg/en/press-release/administrative-territorial-and-territorial-division-of-the-republic-of-bulgaria-9010)

The inspected workbook covers January 2019–June 2026, with 90 monthly observations
for each of the 28 districts (2,520 rows). NSI publishes monthly observations
quarterly; the import uses the months actually published, not the computer's
current month. It does not estimate or carry counts forward into unpublished months.
The count is in **persons**, not thousands, and describes month-end employment
under labour contracts. It is not total employment including all self-employed people.
Some source observations are preliminary and may be revised; consult the archived
release and NSI metadata. No separate observation-status field is stored.

The workbook's multi-year sheet is read once. Annual sheets repeat its figures
and are not added again. A narrowly scoped ZIP/XML reader uses the Python standard
library, so there is no new Excel dependency. HTTP, retries and verified system
certificates use the project's existing downloader and `truststore` dependency.

## Run

The main `python3 run_pipeline.py` command now imports district figures after
entity employment and before translation. `--skip-umis` still refreshes NSI.
`--fresh` downloads and imports the full published NSI history into the rebuilt file.

To refresh only the official district series, leaving the other data alone:

```sh
python3 -m territorial_statistics
```

An existing shared database is required. The standalone command saves its changes
in one SQLite transaction. For an offline replay or a database-copy check:

```sh
python3 -m territorial_statistics --database /path/to/combined-copy.sqlite --input /path/to/Labour_1.1.1.2_EN.xlsx
```

`--input` also accepts the archived `.xlsx.gz` files. If replaying a different
official source URL, supply `--source-url`; the receipt records both that URL and
the local input path. Source downloads remain certificate-verified. `--ca-file`
can supply an IT-approved certificate bundle when needed.

## Table and revision handling

| Column | Meaning |
| --- | --- |
| `district_code` | Three-letter EKATTE district code; the stable geographic join key. |
| `district_name` | Canonical English label from the explicit mapping. |
| `as_of_date` | ISO month-end date, for example `2026-06-30`. |
| `employee_count` | Nonnegative integer; explicit source missing markers remain NULL. |
| `retrieved_at` | UTC time when this source file was read/downloaded. |
| `source_url` | Official source workbook URL. |
| `source_hash` | SHA-256 of the uncompressed workbook bytes. |

The primary key is `(district_code, as_of_date)`. Each refresh re-reads all
published history and upserts it, including corrections to old counts. Repeating
the import does not duplicate observations. Older saved months outside a future
rolling workbook's coverage remain available. A workbook ending before the saved
latest month is rejected instead of replacing the series with stale data.

Checks run before writes: series title and units, month headers, complete
month-end dates, all 28 distinct districts in every published month, contiguous
months, nonnegative whole-number counts and reconciliation to the six statistical
region totals. An empty cell is an error; explicit `:` and `..` missing markers
are NULL, never zero. Other unfamiliar labels/markers stop the import for review.
Integrity and foreign-key checks run before commit. Failed imports roll back.

Each run archives the raw workbook and a `receipts.json` with its timestamp,
URL and hash. `summary.json` records date coverage, insertions, revisions and
unmapped entity districts. `territorial_statistics.log` records requests and errors.
Standalone logs live under `data/territorial_statistics/runs/`; main-pipeline logs
live in that pipeline run's `territorial_statistics/` folder under `data/runs/`.

## Network failures

The main runner uses `--allow-cached` on normal updates. On a download/network
failure only, the module validates the saved series and retains it, printing a
warning with its latest observation date. The runner logs this warning and repeats
it after publication. The command returns exit code 2 for this specific condition;
the main runner recognises it as a valid cached result. Exit code 1 is a failure.

Malformed data, an invalid cache or a failed first import stops the pipeline.
`--fresh` never falls back to old NSI observations. The standalone command is
strict by default; opt into `--allow-cached` only when retained data is acceptable.

## Geography and Power BI

`districts.json` maps official workbook labels and known English/Bulgarian UMIS
district labels to EKATTE codes. It includes `Rousse` → `RSE`, `Sofia City` →
`SOF`, and `Sofia-Oblast` → `SFO`. **Sofia City and Sofia district are different.**
Names in the source are `Sofia cap.` and `Sofia`, respectively.

The new `entity_district_codes` view exposes `entity_id`, the original
`entity_district`, and the mapped `district_code`. Original entity columns stay
unchanged. The view includes every entity once; unknown labels get a NULL key.
The summary reports these labels, including untranslated/mistranslated values,
so they can be reviewed. There is no fuzzy matching and no inference from a
municipality's name. Updating the translation step can change the label; the
view reads current labels dynamically and supports both source and English names.

To use the benchmark later, import `district_employment` and merge
`entity_district_codes` into the entities query by `entity_id`. Build a shared
Districts dimension on `district_code`, and relate the Calendar date to
`district_employment[as_of_date]`. This module does not modify an existing report
or its relationships. Keep funding/firm-size cohort filters separate from the
official district population. Compare the same districts over the same available
months and show the latest common observation date.

The entity series currently uses synthetic employment and registered entity
locations. The NSI series is official district employment; its reporting geography
and coverage need to be considered before treating the two populations as directly
comparable. Use it as context, not evidence that funding caused a change. A
district benchmark is not a municipality-level estimate.

## Checks

```sh
python3 -m unittest discover -s territorial_statistics/tests -v
```

The tests use a small offline workbook and temporary databases. They cover
geography, year boundaries, units, malformed/incomplete data, revisions,
transaction rollback, cache failures and runner ordering/fresh imports. They do
not modify the published database or request live NSI data.
