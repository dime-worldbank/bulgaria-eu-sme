# Employment Registry pipeline

```sh
python3 -m employment_registry --mode synthetic
```

Output: `data/combined.sqlite`, table `employment_snapshots`.
Create it with the first full run: `python3 run_pipeline.py`.
The default adds missing month-end rows from January 2023 through the last completed
month. The primary key is `(entity_id, as_of_date)`.
`entity_id` is a foreign key to `entities(entity_id)`; the shared refresh retains
older parent entities so every historical snapshot stays linked. Current incomplete months are
rejected. Successful existing rows are skipped unless `--refresh` is specified.

A normal later run adds one row per entity for each newly completed month. It also
fills gaps, so missing a scheduled run does not break the synthetic history. No
scheduler has been installed. Use `--month YYYY-MM` to process a particular month,
or `--from-month YYYY-MM --through YYYY-MM` for a range.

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
in the table. All employment figures are currently synthetic.
The fixed mapping is a conservative development rule; code lists for each historical
period must be confirmed before enabling live mode.

## Personal information

Transient synthetic records have fictional employee tokens. The aggregator uses
those only to count distinct employees and then returns organisation-level summaries.
No employee table, raw payload file, salary, employee name, employee ID or hashed
employee ID is written. Source exceptions are not printed or copied into logs.

This is an application-level no-retention design, not a promise that Python can
securely erase process memory or prevent operating-system swap/crash dumps. Real
processing requires an approved deployment environment and authorised access.

For an optional suppression demonstration on an existing month:

```sh
python3 -m employment_registry --mode synthetic --month 2026-09 \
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

Tests: `python3 -m unittest discover -s employment_registry/tests -v`.
See the [main README](../README.md) for setup and the complete workflow.
