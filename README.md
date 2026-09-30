# bulgaria-eu-sme
Repository for the Bulgaria data case study of the DG REGIO partnership

The `eumis` pipeline extracts **Development of Regions Programme 2021–2027**
(programme `8010862`) and builds a SQLite snapshot with three tables.
It uses Python's standard library plus `truststore` for the computer's trusted
HTTPS certificates. No database server is needed.

## Run

Use Python 3.11 or newer, with SQLite 3.37 or newer. From the repository folder,
create a local Python environment and install the pinned dependency once.

macOS or Linux:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m eumis --require-priorities
```

Windows (PowerShell; no activation or execution-policy change needed):

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m eumis --require-priorities
```

For later runs on macOS or Linux, use the project's Python directly:

```sh
.venv/bin/python -m eumis --require-priorities
```

Use the Windows run command above on Windows. Each computer uses its own
trusted certificates; no certificate file from the author's computer is needed.
Share the source files and `requirements.txt`, not the `.venv` folder.

The database is saved to `data/regions.sqlite`. Each run also produces
`data/runs/<run-id>/pipeline.log`, `manifest.json`, `priority-map.json`, and
compressed original responses in `raw/`. Generated data is excluded from Git.
Use `--output /path/to/folder` to choose another destination.

The pipeline builds and checks a separate database before replacing the current
one. A failed download, incomplete response, broken reference, or failed check
leaves the previous database available. Repeated runs replace the snapshot;
they do not append duplicate rows. A file lock prevents concurrent writers.

## What is stored

| Table | One row represents | Main relationships |
| --- | --- | --- |
| `projects` | A project in the programme | `beneficiary_entity_id` points to `entities` |
| `entities` | An organisation identified by the API's `entityId` | Referenced by projects and contract records |
| `contract_records` | A record in the API's contracts array | `project_id` and `entity_id` point to the other tables |

```mermaid
erDiagram
    entities ||--o{ projects : beneficiary
    projects ||--o{ contract_records : contains
    entities o|--o{ contract_records : participant
```

Partners, locations, payments and subcontractors remain JSON arrays in their
own columns. This keeps the database at three tables without discarding repeated
values. Relationships inside these arrays are checked during loading, although
SQLite cannot enforce them as ordinary foreign keys. Unexpected source fields
remain in the archived raw responses rather than additional database columns.
The original response preserves the exact source, including field omission and
formatting. Response-level metadata goes in the manifest.

Identifiers and postal codes are text, preserving leading zeros. Dates retain
their source ISO format and time zones. Money is stored as decimal text to avoid
binary floating-point rounding. Use Python `Decimal` for exact calculations;
SQLite `SUM()` or `CAST(... AS REAL)` does not provide exact decimal arithmetic.
Amounts are retained in the source units without currency conversion.

`contract_id` is deliberately not unique. The API contains repeated identifiers,
so `record_id` identifies each source row within a snapshot. It is not a stable
identifier across refreshes. The project link is taken from the part of the
contract ID before its first opening parenthesis and checked against the project
table. A changed identifier format stops the run instead of inventing a link.
Do not assume repeated contract records represent separate expenditure when
calculating financial totals.

Entity roles can be derived from project beneficiaries and the partners arrays.
An entity can appear in both roles; no role flags are stored in `entities`.

## Priority axes

The API does not supply a priority-axis field. The pipeline reads the official
[priority page](https://2020.eufunds.bg/en/8010862/0/PriorityLines), downloads each
axis's complete project export, and matches its project IDs to the API response.
It validates the programme, axis label, and exported count against the search
page. It does not infer the axis from a digit in the project ID.

`projects.priority_axes` is the single enrichment column. It contains a JSON
array of official names because some projects appear under more than one axis.
The saved mapping records the source URLs and counts. Without
`--require-priorities`, unmatched projects receive SQL `NULL` and their IDs are
logged. With that flag, any unmatched project stops publication.

The API and portal exports are separate requests, not a single transactional
snapshot. Their retrieval times are recorded; differences may need review if
the portal changes during a run. Membership in two axes does not give an
allocation percentage: summing the project's full value under both would
double-count it.

## Saved downloads and access problems

During development on 30 September 2026, some direct requests returned gateway
rejections marked HTTP 200. A later complete live run succeeded, downloading
the API response and all five axis exports in about 30 seconds. This environment
initially needed a manually exported CA bundle. Version 0.2.0 uses the computer's
certificate store through [truststore](https://truststore.readthedocs.io/).
The pipeline detects HTML error pages, archives them and fails; it never treats
them as a successful extraction.

An earlier verified snapshot was built from the browser's full API download
and five official axis exports. Those fallback inputs and their checksums are
in `data/browser-input/`. The delivered database is from the later automatic
run, whose original responses are under `data/runs/`. To rebuild the browser
snapshot without network access:

```sh
python3 -m eumis \
  --input data/browser-input/opendata.json.gz \
  --source-url 'https://2020.eufunds.bg/api/v1.0/opendata?ProgrammeId=8010862' \
  --priority-map data/browser-input/priority-map.json \
  --require-priorities
```

For a new manual download, open the official
[API documentation](https://2020.eufunds.bg/swagger/index.html#/OpenDataApi/OpenDataApi_GetData),
choose **Try it out**, enter `8010862` as `ProgrammeId`, execute, then use the
response body's **Download** button. Pass the saved JSON or XML to `--input`
and record its origin with `--source-url`. Compressed `.gz` inputs also work.
Omit `--priority-map` to retrieve a fresh mapping online. A supplied mapping is
a snapshot: do not assume it covers projects added since it was created.

Certificate verification stays enabled. If a certificate error remains on a
company network, ask IT to check the machine's trusted certificates and VPN or
proxy configuration. An IT-provided CA bundle can be selected explicitly with
`--ca-file /path/to/trusted-ca.pem`. The log and manifest record whether the run
used the system store or a custom bundle. Fully offline replay needs neither.

`--timeout` and `--attempts` control bounded retries for temporary network or
server failures. Certificate errors stop immediately with guidance; repeating
the request cannot fix trust settings. Website outages, access restrictions and
source-data changes can still prevent a live extraction. Such failures do not
silently fall back to old data and do not replace the previous database.

The complete live flow is verified on macOS. The Windows lock path is covered
by simulated tests; a native Windows or Linux live run has not been verified.
On Windows, close database viewers if they prevent replacement of the file.

## Queries

Projects with their beneficiary and axes:

```sql
SELECT p.project_id, p.name, e.entity_name, p.priority_axes
FROM projects AS p
JOIN entities AS e ON e.entity_id = p.beneficiary_entity_id;
```

Entities that appear as both beneficiary and partner:

```sql
SELECT e.entity_id, e.entity_name
FROM entities AS e
WHERE EXISTS (
    SELECT 1 FROM projects AS p
    WHERE p.beneficiary_entity_id = e.entity_id
)
AND EXISTS (
    SELECT 1 FROM projects AS p, json_each(p.partners) AS partner
    WHERE json_extract(partner.value, '$.entityId') = e.entity_id
);
```

Projects under one axis (each project returned once):

```sql
SELECT p.project_id, p.name
FROM projects AS p
WHERE EXISTS (
    SELECT 1 FROM json_each(p.priority_axes)
    WHERE value = 'Just transition'
);
```

Partners of each project:

```sql
SELECT p.project_id, e.entity_name
FROM projects AS p, json_each(p.partners) AS partner
JOIN entities AS e ON e.entity_id = json_extract(partner.value, '$.entityId');
```

## Checks and logs

```sh
python -m unittest discover -s tests -v
```

The connection tests cover trusted certificates, explicit CA bundles, setup
errors, retries, failed-run preservation and exclusive output locks, including
the simulated Windows lock path. Each real run checks source counts, unique project/entity IDs,
all entity references, project links, and SQLite integrity and foreign keys.

The UTF-8 log includes source URLs, timings, retries, failures, source metadata,
null counts, duplicate contract counts, overlapping entity roles, axis coverage
and a database checksum. The manifest contains the same extraction context in
machine-readable form. Raw downloads support inspection and replay without
requiring an `extractions` table.

The first verified snapshot contains **728 projects, 1,554 entities and 2,225
contract records**. All projects have a verified axis; 148 appear in two axes,
13 entities are both beneficiary and partner, and 102 additional contract rows
share identifiers with earlier rows. All were retained.
