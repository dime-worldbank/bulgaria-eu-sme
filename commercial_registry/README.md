# Commercial profiles

After the first full run (`python3 run_pipeline.py`), refresh profiles independently:

```sh
python3 -m commercial_registry --mode synthetic
```

Output: `commercial_profiles` in `data/combined.sqlite`.

The pipeline first copies UMIS `entity_name`, `entity_municipality` and
`entity_address` into `registered_name`, `registered_municipality` and
`registered_address`. Only missing or blank values use synthetic fallbacks.
Legal form and economic activity are synthetic because UMIS does not supply
those structured fields. An entity without a usable registry identifier still
keeps its known UMIS details.

Each row has its `entity_id`, registry identifier, business fields including `capital_amount` and `capital_currency`,
`lookup_status` and `retrieved_at`. There are no generation metadata columns.
`ok` describes a usable mock identifier, not a confirmed Commercial Registry match.
Names and addresses taken from UMIS have not been verified against that registry.

Reruns update existing profiles without duplicates. Profiles absent from the latest
UMIS input are retained; `retrieved_at` shows when they were last refreshed.
The full batch commits together, or rolls back if any response is invalid.

The future source is
[GetActualStateV3](https://info-regix.egov.bg/public/administrations/AV/registries/operations/TechnoLogica.RegiX.AVTRAdapter.APIService.ITRAPI/GetActualStateV3).
`request_payload()` selects fields `00010`, `00020`, `00030`, `00050`, `00061` and `00310`.
`ProfileSource.fetch()` is our internal normalised dictionary, not a verified XML
response format. Live mode remains disabled until the authorised transport and
field decoding are implemented. Owner names and other unselected response fields
are not saved.

The folder is independent of `eumis/` and `employment_registry/`.
See the [main README](../README.md) for setup and the complete workflow.

Capital uses field `00310` (Размер), rather than the separate paid-in capital field
`00320` (Внесен капитал). Amounts are exact decimal text; currency is a three-letter
code or NULL when unknown. The current EUR amounts are synthetic. `RecordData` is
`xs:anyType` in the public common XSD, so live value/currency decoding still needs
verification. Unknown capital is NULL, not zero.

`entity_id` is both the primary key and a foreign key to `entities(entity_id)`.
Pipeline writes enable foreign-key enforcement. Run `python3 -m shared_database`
to upgrade a database created before these relationships and capital columns existed.
