# Bulgaria EU funds database

Last reviewed against the pipeline and database: **14 October 2026**.

This project brings together information about organisations involved in the
**Programme "Competitiveness and Innovation in Enterprises" 2021–2027** in Bulgaria (programme `8010785`).
It is part of the Bulgaria data case study for the DG REGIO partnership.
UMIS requests programme `8010785` and accepts project IDs starting with
`BG16RFPR001`. The full programme is imported, including technical assistance
and financial instruments; this is not an SME-only extract. The validated October
2026 extract reports ERDF for all projects, so an ERDF/JTF split has no JTF category.
Empty priority axes are accepted only when the official portal explicitly states
that they contain no procedures.

The output is one file: **`data/combined.sqlite`**. It contains the projects,
organisations, contracts, company profiles, entity employment and official district employment figures.
Readable text is translated into English by default; translation can be skipped.

Employment tracking excludes entities with official UMIS
`entities.company_legal_status = 'Public'`, including their historical snapshots
and all participation roles in `entity_projects`. Private and unknown-status
entities remain included. The full projects, entities and commercial-profile
portfolio is retained. Status is imported from the beneficiary classification in
UMIS project XML exports, verified against project ID and UIC; it is not inferred
from names or synthetic registry fields. Non-beneficiary participants may have
unknown status. Conflicting Public/Private records are retained as unknown and
flagged in `company_legal_status_review` for review. See
[the population rules](#official-legal-status-and-employment-population) and
[the Power BI instructions](#connecting-eligible-entities-to-funding-in-power-bi).

**The UMIS data is real. The registry connections are still being developed.**
Company profiles reuse names and locations from UMIS and fill missing fields with
synthetic values. Entity employment figures are entirely synthetic; the separate
NSI district employment series is official data. RegiX access has not
yet been configured.

The four data pipelines have separate folders and share the same database:

| Pipeline | Folder | What it adds | Current source |
| --- | --- | --- | --- |
| UMIS | `eumis/` | Projects, organisations, contracts, priority axes and official beneficiary legal status. | Live public data. |
| Commercial Registry | `commercial_registry/` | A company profile for each organisation. | Known UMIS details, with synthetic values for missing company information. |
| Employment Registry | `employment_registry/` | Monthly employee and contract counts for eligible non-Public entities. | Synthetic records, summarised before saving. |
| Territorial statistics | `territorial_statistics/` | Month-end employment for all 28 districts. | Official NSI time-series workbook. |

Jump to the [Commercial Registry](#commercial-registry) or
[Employment Registry](#employment-registry) sections for their fields and update rules.

## Run the pipeline

Once the setup below is complete, run this from the repository folder:

```sh
python3 run_pipeline.py
```

The command downloads the latest UMIS data, updates the company profiles and
entity employment history, imports the NSI district series, then translates the text into English. Open
`data/combined.sqlite` when it finishes.

The UMIS download opens the public Open Data page first and keeps that session
for the API and priority-axis requests. Direct API requests can otherwise receive
an HTML "Request Rejected" page, even with HTTP status 200. Priority searches and
exports also send their referring portal page. Explicit "Request Rejected" responses
use the same bounded retry policy as temporary network failures (three attempts by
default). Each downloaded attempt is archived separately and recorded in the
receipts. Persistent rejections still stop the run, with the support ID in the
error; no HTML page is accepted as programme data. An ordinary unexpected HTML
page fails immediately rather than being treated as a temporary rejection.
HTTPS certificate checks stay enabled, and session cookies are not written to logs.

To rebuild everything as on a first run:

```sh
python3 run_pipeline.py --fresh
```

This downloads UMIS again and creates the database from scratch. If a shared
database already exists, it is backed up under `data/backups/` first.
Normal updates and `--skip-umis` refuse a saved database from another programme;
use `--fresh` for the initial switch to programme `8010785`. Commercial
profiles and synthetic employment history within each entity's observation window are regenerated;
saved registry history is not reused. The current database is replaced only after
every step succeeds, so you do not need to delete the `data` folder. This option
cannot be combined with `--skip-umis`. It still needs the live UMIS website to
return valid data; deleting local files cannot resolve a rejected download.
The NSI step imports its complete published history; a fresh rebuild cannot use
cached NSI observations if the source is unavailable.

To update the database without running English translation:

```sh
python3 run_pipeline.py --skip-translation
```

This skips the translation model and leaves newly downloaded text in its source
language. It does not undo translations already stored in the database.

To keep the UMIS data already in the database and update the other parts:

```sh
python3 run_pipeline.py --skip-umis
```

This option needs a database from a previous full run with the official legal-status
columns. It reuses saved classifications; it does not download new Public/Private
statuses. After upgrading from an older database, run the full command once first.
Both skip options can be combined:

```sh
python3 run_pipeline.py --skip-umis --skip-translation
```

## First-time setup

Use Python 3.11 or newer, with SQLite 3.37 or newer. Open a terminal in the
repository folder and follow the instructions for your computer.

### macOS or Linux

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python run_pipeline.py
```

For later runs, you can use the project's Python directly, without activating
the environment again:

```sh
.venv/bin/python run_pipeline.py
```

### Windows — PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_pipeline.py
```

For later runs, only the last command is needed. There is no need to change the
PowerShell execution policy.

The first translation downloads a language model of about 73 MB. Later
translations use the saved model. Each computer needs its own setup; share the
repository and `requirements.txt`, rather than copying the `.venv` folder.

## What happens during a run?

1. **UMIS downloads the programme data**, matches priority axes and imports official beneficiary legal status from the project XML exports.
2. **The shared database is updated**, preserving source organisations and saved registry history until the employment population rules are applied.
3. **Commercial profiles are refreshed**, using available UMIS details first.
4. **Employment rules are applied**: confirmed Public entities are excluded and their historical snapshots are removed. Missing months are added for eligible entities, starting six months before their earliest linked project across all roles (January 2023 at the earliest). Rows outside eligible observation windows are removed.
5. **Official NSI district employment is refreshed**, including revisions to published history.
6. **Readable text is translated into English**, unless `--skip-translation` is set.

The finished database is checked in both cases.

All of this happens in a temporary copy. The main `combined.sqlite` is replaced
only when every step succeeds. If a step fails, the previous database remains
available and the reason is recorded in the logs.
On normal updates, an NSI network outage can retain an already validated district
series with an explicit warning. Invalid NSI data, a missing cache or a fresh
rebuild still stops the run. See the [district import notes](territorial_statistics/README.md).

Temporary database files are removed afterward. You do not need a separate
`regions.sqlite` for the normal workflow. Extraction logs and source downloads
are kept so a run can be checked later.

Run one update at a time. If another process changes the main database during a
run, the runner stops rather than overwriting those changes.

## The six tables

| Table | What it contains |
| --- | --- |
| `entities` | The full UMIS organisation catalogue, including official `company_legal_status` and `company_legal_status_review` fields. Public entities remain here. |
| `projects` | Programme projects, their beneficiaries, funding and priority axes. |
| `contract_records` | The contract records reported by UMIS. |
| `commercial_profiles` | One current profile per organisation, including its name, address, legal form, activity and capital. |
| `employment_snapshots` | Synthetic monthly summaries for eligible entities with an observation window; no confirmed Public entities. |
| `district_employment` | Official NSI employment per district and published month-end; separate from entity snapshots. |

`entity_id` connects each organisation to its commercial profile and employment
history. Both links are enforced by the database. The project and contract tables
also have their own relationships:

```mermaid
erDiagram
    entities o|--o{ projects : beneficiary
    projects o|--o{ contract_records : project
    entities o|--o{ contract_records : participant
    entities ||--o| commercial_profiles : profile
    entities ||--o{ employment_snapshots : monthly_history
```

A refresh replaces the current projects and contracts. It updates known entities
and adds new ones, while retaining older entities so their historical records
stay connected. An entity remaining in the database does not, by itself, mean
it is still involved in a current project.

Some repeating details, such as partners, payments and project locations, are
stored as JSON lists within a column. This keeps the structure compact. Example
queries are in [registry_queries.sql](registry_queries.sql).

### Priority axes

UMIS does not provide the priority axis directly in its Open Data response. The
pipeline downloads the official project lists for each axis and matches them by
project ID. The result is stored in `projects.priority_axes`.

A project can belong to more than one axis, so this column contains a list.
The main command requires every project to have a match before publishing the
new database.

### Official legal status and employment population

The UMIS project XML exports provide the beneficiary's **Company legal status**.
The importer checks the project ID and beneficiary UIC/EIK against the API before
assigning that status to `entities`. It does not infer status from an organisation
name, legal form, ownership suffix or synthetic company profile.

| Official classification | Stored `company_legal_status` | Employment treatment |
| --- | --- | --- |
| Consistently Public | `Public` | Excluded from all employment months and all roles in `entity_projects`. |
| Consistently Private | `Private` | Eligible, subject to an observation window and identifier availability. |
| Missing or unverified classification | `NULL` | Retained as unknown; not assumed to be Private. |
| Conflicting Public/Private records for the same entity | `NULL` | Retained as unknown and flagged in `company_legal_status_review`. |

The export classifies beneficiaries. A partner, contractor or subcontractor that
is also a classified beneficiary uses its known status in every role. Participants
without a verified beneficiary classification remain unknown. An identifier
mismatch stops the import rather than attaching a status to the wrong entity.

On each successful employment update, existing snapshots for confirmed Public
entities are removed, and new ones are not generated. The filtered
`entity_projects` view also omits these entities. The full `entities`, `projects`,
`contract_records` and `commercial_profiles` portfolio remains available. Unknown
and conflicting-status entities remain eligible; their employment is still synthetic.

At the verified 14 October 2026 update, six Public entities were excluded.
There were 5,691 Private entities and 2,233 unknown-status entities, including
Balkancar-Zarya AD (UIC `814191256`), retained with a conflict review flag.
These are dated counts, not fixed thresholds used by the pipeline.

The exclusion does not change the official NSI district population.

## Commercial Registry

This part adds company information to the organisations already found in UMIS.
It lives in `commercial_registry/` and writes to `commercial_profiles` in the
same `data/combined.sqlite` file.

Each profile is linked to `entities` through `entity_id`. The organisation's
`registry_identifier` is the identifier intended for the future RegiX lookup.
This lets you connect a company's profile to its projects without matching names.

### What is saved?

The table below lists columns stored in `commercial_profiles`. **Company legal
status is also saved**, but the UMIS importer stores it in the linked `entities`
table because it comes from the official UMIS beneficiary classification.
It is separate from the synthetic `commercial_profiles.legal_form` field.

| Linked field in `entities` | Meaning and current source |
| --- | --- |
| `company_legal_status` | Official UMIS `Public` or `Private`; NULL when unknown or conflicting. Confirmed Public entities are excluded from employment tracking. |
| `company_legal_status_review` | Review flag for conflicting official Public/Private records. The entity remains included with unknown status. |

Join `commercial_profiles.entity_id` to `entities.entity_id` to access these fields
alongside a company profile. See [the classification rules](#official-legal-status-and-employment-population).

**Columns stored in `commercial_profiles`:**

| Columns | Meaning and current source |
| --- | --- |
| `entity_id`, `registry_identifier` | The link to the UMIS entity and its organisation identifier. |
| `registered_name` | The UMIS name, with a synthetic fallback if missing. |
| `registered_municipality`, `registered_address` | The UMIS location, with synthetic fallbacks where missing. |
| `legal_form` | The company's legal form; currently synthetic. |
| `economic_activity_code` | The unchanged synthetic four-digit NACE Rev. 2 class code, such as `25.11`, stored as text. |
| `subject_of_activity` | Official English description of the class's section; the default broad dashboard grouping. |
| `nace_section_code`, `nace_section` | Section letter and official label, for example `C` / Manufacturing. `subject_of_activity` uses this label. |
| `nace_division_code`, `nace_division` | Two-digit division code and official label, retained for drill-down. |
| `nace_group_code`, `nace_group` | Three-digit group code and official label, for example `25.1`. |
| `nace_class` | Official detailed description of `economic_activity_code`, retained for drill-down. |
| `capital_amount`, `capital_currency` | Registered capital and its currency; currently synthetic. |
| `lookup_status` | Whether the identifier can be used by the current test source. |
| `retrieved_at` | When the profile was last refreshed. |

Activity assignments use the 615 classes in the bundled
[Eurostat NACE Rev. 2 list](https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/codelist/ESTAT/nace_r2?format=TSV).
Each organisation keeps the same assignment across reruns. The codes and labels
are official, but their assignment to organisations is random and does not describe
those organisations' real activities. This is a test distribution, not a model of
the programme's sector mix.

### Activity granularity in the dashboard

The default `subject_of_activity` now uses **sections** (21 categories), rather
than detailed classes (615). The bundled official `nace_rev2_hierarchy.csv` also
provides **divisions** (88), **groups** (272) and class descriptions. Its source URL,
retrieval timestamp and source checksum are recorded in
`commercial_registry/nace_rev2_hierarchy_source.json`.

Existing synthetic class assignments are preserved. Broader categories are their
actual NACE parents, not newly generated activities. Older profiles gain the new
fields automatically; `economic_activity_code` continues to store the class code.
Section, division and group codes remain text, preserving leading zeros.

After copying the updated SQLite file, refresh Power BI. Visuals and slicers using
`subject_of_activity` will show section labels. To enable drill-down, create a
hierarchy in `commercial_profiles` using
`nace_section` → `nace_division` → `nace_group` → `nace_class`.
Load the new columns through Power Query and apply the changes if they are not yet
visible in the model. The pipeline does not edit the report's field parameter or
create the Power BI hierarchy automatically. The labels are official, but the
entity-to-class assignment is still synthetic at every level.

Registered capital is intended to come from RegiX field `00310`. Paid-in capital
is a different field (`00320`) and is not included. Amounts are stored as decimal
text to preserve their value. The sample currency is EUR; the live response's
currency still needs to be verified. Unknown capital is `NULL`, not zero.

There is **one current profile per entity**. Rerunning the pipeline updates that
profile without adding a duplicate. It does not keep a monthly history of company
profiles. Known UMIS details are retained even when an identifier is missing or
unsupported. A status of `ok` means the test source accepts the identifier; it does
not confirm a real registry match.

After the first full run, refresh just these profiles with:

```sh
python3 -m commercial_registry --mode synthetic
```

The future source is RegiX **GetActualStateV3**. Live access is not implemented:
credentials alone will not enable it. The connection and response handling still
need to be completed. See the [commercial module notes](commercial_registry/README.md)
for the selected API fields.

## Employment Registry

This part tracks synthetic employment over time for eligible entities linked to
UMIS projects, including beneficiaries, partners, contractors and subcontractors.
Confirmed Public entities are excluded; Private and unknown-status entities remain
eligible. The official status rule applies across every participation role.
It lives in `employment_registry/` and writes to `employment_snapshots` in
`data/combined.sqlite`. Every row links back to `entities` through `entity_id`.

### How the monthly history works

There is **one row per tracked eligible entity per completed month**, identified by `entity_id`
and `as_of_date`. The date is the last day of that month.

Each entity's history starts six calendar months before its earliest linked project
start date, at that month's end. A project starting on 19 July 2023 gets observations
from 31 January 2023; one starting on 13 February 2024 starts at 31 August 2023.
The earliest project across all roles determines the window. January 2023 is the
earliest available month. An entity is counted once, even when it has several
roles or projects. History continues after project end.

Later runs add newly completed months and fill gaps, while skipping successful
rows already saved. Rows before the observation window are removed in the same
transaction. If a later extract omits an eligible entity's projects, its saved
window and history are retained. This retention does not override the Public
exclusion: a confirmed Public entity's saved history is removed. New entities without a dated project link are reported in
the log; a start date is not invented for them.
For example, a run in October 2026 includes September 2026; a run in November can
add October without replacing September.

No monthly scheduler has been installed. Running the pipeline each month is enough
to extend the history. The synthetic history does not establish that an organisation
actually existed or employed people during those months.

### Connecting eligible entities to funding in Power BI

The employment pipeline creates a view called `entity_projects`. It has one unique
`entity_id`–`project_id` pair for each beneficiary, partner, contractor or
subcontractor link **whose entity is not confirmed Public**. It reads the existing
tables without storing duplicate links and is recreated when the employment
module runs. The view can be imported as another query in Power BI.

Connect `projects[project_id]` to `entity_projects[project_id]` one-to-many,
with single direction from projects. The entities-to-bridge relationship is also
one-to-many. If the direct entities-to-projects beneficiary relationship is active,
keep the entities-to-bridge relationship inactive to avoid competing filter paths.
Employment measures activate that bridge relationship with `USERELATIONSHIP` and
disable the direct beneficiary path with `CROSSFILTER(..., NONE)` when selecting
participants across all roles. Preserve the report's existing relationship design.

Measures use distinct IDs from the filtered view to select employment records.
The funding filter therefore selects eligible participants across all roles rather
than only beneficiaries. Refreshing the database does not update DAX measures
that still select `beneficiary_entity_id`.

An eligible entity connected to several funding groups can appear in each group,
but is counted once overall. The currently inspected programme extract contains
ERDF projects only. A whole project's value must not be repeated and added once per
participant. Project value per net additional employee is an association, not a
verified cost of job creation. Confirmed Public entities are already excluded
from the employment snapshots and this view. All entity employment figures are
still synthetic.

After replacing the SQLite source file, refresh `entities`, `entity_projects`
and `employment_snapshots` in Power BI. For employment-page entity counts that
read `entities` directly, add `entities[company_legal_status]` to the page filters:
keep **Private** and **(Blank)** selected and leave **Public** unchecked. Blank
includes unclassified entities and the flagged conflict; selecting only Private
would incorrectly exclude the unknown population. Keep programme-wide portfolio
counts separate from this employment population filter. Refreshing SQLite does
not edit the report's DAX or filters automatically.

For contractors, project start is the agreed reference point; it need not match
the beginning of their contract. Former participants retained only through saved
history have no current project link from which to assign a funding source.

### What is saved?

| Columns | What they tell you |
| --- | --- |
| `entity_id`, `registry_identifier` | Which organisation the figures belong to. |
| `as_of_date` | The month-end date the figures describe. |
| `employee_count` | The number of distinct people. |
| `active_contract_count` | The number of active employment relationships. One person can have several. |
| `permanent_count`, `fixed_term_count`, `other_term_count`, `unknown_term_count` | Contract counts grouped by duration. |
| `full_time_count`, `part_time_count`, `other_hours_count`, `unknown_hours_count` | Contract counts grouped by working-time status, where that status can be established. |
| `hours_reported_count`, `hours_missing_count` | Contracts with usable reported hours, or without them. |
| `hours_distribution` | Counts grouped by reported hours, keeping daily and weekly hours separate. |
| `snapshot_status`, `privacy_status` | Whether figures are available, unavailable or suppressed. |
| `source_report_date`, `retrieved_at` | When the source report was produced and when the pipeline retrieved it. |

The current duration mapping treats code `001` as permanent and codes `002`–`006`
and `017` as fixed-term. Other codes go into `unknown_term_count`.
`other_term_count` remains zero until an explicit mapping is defined. These are
development rules that must be checked before using live historical data.

Working hours alone do not reliably establish full-time or part-time status.
For now, all active contracts go into `unknown_hours_count`; the other three
working-time counts are zero. Those zeros do not mean nobody works full-time.
The reported hours are still useful: `{"daily:8":20,"weekly:40":5}` means
20 contracts reporting eight hours per day and five reporting 40 hours per week.

Missing or unsupported organisation identifiers produce `NULL` measures with an
explanatory status. Missing information must not be read as zero employees.

### Personal information

Only organisation-level summaries are saved. The current synthetic records use
fictional employee identifiers temporarily to count distinct people. Employee names,
IDs, hashed IDs, salaries and raw employment responses are not saved to the database
or log files.

The module also has an optional suppression setting: if a positive count is smaller
than a chosen threshold, it hides all counts for that organisation and month.
This is a test feature, disabled by default for synthetic data. Rules for handling
real personal information still need to be agreed before live access is enabled.

### Run it separately

Add all missing completed months:

```sh
python3 -m employment_registry --mode synthetic
```

Process a specific completed month, or a range:

```sh
python3 -m employment_registry --mode synthetic --month 2026-09
python3 -m employment_registry --mode synthetic --from-month 2023-01 --through 2023-12
```

Use `--refresh` if you deliberately want to recalculate rows already saved.
Otherwise, rerunning a successful month leaves its figures unchanged.

The future source is RegiX **GetEmploymentContracts**. Live access is not implemented,
and the availability of January 2023 history has not been confirmed. The future
connection must return the employment state at each historical date; today's
contracts cannot stand in for past months. More technical details are in the
[employment module notes](employment_registry/README.md).

## Official NSI district employment benchmark

`territorial_statistics/` imports NSI month-end employee counts under labour
contracts into `district_employment`. It reads all published history, including
revisions, and keeps the official workbook, download timestamp, source URL and
file hash. Months not yet published are not estimated or carried forward.

The inspected series covers January 2019 to June 2026: 2,520 observations across
28 districts. Those dates describe the inspected release; later updates may extend
or revise it. The benchmark does not include all self-employed people and is not
a municipality-level estimate. No `observation_status` column is stored.

`entity_district_codes` supplies an explicit district join key without guessing
from municipality names. Sofia City (`SOF`) and Sofia district (`SFO`) are distinct.
Unknown entity districts retain a NULL key for review.

For Power BI, use a shared Calendar and Districts dimension to filter both series.
The NSI series describes the district-wide population and is not filtered by UMIS
Public/Private status, funding source, project participation, synthetic activity
or firm size. Compare the same districts and available months, remembering that
entity employment is synthetic and the NSI benchmark is real. Differences do not
establish a causal funding effect. See the [district import notes](territorial_statistics/README.md).

## A few details to keep in mind when analysing the data

- Identifiers and postal codes are text, so leading zeros are preserved.
- Amounts are stored as decimal text to retain their exact values. Use Python's
  `Decimal` for exact calculations. For SQLite analysis, use
  `SUM(CAST(total_value AS REAL))` or an analysis view; floating point can round
  amounts. Permanently changing the source column type requires a pipeline schema
  change. A separately edited analysis copy does not change the pipeline database.
- The source can repeat `contract_id`. Each source row is retained under its own
  `record_id`, which is only meaningful within that extract.
- An organisation can be a beneficiary in one project and a partner in another.
  These roles can be found through the project beneficiary and partner fields.
- Joining an employer to several projects or months can repeat its employee count.
  Check the level of your query before adding up figures. Employer headcount is
  not a measure of jobs created by a project.

## English translation

The optional final step replaces Bulgarian text in the existing columns. It does not add
translation tables, extra language columns or a second database.

Translation uses the **Argos Bulgarian-to-English 1.9 model**, running locally
through CTranslate2 and SentencePiece. Database text stays on the computer, and
no translation API key is needed. A glossary fixes common labels and known
geographic names; district fields use canonical district labels to preserve NSI
links. This avoids translating geographic names such as Shumen into ordinary words.
Completed translations are reused when the same text appears again.

IDs, codes, dates, amounts and counts stay unchanged. This means a source contract
identifier can still contain Cyrillic characters. Names and descriptions are
machine-translated and may need review before external use.

Use `--skip-translation` on the main command to leave this step out. The runner
will not load the model or update the translation cache. Previously translated
rows remain translated unless refreshed from source, so the result may contain
both Bulgarian and English text.

To translate only the existing database later:

```sh
python3 -m translation
```

More detail is in the [translation notes](translation/README.md).

## Run a single part

After the first full run, these commands can be used independently. Use the same
Python environment as the main pipeline.

| Command | What it does |
| --- | --- |
| `python3 -m shared_database` | Checks the existing shared file and applies supported schema upgrades. It does not download data. |
| `python3 -m commercial_registry --mode synthetic` | Refreshes company profiles. |
| `python3 -m employment_registry --mode synthetic` | Adds missing completed employment months. |
| `python3 -m territorial_statistics` | Refreshes official NSI district employment and historical revisions. |
| `python3 -m translation` | Translates any remaining Bulgarian text. |

For a specific completed employment month:

```sh
python3 -m employment_registry --mode synthetic --month 2026-09
```

Add `--refresh` only if you want to recalculate existing rows for that month.

The original UMIS module also works on its own. It creates a separate extract,
which must be merged explicitly:

```sh
python3 -m eumis --require-priorities --output data/manual-umis
python3 -m shared_database --umis-db data/manual-umis/regions.sqlite
```

Then refresh the registry tables and run translation if you want the complete
English output. The main command handles all these steps automatically.
Do not point UMIS directly at the shared database: its standalone loader rebuilds
its output and would remove the registry and district tables.

Individual commands save their own changes. They do not provide the whole-run
protection of `run_pipeline.py`.

## Files and logs

| Location | What to use it for |
| --- | --- |
| `data/combined.sqlite` | The database to open for analysis. |
| `data/update.log` | Start here to see which step succeeded or failed. |
| `data/runs/` | Run folders with detailed logs, extraction summaries, source responses, priority mappings and official beneficiary legal-status records. |
| `data/backups/` | Backups created before fresh rebuilds and the programme/population migrations. Normal updates do not automatically create a backup here. |
| `data/translation.log` | Translation progress and errors. |
| `data/translation-cache.json` | Previously translated text, indexed by a hash of the source text. |
| `data/translation-model/` | The downloaded offline translation model. |
| `data/territorial_statistics/runs/` | Raw NSI workbooks, download receipts, summaries and logs for standalone district refreshes. |

Shared-database checks also write `shared_database.log` beside the file being
processed. During a full run, that is inside the run folder.

The Python folders keep each part separate: `eumis/`, `commercial_registry/`,
`employment_registry/`, `territorial_statistics/`, `shared_database/` and `translation/`.
The `schema.sql` files define the tables and their rules; Python reads them when
needed. You do not have to run these files manually. The small `__init__.py` and
`__main__.py` files let each folder run with `python3 -m ...`.

Generated data, logs and the local Python environment are excluded from Git.
Older registry databases, if present under `data/synthetic/`, are imported when
the shared file is first created. They are retained as backups and are no longer
updated by the main workflow.

## If a run fails

Check `data/update.log` first, then the relevant run log. Fix the reported problem
and rerun the same command; completed translations can be reused.

For a missing Python package, install `requirements.txt` using the same Python
that runs the pipeline. For a certificate error on a company network, check the
computer's trusted certificates with IT. The downloader uses the operating
system's certificate store and keeps HTTPS verification enabled.

Temporary website failures are retried within the downloader's limits. A failed
or incomplete response stops the run. The NSI-only exception is a download outage
on a normal update with an existing validated district series: that data is retained
with an explicit warning. Malformed NSI data and failed first loads still stop the run.
If Windows prevents a database file from being replaced, close any viewer that
has it open and try again. The workflow has been exercised on macOS; native
Windows and Linux runs have not yet been verified.

## Development checks and source documentation

Check Python syntax without downloading data or changing the database:

```sh
python3 -m compileall -q eumis shared_database commercial_registry employment_registry territorial_statistics translation run_pipeline.py
```

This checks syntax only, not import completeness, population counts or runtime
behaviour. Run the NACE hierarchy and profile-migration tests with:

```sh
python3 -m unittest discover -s commercial_registry/tests -v
```

These checks cover every class's parent codes, the four hierarchy levels, missing
and invalid codes, stable synthetic assignments and upgrades of existing profiles.
Other former module test directories are not present in this checkout. Successful
pipeline runs also perform source, integrity and foreign-key checks before publication.

Source documentation:

- [UMIS Open Data API](https://2020.eufunds.bg/swagger/index.html#/OpenDataApi/OpenDataApi_GetData)
- [NSI monthly district employment](https://www.nsi.bg/en/statistical-data/180/571)
- [Programme project list and official beneficiary classifications](https://2020.eufunds.bg/en/8010785/0/Project/Search?showRes=True)
- [Programme priority axes](https://2020.eufunds.bg/en/8010785/0/PriorityLines)
- [Commercial Registry — GetActualStateV3](https://info-regix.egov.bg/public/administrations/AV/registries/operations/TechnoLogica.RegiX.AVTRAdapter.APIService.ITRAPI/GetActualStateV3)
- [Employment Registry — GetEmploymentContracts](https://info-regix.egov.bg/public/administrations/NRA/registries/operations/TechnoLogica.RegiX.NRAEmploymentContractsAdapter.APIService.INRAEmploymentContractsAPI/GetEmploymentContracts)

Live RegiX mode is not implemented yet. Before enabling it, the authorised access,
response formats, employment history coverage and privacy rules need to be verified.
Synthetic employment history should remain separate from any future live dataset.
