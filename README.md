# Bulgaria EU funds database

Data pipeline for the Bulgaria case study in the DG REGIO partnership. It builds a
single SQLite database, `data/combined.sqlite`, covering the organisations funded
under the **Programme "Competitiveness and Innovation in Enterprises" 2021–2027**
(UMIS programme `8010785`, project IDs starting with `BG16RFPR001`).

The whole programme is imported, technical assistance and financial instruments
included, so this is not an SME-only extract. All projects in the current extract
are ERDF-funded; there are no JTF projects.

> **What is real and what isn't.** Projects, organisations, contracts, priority
> axes and legal status come from the live UMIS portal. District employment comes
> from the national statistics office (NSI). Company profiles and entity-level
> employment are **mock placeholders** until RegiX access is set up: profiles
> reuse UMIS names and addresses and fill the remaining fields with generated
> values, and employment figures are generated in full.

## Contents

The repository has four pipelines, all writing to the same database:

| Folder | Adds | Source |
| --- | --- | --- |
| `eumis/` | Projects, organisations, contracts, priority axes, beneficiary legal status | UMIS open data (live) |
| `commercial_registry/` | One company profile per organisation | UMIS details + mock fields |
| `employment_registry/` | Monthly headcount and contract counts per organisation | Mock |
| `territorial_statistics/` | Month-end employment for Bulgaria's 28 districts | NSI time-series workbook (live) |

`shared_database/` merges them and `translation/` translates the Bulgarian text into
English. `run_pipeline.py` runs everything in order.

## Setup

You need Python 3.11+ and SQLite 3.37+.

macOS / Linux:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Windows (PowerShell, no need to change the execution policy):

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Set up a separate environment on each computer rather than copying `.venv`. The
first translation run downloads a ~73 MB language model, which is then reused.

## Running it

```sh
python3 run_pipeline.py
```

This downloads the latest UMIS data, refreshes the company profiles and employment
history, imports the NSI district series and translates the text. Without
activating the environment, use `.venv/bin/python run_pipeline.py` (or
`.\.venv\Scripts\python.exe run_pipeline.py` on Windows).

Options:

| Flag | Effect |
| --- | --- |
| `--skip-translation` | Leave newly downloaded text in Bulgarian. Text already translated stays translated, so the result may be mixed. |
| `--skip-umis` | Reuse the UMIS data already in the database and update everything else. Needs a database from an earlier full run; it does not fetch new legal statuses. |
| `--fresh` | Rebuild from scratch, regenerating all mock history. The existing database is backed up to `data/backups/` first. Can't be combined with `--skip-umis`. |

`--skip-umis` and `--skip-translation` can be used together. A normal update refuses
a database built for a different programme; use `--fresh` to switch.

### What a run does

1. Downloads the UMIS programme data, matches projects to priority axes and imports
   beneficiary legal status.
2. Merges it into the shared database.
3. Refreshes company profiles.
4. Applies the employment rules (below) and adds any missing months.
5. Imports the NSI district series, including revisions to past months.
6. Translates text into English, unless skipped.

All steps run on a temporary copy. `combined.sqlite` is only replaced once every
step has succeeded and the result has passed its integrity checks, so a failed
run leaves the previous database untouched. There is no need to delete `data/`
before rerunning. Run one update at a time; if something else modifies the
database mid-run, the runner stops instead of overwriting it.

### About the UMIS download

The portal sits behind a firewall that sometimes answers with a "Request Rejected"
HTML page (with HTTP status 200) instead of data. To keep this from happening, the
downloader opens the public Open Data page first, reuses that session for the API
and export requests, and sends the referring page with priority searches. If a
rejection still comes back, it is retried like a network error (three attempts).
Every attempt is archived. If all attempts are rejected, the run stops and the
error includes the portal's support ID. HTML is never accepted as data.

HTTPS verification uses the operating system's certificate store and stays on.
Session cookies are not logged.

## Database tables

| Table | Contents |
| --- | --- |
| `entities` | Every organisation in UMIS, with `company_legal_status` and `company_legal_status_review`. Public entities are kept here. |
| `projects` | Projects, their beneficiary, funding and priority axes. |
| `contract_records` | Contracts as reported by UMIS. |
| `commercial_profiles` | One current profile per organisation (mock apart from UMIS name and address). |
| `employment_snapshots` | Monthly employment per eligible organisation (mock). |
| `district_employment` | NSI employment per district and month (official). |

There are also three views: `project_participants` (every organisation–project
link, with its role and scope), `entity_projects` (only the in-scope links; see
[Who is in scope](#who-is-in-scope)) and `entity_district_codes` (district join key
for each entity).

```mermaid
erDiagram
    entities o|--o{ projects : beneficiary
    projects o|--o{ contract_records : project
    entities o|--o{ contract_records : participant
    entities ||--o| commercial_profiles : profile
    entities ||--o{ employment_snapshots : monthly_history
```

Each refresh replaces projects and contracts. Entities are updated or added but
never deleted, so older history stays linked; an entity being in the table doesn't
mean it is in a current project. Partners, payments and project locations are
stored as JSON lists inside their columns. Example queries are in
[registry_queries.sql](registry_queries.sql).

### Priority axes

The UMIS API doesn't include the priority axis. The pipeline downloads the
official project list for each axis from the portal and matches it by project ID
into `projects.priority_axes`. That column is a list because a project can belong
to more than one axis. The run fails if any project is left without an axis, or if
the export count doesn't match the portal's search count. An axis with no projects
is accepted only when the portal explicitly says it has no procedures.

### Legal status and who counts for employment

The UMIS project XML exports classify each beneficiary as Public or Private. The
importer checks the project ID and the beneficiary's UIC/EIK against the API before
storing the status on `entities`. It never guesses a status from a name or legal form.

| UMIS classification | `company_legal_status` | Employment tracking |
| --- | --- | --- |
| Public | `Public` | Excluded, in every role |
| Private | `Private` | Included |
| Missing | `NULL` | Included as unknown |
| Public and Private records for the same entity | `NULL`, flagged in `company_legal_status_review` | Included as unknown |

Only beneficiaries are classified. A partner or contractor gets a status only if
it also appears as a classified beneficiary somewhere; otherwise it stays unknown.
If an identifier doesn't match, the import stops rather than risk attaching a
status to the wrong entity.

On each run, any existing employment rows for Public entities are deleted, and
the `entity_projects` view leaves them out. They remain in `entities`, `projects`,
`contract_records` and `commercial_profiles`. NSI district figures are unaffected.

### Who is in scope

UMIS lists four kinds of participant: the project beneficiary, partners,
contractors and subcontractors. It doesn't say whether a contractor receives
support or only sells a service, so `project_participants` gives each
organisation–project link a `link_type` based on whose project it is:

| `link_type` | Who | In scope |
| --- | --- | --- |
| `recipient` | Beneficiaries and partners, and the contractors and subcontractors of private beneficiaries (they are paid from the grant) | Yes |
| `public_entity` | Organisations classified Public in UMIS, in any role | No |
| `intermediary` | Contractors of the financial-instrument project (fund managers and banks selected by FMFIB). Their final recipients aren't published in UMIS. | No |
| `public_supplier` | Contractors of any other project with a Public beneficiary, e.g. IT, cleaning, telecoms, cars or event services bought by an agency or the managing authority | No |

`entity_projects` keeps only `recipient` links. An organisation that is out of
scope in one project but a recipient in another stays in scope through the other
project. Organisations with no recipient link are left out of employment tracking
and their saved employment rows are deleted, the same as Public entities.

The financial-instrument projects are listed in `FINANCIAL_INSTRUMENT_PROJECTS` in
[eumis/project_links.py](eumis/project_links.py) (currently
`BG16RFPR001-1.005-0001`). Check that list when new financial-instrument projects
appear. In the October 2026 data, 6 intermediaries and 125 public suppliers were
out of scope; 11 other suppliers stayed in scope through a recipient link.

For reference, the 14 October 2026 update had 6 Public, 5,691 Private and 2,233
unknown-status entities, one of them flagged as a conflict. These counts will
change with the data; the pipeline doesn't depend on them.

## Commercial Registry

`commercial_registry/` writes one row per organisation to `commercial_profiles`,
linked to `entities` by `entity_id`. `registry_identifier` is the ID to be used for
the RegiX lookup once it exists. Legal status isn't stored here: it comes from
UMIS and lives on `entities` (see above). The mock `legal_form` column is a
separate, generated value.

| Columns | Notes |
| --- | --- |
| `entity_id`, `registry_identifier` | Link to `entities` and the organisation's identifier |
| `registered_name` | From UMIS; mock if missing |
| `registered_municipality`, `registered_address` | From UMIS; mock if missing |
| `legal_form` | Mock |
| `economic_activity_code` | NACE Rev. 2 class code (e.g. `25.11`), as text; mock assignment |
| `subject_of_activity` | Official English label of the NACE section; the default dashboard grouping |
| `nace_section_code`, `nace_section` | e.g. `C` / Manufacturing |
| `nace_division_code`, `nace_division` | Two-digit division |
| `nace_group_code`, `nace_group` | Three-digit group, e.g. `25.1` |
| `nace_class` | Official description of `economic_activity_code` |
| `capital_amount`, `capital_currency` | Registered capital; mock |
| `lookup_status` | Whether the test source accepts the identifier (`ok` doesn't mean a real registry match) |
| `retrieved_at` | Last refresh time |

Activity codes are drawn from the 615 classes in the
[Eurostat NACE Rev. 2 list](https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/codelist/ESTAT/nace_r2?format=TSV),
using `commercial_registry/nace_rev2_hierarchy.csv` (source and checksum in
`nace_rev2_hierarchy_source.json`). The labels are official, but each
organisation's code is assigned at random. It stays the same across reruns, and
it says nothing about what the organisation really does. Codes are stored as text
so leading zeros are kept.

There is one profile per entity, updated in place, with no history kept.
Registered capital will come from RegiX field `00310` (paid-in capital, `00320`,
is not used). Amounts are decimal text and unknown capital is `NULL`, not zero.
The live currency still needs checking.

**Power BI:** after refreshing, visuals using `subject_of_activity` show the 21
sections. For drill-down, create a hierarchy on `commercial_profiles`:
`nace_section` → `nace_division` → `nace_group` → `nace_class`. You may need to
load the new columns in Power Query first. The pipeline doesn't change the report
itself.

To refresh just the profiles:

```sh
python3 -m commercial_registry --mode mock
```

The live source will be RegiX **GetActualStateV3**, which isn't implemented yet.
See [commercial_registry/README.md](commercial_registry/README.md) for the planned
fields.

## Employment Registry

`employment_registry/` writes mock monthly figures to `employment_snapshots`
for every organisation in `entity_projects`: in-scope beneficiaries, partners,
contractors and subcontractors (see [Who is in scope](#who-is-in-scope)).

### Monthly history

There is one row per organisation per completed month (`entity_id`, `as_of_date`),
dated at month end. An organisation's history starts six months before its
earliest in-scope project, whatever its role, and no earlier than January 2023. For
example, a project starting on 19 July 2023 gives history from 31 January 2023.
History continues after the project ends. An organisation in several projects is
still counted once.

Each run adds newly completed months (a run in October 2026 adds September) and
fills gaps, leaving existing rows alone. Rows before an organisation's window are
removed. If a later extract no longer lists an organisation's projects, its
history is kept, unless the organisation is now Public. New entities without a
dated project are logged and skipped; no start date is invented for them. Nothing
is scheduled, so run the pipeline monthly to extend the series.

### Columns

| Columns | Meaning |
| --- | --- |
| `entity_id`, `registry_identifier` | The organisation |
| `as_of_date` | Month end |
| `employee_count` | Distinct people |
| `active_contract_count` | Active employment contracts (one person can have several) |
| `permanent_count`, `fixed_term_count`, `other_term_count`, `unknown_term_count` | Contracts by duration |
| `full_time_count`, `part_time_count`, `other_hours_count`, `unknown_hours_count` | Contracts by working time |
| `hours_reported_count`, `hours_missing_count` | Contracts with and without usable hours |
| `hours_distribution` | Counts by reported hours, e.g. `{"daily:8":20,"weekly:40":5}` |
| `snapshot_status`, `privacy_status` | Available, unavailable or suppressed |
| `source_report_date`, `retrieved_at` | Source report date and retrieval time |

These mappings are provisional and must be checked before live data is used:

- Duration code `001` is permanent; `002`–`006` and `017` are fixed-term; anything
  else is unknown. `other_term_count` is always zero for now.
- Working hours alone don't establish full- or part-time status, so every contract
  currently goes into `unknown_hours_count`. The zeros in the other three columns
  don't mean nobody works full-time.

A missing or unsupported identifier gives `NULL` counts with a status explaining
why. Treat these rows as missing data, not as zero employees.

### Privacy

Only organisation-level totals are stored. The mock generator uses fictional
employee IDs to count distinct people, but no names, IDs, hashes, salaries or raw
responses reach the database or the logs. There is an optional small-count
suppression threshold (off by default). Rules for real personal data still need
to be agreed before live access is enabled.

### Power BI

`entity_projects` gives one row per in-scope organisation–project pair across all
roles, excluding Public entities, intermediaries and public suppliers. Each row says which roles the organisation has in that
project: `is_beneficiary`, `is_partner`, `is_contractor` and `is_subcontractor`
(1 or 0), and a `roles` label such as `Beneficiary, Contractor`. An organisation
with two roles in one project still has one row, so the flags can be used as
slicers without double counting. Import it as a bridge table:

- `projects[project_id]` → `entity_projects[project_id]`: one-to-many, single
  direction.
- `entities` → `entity_projects`: one-to-many, inactive if the direct
  entities–projects beneficiary relationship is active.
- In employment measures, turn on the bridge with `USERELATIONSHIP` and turn off
  the beneficiary path with `CROSSFILTER(..., NONE)`. Measures that still filter
  on `beneficiary_entity_id` only see beneficiaries and must be updated by hand.

An organisation in several funding groups appears in each group but is counted
once in the total. Don't add a project's value once per participant. Project value
per additional employee is an association, not a cost per job created.

For employment pages that count `entities` directly, filter on
`company_legal_status` with **Private** and **(Blank)** selected and **Public**
cleared. Blank holds the unknown and conflicting entities, so selecting only
Private would drop them. Keep programme-wide counts unfiltered.

For contractors, the project start date is the reference point even if their
contract started later. Former participants kept only through saved history have
no current project, so they have no funding source.

### Running it on its own

```sh
python3 -m employment_registry --mode mock                                     # all missing months
python3 -m employment_registry --mode mock --month 2026-09                     # one month
python3 -m employment_registry --mode mock --from-month 2023-01 --through 2023-12
```

Add `--refresh` to recalculate months that already exist. The live source will be
RegiX **GetEmploymentContracts**. It must return the state at each past date, and
it isn't yet confirmed that history back to January 2023 is available. More in
[employment_registry/README.md](employment_registry/README.md).

## NSI district employment

`territorial_statistics/` loads NSI month-end counts of employees under labour
contracts into `district_employment`. It imports the full published history,
revisions included, and archives the workbook with its URL, timestamp and hash.
Unpublished months are left out, not estimated. The release checked in October
2026 covered January 2019 to June 2026 (2,520 rows across 28 districts). The series
doesn't include all self-employed people and isn't available by municipality.

Join entities to districts through `entity_district_codes`, not municipality
names. Sofia City (`SOF`) and Sofia district (`SFO`) are separate. Unknown
districts are `NULL`.

In Power BI, filter both series through shared Calendar and Districts tables. The
NSI figures cover each whole district and ignore legal status, funding or sector.
Entity employment is mock, so comparisons between the two say nothing about
the effect of funding.

If the NSI site is down during a normal update, the last validated series is kept
and a warning is logged. Bad data, a missing cache or a `--fresh` rebuild stops the
run. Details in [territorial_statistics/README.md](territorial_statistics/README.md).

## Translation

The last step translates Bulgarian text in place. It adds no extra tables, columns
or databases. It runs the Argos Bulgarian→English 1.9 model locally (CTranslate2 +
SentencePiece), so no data leaves the machine and no API key is needed. A glossary
fixes common labels and place names (so that Shumen stays Shumen), district fields
use canonical names that match NSI, and translations are cached for reuse.

IDs, codes, dates and amounts are left as they are, so some contract IDs still
contain Cyrillic. The translations are machine output and should be reviewed
before anything is published. To translate an existing database:

```sh
python3 -m translation
```

See [translation/README.md](translation/README.md).

## Running modules separately

| Command | Does |
| --- | --- |
| `python3 -m shared_database` | Checks the shared file and applies schema upgrades (no downloads) |
| `python3 -m commercial_registry --mode mock` | Refreshes company profiles |
| `python3 -m employment_registry --mode mock` | Adds missing employment months |
| `python3 -m territorial_statistics` | Refreshes NSI district employment |
| `python3 -m translation` | Translates remaining Bulgarian text |

These save their changes directly, without the protection of the temporary copy.
UMIS can also run on its own, but it writes a separate extract that you then merge:

```sh
python3 -m eumis --require-priorities --output data/manual-umis
python3 -m shared_database --umis-db data/manual-umis/regions.sqlite
```

Then refresh the other modules and translation. Don't point `eumis` at
`combined.sqlite`: it rebuilds its output and would wipe the other tables.

## Working with the data

- Identifiers and postal codes are text, so leading zeros are kept.
- Amounts are decimal text. Use `Decimal` in Python for exact sums, or
  `SUM(CAST(total_value AS REAL))` in SQLite if rounding is acceptable.
- `contract_id` can repeat. Each source row has its own `record_id`, which is only
  stable within one extract.
- An organisation can be a beneficiary in one project and a partner in another.
- Joining employers to several projects or months repeats their headcount, so check
  the grain of a query before summing. Headcount is not the same as jobs created.

## Files and logs

| Path | Use |
| --- | --- |
| `data/combined.sqlite` | The database |
| `data/update.log` | First place to look after a run |
| `data/runs/` | Per-run logs, summaries, archived source responses, priority mappings and legal-status records |
| `data/backups/` | Backups taken before `--fresh` rebuilds and migrations (not normal updates) |
| `data/translation.log`, `data/translation-cache.json`, `data/translation-model/` | Translation log, cache and model |
| `data/territorial_statistics/runs/` | Output of standalone NSI refreshes |

`shared_database.log` is written next to the database being checked (inside the
run folder during a full run). Each module's tables are defined in its `schema.sql`,
which the code reads automatically. Older databases under `data/synthetic/`, if
present, are imported once when the shared file is created and not touched again.
Everything under `data/` is git-ignored.

## Troubleshooting

Start with `data/update.log`, then the run's own log. Fix the problem and rerun
the same command; cached translations are reused.

- **Missing package:** install `requirements.txt` with the same Python that runs
  the pipeline.
- **Certificate error on a corporate network:** ask IT to check the machine's
  trusted certificates. The standalone `eumis` and `territorial_statistics`
  commands also accept a CA bundle with `--ca-file`.
- **"Request Rejected" from UMIS:** see [About the UMIS download](#about-the-umis-download).
  The error includes a support ID for the portal administrators.
- **Windows can't replace the database:** close anything that has it open.

The pipeline has only been run on macOS so far; Windows and Linux are untested.

## Checks and sources

There's no test suite in the repository at the moment. To check syntax without
touching any data:

```sh
python3 -m compileall -q eumis shared_database commercial_registry employment_registry territorial_statistics translation run_pipeline.py
```

Full runs check the sources, integrity and foreign keys before publishing.

- [UMIS Open Data API](https://2020.eufunds.bg/swagger/index.html#/OpenDataApi/OpenDataApi_GetData)
- [Programme project list and beneficiary classifications](https://2020.eufunds.bg/en/8010785/0/Project/Search?showRes=True)
- [Programme priority axes](https://2020.eufunds.bg/en/8010785/0/PriorityLines)
- [NSI monthly district employment](https://www.nsi.bg/en/statistical-data/180/571)
- [RegiX Commercial Registry: GetActualStateV3](https://info-regix.egov.bg/public/administrations/AV/registries/operations/TechnoLogica.RegiX.AVTRAdapter.APIService.ITRAPI/GetActualStateV3)
- [RegiX Employment Registry: GetEmploymentContracts](https://info-regix.egov.bg/public/administrations/NRA/registries/operations/TechnoLogica.RegiX.NRAEmploymentContractsAdapter.APIService.INRAEmploymentContractsAPI/GetEmploymentContracts)

Before RegiX is switched on, the access arrangements, response formats, history
coverage and privacy rules all need to be confirmed. Mock history should be
kept apart from any live data.
