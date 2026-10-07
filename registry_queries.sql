-- Open data/combined.sqlite. All five tables are in this one file.
SELECT e.entity_id,
       e.entity_name AS umis_name,
       c.registered_name,
       c.registered_address,
       c.registered_municipality,
       c.legal_form,
       c.economic_activity_code,
       c.subject_of_activity,
       c.capital_amount,
       c.capital_currency,
       s.as_of_date,
       s.employee_count,
       s.active_contract_count,
       s.permanent_count,
       s.fixed_term_count,
       s.hours_distribution,
       s.snapshot_status
FROM entities AS e
LEFT JOIN commercial_profiles AS c ON c.entity_id = e.entity_id
LEFT JOIN employment_snapshots AS s
       ON s.entity_id = e.entity_id
      AND s.as_of_date = (SELECT max(as_of_date) FROM employment_snapshots);

-- Check monthly coverage, including unavailable employer summaries.
SELECT as_of_date,
       count(*) AS entities,
       sum(snapshot_status = 'ok') AS available,
       sum(snapshot_status != 'ok') AS unavailable
FROM employment_snapshots
GROUP BY as_of_date
ORDER BY as_of_date;
