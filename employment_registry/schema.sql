CREATE TABLE IF NOT EXISTS employment_snapshots (
    entity_id TEXT NOT NULL REFERENCES entities(entity_id) ON UPDATE CASCADE ON DELETE RESTRICT,
    as_of_date TEXT NOT NULL,
    registry_identifier TEXT,
    employee_count INTEGER CHECK (employee_count >= 0),
    active_contract_count INTEGER CHECK (active_contract_count >= 0),
    permanent_count INTEGER CHECK (permanent_count >= 0),
    fixed_term_count INTEGER CHECK (fixed_term_count >= 0),
    other_term_count INTEGER CHECK (other_term_count >= 0),
    unknown_term_count INTEGER CHECK (unknown_term_count >= 0),
    full_time_count INTEGER CHECK (full_time_count >= 0),
    part_time_count INTEGER CHECK (part_time_count >= 0),
    other_hours_count INTEGER CHECK (other_hours_count >= 0),
    unknown_hours_count INTEGER CHECK (unknown_hours_count >= 0),
    hours_reported_count INTEGER CHECK (hours_reported_count >= 0),
    hours_missing_count INTEGER CHECK (hours_missing_count >= 0),
    hours_distribution TEXT CHECK (hours_distribution IS NULL OR json_valid(hours_distribution)),
    snapshot_status TEXT NOT NULL CHECK (snapshot_status IN ('ok','missing_identifier','unsupported_identifier')),
    privacy_status TEXT NOT NULL CHECK (privacy_status IN ('available','suppressed','not_available')),
    source_report_date TEXT,
    retrieved_at TEXT NOT NULL,
    PRIMARY KEY (entity_id, as_of_date),
    CHECK (employee_count IS NULL OR employee_count <= active_contract_count),
    CHECK (active_contract_count IS NULL OR permanent_count + fixed_term_count + other_term_count + unknown_term_count = active_contract_count),
    CHECK (active_contract_count IS NULL OR full_time_count + part_time_count + other_hours_count + unknown_hours_count = active_contract_count),
    CHECK (active_contract_count IS NULL OR hours_reported_count + hours_missing_count = active_contract_count)
) STRICT;
CREATE INDEX IF NOT EXISTS employment_month ON employment_snapshots(as_of_date);
CREATE INDEX IF NOT EXISTS employment_identifier ON employment_snapshots(registry_identifier);
