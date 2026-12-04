CREATE TABLE contacts (
    source_row BIGINT PRIMARY KEY,
    age INTEGER NOT NULL CHECK (age >= 0),
    job TEXT,
    marital TEXT,
    education TEXT,
    credit_default BOOLEAN,
    balance_eur BIGINT NOT NULL,
    housing_loan BOOLEAN,
    personal_loan BOOLEAN,
    contact_method TEXT,
    contact_day INTEGER NOT NULL CHECK (contact_day BETWEEN 1 AND 31),
    contact_month TEXT NOT NULL CHECK (contact_month IN
        ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')),
    duration_seconds INTEGER NOT NULL CHECK (duration_seconds >= 0),
    campaign_contacts INTEGER NOT NULL CHECK (campaign_contacts > 0),
    days_since_previous_contact INTEGER CHECK (days_since_previous_contact >= 0),
    previous_contacts INTEGER NOT NULL CHECK (previous_contacts >= 0),
    previous_outcome TEXT,
    subscribed BOOLEAN NOT NULL,
    raw JSONB NOT NULL
);

CREATE INDEX contacts_month_idx ON contacts(contact_month);
CREATE INDEX contacts_outcome_idx ON contacts(subscribed);

CREATE TABLE source_metadata (
    dataset_id TEXT PRIMARY KEY,
    source_url TEXT NOT NULL,
    citation TEXT NOT NULL,
    license TEXT NOT NULL,
    archive_sha256 TEXT NOT NULL,
    csv_sha256 TEXT NOT NULL,
    row_count BIGINT NOT NULL
);
