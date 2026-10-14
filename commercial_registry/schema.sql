CREATE TABLE IF NOT EXISTS commercial_profiles (
    entity_id TEXT PRIMARY KEY NOT NULL REFERENCES entities(entity_id) ON UPDATE CASCADE ON DELETE RESTRICT,
    registry_identifier TEXT,
    registered_name TEXT,
    legal_form TEXT,
    economic_activity_code TEXT,
    subject_of_activity TEXT,
    nace_section_code TEXT,
    nace_section TEXT,
    nace_division_code TEXT,
    nace_division TEXT,
    nace_group_code TEXT,
    nace_group TEXT,
    nace_class TEXT,

    registered_municipality TEXT,
    registered_address TEXT,
    capital_amount TEXT,
    capital_currency TEXT CHECK (capital_currency IS NULL OR capital_currency GLOB '[A-Z][A-Z][A-Z]'),
    lookup_status TEXT NOT NULL CHECK (lookup_status IN ('ok','missing_identifier','unsupported_identifier')),
    retrieved_at TEXT NOT NULL,
    CHECK (lookup_status != 'ok' OR registry_identifier IS NOT NULL)
) STRICT;
CREATE INDEX IF NOT EXISTS commercial_identifier ON commercial_profiles(registry_identifier);
