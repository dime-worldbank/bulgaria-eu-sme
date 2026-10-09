CREATE TABLE IF NOT EXISTS district_employment (
    district_code TEXT NOT NULL,
    district_name TEXT NOT NULL,
    as_of_date TEXT NOT NULL CHECK (
        length(as_of_date) = 10 AND
        date(as_of_date, 'start of month', '+1 month', '-1 day') IS NOT NULL AND
        as_of_date = date(as_of_date, 'start of month', '+1 month', '-1 day')
    ),
    employee_count INTEGER CHECK (employee_count IS NULL OR employee_count >= 0),
    retrieved_at TEXT NOT NULL,
    source_url TEXT NOT NULL,
    source_hash TEXT NOT NULL CHECK (length(source_hash) = 64),
    PRIMARY KEY (district_code, as_of_date)
) STRICT;
CREATE INDEX IF NOT EXISTS district_employment_date ON district_employment(as_of_date);
