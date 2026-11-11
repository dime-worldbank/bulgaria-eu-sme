# Employment Registry pipeline

```sh
python3 -m employment_registry --mode mock
```

Output: `data/combined.sqlite`, table `employment_snapshots`.
Create it with the first full run: `python3 run_pipeline.py`.

## Public-entity exclusion

The official `entities.company_legal_status` field is imported from UMIS
beneficiary exports. `Public` entities are excluded from employment processing,
from retained employment history, and from `entity_projects` in every role.
Intermediaries and public suppliers with no recipient link are excluded in the same
way; see "Who is in scope" in the main README.
Their source entities, projects and commercial profiles remain in the database.
`Private` and NULL (unknown) remain eligible; status is not assumed for partners
or suppliers absent from beneficiary classifications. Conflicting Public/Private
records are retained as NULL and flagged in `entities.company_legal_status_review`;
they remain eligible. Counts are recorded in each
employment run receipt. Reclassification to Public removes earlier snapshots on
the next update, in the same transaction; a failed update rolls back the removal.
Power BI entity counts based directly on `entities` also need the non-Public page
filter. Counts based on `entity_projects` already use the filtered population.

## Monthly observation window

Each eligible entity's history starts at the month-end six calendar months before its
earliest in-scope linked `projects.initial_date`. Links include beneficiaries, partners,
contractors and subcontractors. For example, 19 July 2023 starts at 31 January
2023; 13 February 2024 starts at 31 August 2023. January 2023 is the earliest
month available. Several roles or projects do not duplicate an entity's snapshots.

History continues after project end, through the last completed month.
The primary key is `(entity_id, as_of_date)`.
`entity_id` is a foreign key to `entities(entity_id)`; the shared refresh retains
older parent entities so every historical snapshot stays linked. If an entity no
longer has a dated project in the current extract, its saved observation window is
retained and new months are added, unless the entity is confirmed Public. A new
entity without a dated project link has no reliable start date, so it is reported
in the log and gets no invented history.
Current incomplete months are rejected. Successful existing rows are skipped
unless `--refresh` is specified.

A normal later run adds one row per tracked entity for each newly completed month.
It also fills gaps, so missing a scheduled run does not break the mock history.
No scheduler has been installed. Use `--month YYYY-MM` to process a particular
month, or `--from-month YYYY-MM --through YYYY-MM` for a range.

Every run removes all saved Public-entity snapshots as well as rows outside
eligible observation windows. This cleanup covers the whole employment table even when `--month` is used. The log records
how many rows were removed. Valid existing rows keep their values unless
`--refresh` is requested. Cleanup and new rows commit together; a failed run rolls
both back.

## Project links for analysis

The pipeline reads the SQLite view `entity_projects`, keyed by `entity_id`
and `project_id`. The view is defined in `eumis/project_links.py` and created by
`shared_database`; if it's missing, run `python3 -m shared_database`. Each pair appears once, even if the entity has several
contracts or roles in the project. The role columns show how the entity takes
part: `is_beneficiary`, `is_partner`, `is_contractor` and `is_subcontractor` are
1 or 0, and `roles` lists them in that order (for example `Beneficiary, Contractor`).
Roles come from the project beneficiary, the project partner list, the contract
holder and the contract's subcontractor list. Only `recipient` links from
`project_participants` are included: Public entities, intermediaries and public
suppliers are omitted. Private and unknown-status entities remain. The view reads the existing
UMIS tables; it does not add a stored table or duplicate data. It updates automatically when those
tables change.

Use this view in Power BI to select eligible entities linked to a funding source
or priority axis. The current programme extract contains ERDF projects only. The existing beneficiary-only measures must also be changed;
refreshing employment data alone does not change their selection logic. An entity
linked to both funds can appear in both groups, but counts only once in an overall
figure. Entities kept only through saved history have no current project link,
so their funding source cannot be inferred from the view.

For contractors and subcontractors, the linked project's start is a common
reference date, not proof of when their contract or exposure to funding began.
Employment change describes associated organisations; it does not establish a
causal funding effect.

## Measures

- `employee_count`: distinct transient employee identifiers across all pages. NULL
  if any returned record has no usable identifier; zero only for a complete empty
  result. Live identifier type handling must be verified before use.
- `active_contract_count`: number of distinct active relationships supplied by the
  source adapter. Duplicate relationship keys stop the run rather than being guessed
  away. A person can have more than one relationship.
- `permanent_count`: code `001` in the current limited mapping.
- `fixed_term_count`: codes `002` through `006`, and `017`.
- `unknown_term_count`: all codes not explicitly mapped, including amendment codes.
- `other_term_count`: currently zero; no approved “other duration” list is defined.
- `hours_distribution`: aggregate JSON counts such as `{"daily:7":12,"weekly:40":20}`.
  CodeHours `1` means daily and `2` weekly. The two units are not converted or mixed.
- `hours_reported_count` and `hours_missing_count`: valid versus missing/unsupported
  reported hours. Hours must be positive and within the documented daily/weekly bounds.
- `full_time_count`, `part_time_count`, `other_hours_count`: currently zero confirmed
  classifications. `unknown_hours_count` equals the active relationship count because
  the adapter supplies no verified full-time norm. These zeros do not mean nobody
  works full-time or part-time. Seven-hour work is not automatically labelled part-time.

Missing/unsupported organisation identifiers produce a row with NULL measures and
an explicit `snapshot_status`. Each row keeps the reference date, source report
timestamp, retrieval time and privacy status. Generation metadata is not stored
in the table. All employment figures are currently mock.
The fixed mapping is a conservative development rule; code lists for each historical
period must be confirmed before enabling live mode.

## Personal information

Transient mock records have fictional employee tokens. The aggregator uses
those only to count distinct employees and then returns organisation-level summaries.
No employee table, raw payload file, salary, employee name, employee ID or hashed
employee ID is written. Source exceptions are not printed or copied into logs.

This is an application-level no-retention design, not a promise that Python can
securely erase process memory or prevent operating-system swap/crash dumps. Real
processing requires an approved deployment environment and authorised access.

For an optional suppression demonstration on an existing month:

```sh
python3 -m employment_registry --mode mock --month 2026-09 \
  --min-cell-size 5 --refresh
```

If any positive aggregate cell is smaller than the threshold, all counts and the
hours distribution for that entity/month are set to NULL, with `privacy_status` set
to `suppressed`. Zero cells do not trigger suppression. The default is zero (off)
because all figures are fictional. This example threshold is not a legal anonymity
standard and does not resolve disclosure across multiple releases or other datasets.
Live mode stays disabled until those rules and the remaining access issues are settled.

## Future source adapter

The documented operation is
[GetEmploymentContracts](https://info-regix.egov.bg/public/administrations/NRA/registries/operations/TechnoLogica.RegiX.NRAEmploymentContractsAdapter.APIService.INRAEmploymentContractsAPI/GetEmploymentContracts).
`request_payload()` describes its documented `Identity`, `ContractsFilter`, `DateTo`,
`Page` and `Size` fields. `EmploymentSource.fetch_page()` returns our internal
`ContractPage`, including normalised records, stable relationship keys, completion
metadata and a report timestamp. Those extra adapter properties are not claimed to
be fields in the RegiX wire response. The transport must establish them from verified
service semantics, or fail instead of publishing incomplete counts.

The source adapter must supply the effective active state at the reference date,
with amendments resolved. The mock uses inclusive start dates and exclusive end dates;
real service boundaries need verification. `DateTo` in the documentation alone does
not guarantee that January 2023 history is available. Do not substitute today's terms
into historical months.

Syntax check: `python3 -m compileall -q employment_registry`. The current checkout
does not contain the former `employment_registry/tests` directory.
See the [main README](../README.md) for setup and the complete workflow.
