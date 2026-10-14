PRAGMA foreign_keys = ON;
PRAGMA user_version = 1;

CREATE TABLE entities (
    entity_id TEXT PRIMARY KEY NOT NULL,
    entity_uin TEXT,
    entity_name TEXT,
    entity_address TEXT,
    entity_zip_code TEXT,
    entity_city TEXT,
    entity_municipality TEXT,
    entity_district TEXT,
    company_legal_status TEXT,
    company_legal_status_review TEXT
) STRICT;

CREATE TABLE projects (
    project_id TEXT PRIMARY KEY NOT NULL,
    source_of_funding TEXT,
    initial_date TEXT,
    end_date TEXT,
    date_of_decision_for_funding TEXT,
    beneficiary_entity_id TEXT REFERENCES entities(entity_id),
    name TEXT,
    total_value TEXT,
    beneficiary_funding TEXT,
    actually_paid_amounts TEXT CHECK (actually_paid_amounts IS NULL OR json_valid(actually_paid_amounts)),
    duration_in_months INTEGER,
    description TEXT,
    status TEXT,
    partners TEXT CHECK (partners IS NULL OR json_valid(partners)),
    place_of_execution TEXT CHECK (place_of_execution IS NULL OR json_valid(place_of_execution)),
    priority_axes TEXT CHECK (priority_axes IS NULL OR json_valid(priority_axes))
) STRICT;

-- The source's contractId is not unique, even within one programme.
CREATE TABLE contract_records (
    record_id INTEGER PRIMARY KEY,
    contract_id TEXT NOT NULL,
    project_id TEXT REFERENCES projects(project_id),
    entity_type TEXT,
    entity_id TEXT REFERENCES entities(entity_id),
    signature_date TEXT,
    initial_date TEXT,
    end_date TEXT,
    description TEXT,
    amount TEXT,
    subcontract_entities TEXT CHECK (subcontract_entities IS NULL OR json_valid(subcontract_entities))
) STRICT;

CREATE INDEX projects_beneficiary ON projects(beneficiary_entity_id);
CREATE INDEX contracts_project ON contract_records(project_id);
CREATE INDEX contracts_entity ON contract_records(entity_id);
CREATE INDEX contracts_source_id ON contract_records(contract_id);
CREATE INDEX entities_uin ON entities(entity_uin);
