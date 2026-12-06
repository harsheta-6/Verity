-- Run as verity_owner. Analytics receives no access to these state tables.
CREATE TABLE IF NOT EXISTS verity.runs (
    id UUID PRIMARY KEY,
    question TEXT NOT NULL,
    dataset TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    created_at TIMESTAMPTZ NOT NULL,
    provider_mode TEXT NOT NULL CHECK (provider_mode IN ('live', 'fixture')),
    narrative JSONB,
    error TEXT,
    verification_status TEXT NOT NULL DEFAULT 'not_run',
    CHECK (status <> 'completed' OR (narrative IS NOT NULL AND error IS NULL))
);

CREATE TABLE IF NOT EXISTS verity.query_records (
    id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES verity.runs(id),
    role TEXT NOT NULL CHECK (role IN ('primary', 'rederived')),
    sql TEXT NOT NULL,
    executed_sql TEXT,
    result_columns JSONB NOT NULL,
    result_rows JSONB NOT NULL,
    row_count BIGINT NOT NULL CHECK (row_count >= 0),
    runtime_ms DOUBLE PRECISION NOT NULL CHECK (runtime_ms >= 0),
    error TEXT,
    truncated BOOLEAN NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK (jsonb_array_length(result_rows) <= 1000)
);

CREATE INDEX IF NOT EXISTS query_records_run_idx ON verity.query_records(run_id, recorded_at);
CREATE INDEX IF NOT EXISTS runs_created_idx ON verity.runs(created_at);

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conrelid='verity.query_records'::regclass
        AND conname='query_records_role_check'
        AND pg_get_constraintdef(oid) LIKE '%statistical%'
    ) THEN
        ALTER TABLE verity.query_records DROP CONSTRAINT IF EXISTS query_records_role_check;
        ALTER TABLE verity.query_records ADD CONSTRAINT query_records_role_check
            CHECK (role IN ('primary', 'rederived', 'statistical'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS verity.claim_reviews (
    run_id UUID PRIMARY KEY REFERENCES verity.runs(id),
    primary_query_id UUID NOT NULL REFERENCES verity.query_records(id),
    narrative_sha256 TEXT NOT NULL,
    extraction_mode TEXT NOT NULL CHECK (extraction_mode IN ('fixture', 'live')),
    status TEXT NOT NULL CHECK (status IN ('complete', 'failed')),
    assessment JSONB,
    error TEXT
);

CREATE TABLE IF NOT EXISTS verity.claims (
    id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES verity.runs(id),
    query_id UUID NOT NULL REFERENCES verity.query_records(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    record JSONB NOT NULL,
    UNIQUE (id, run_id),
    UNIQUE (run_id, position)
);

ALTER TABLE verity.claim_reviews ADD COLUMN IF NOT EXISTS routing JSONB NOT NULL DEFAULT '[]';

CREATE TABLE IF NOT EXISTS verity.verdicts (
    claim_id UUID PRIMARY KEY,
    run_id UUID NOT NULL,
    record JSONB NOT NULL,
    FOREIGN KEY (claim_id, run_id) REFERENCES verity.claims(id, run_id)
);

CREATE TABLE IF NOT EXISTS verity.retry_sessions (
    id UUID PRIMARY KEY,
    question TEXT NOT NULL,
    dataset TEXT NOT NULL,
    provider_mode TEXT NOT NULL CHECK (provider_mode IN ('fixture', 'live')),
    max_retries INTEGER NOT NULL CHECK (max_retries BETWEEN 0 AND 2),
    status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'exhausted', 'failed', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL,
    final_run_id UUID REFERENCES verity.runs(id),
    error TEXT
);

CREATE TABLE IF NOT EXISTS verity.retry_attempts (
    session_id UUID NOT NULL REFERENCES verity.retry_sessions(id),
    attempt_index INTEGER NOT NULL CHECK (attempt_index BETWEEN 0 AND 2),
    run_id UUID NOT NULL UNIQUE REFERENCES verity.runs(id),
    input_feedback JSONB,
    PRIMARY KEY (session_id, attempt_index)
);

CREATE TABLE IF NOT EXISTS verity.actions (
    id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES verity.runs(id),
    proposal_key TEXT NOT NULL UNIQUE,
    request JSONB NOT NULL,
    record JSONB NOT NULL,
    draft_attempt JSONB NOT NULL,
    adversarial JSONB,
    evidence_sha256 TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    provider_mode TEXT NOT NULL CHECK (provider_mode IN ('fixture','live')),
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS verity.outbox (
    action_id UUID PRIMARY KEY REFERENCES verity.actions(id),
    state TEXT NOT NULL CHECK (state IN ('blocked','awaiting_approval','ready','simulated','rejected')),
    version INTEGER NOT NULL CHECK (version >= 0),
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS verity.action_events (
    action_id UUID NOT NULL REFERENCES verity.actions(id),
    event_index INTEGER NOT NULL CHECK (event_index >= 0),
    record JSONB NOT NULL,
    PRIMARY KEY (action_id, event_index)
);

CREATE TABLE IF NOT EXISTS verity.reports (
    id UUID PRIMARY KEY,
    run_id UUID NOT NULL UNIQUE REFERENCES verity.runs(id),
    record JSONB NOT NULL,
    record_sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verity.api_jobs (
    id UUID PRIMARY KEY,
    record JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS verity.api_events (
    job_id UUID NOT NULL REFERENCES verity.api_jobs(id),
    sequence INTEGER NOT NULL CHECK (sequence > 0),
    record JSONB NOT NULL,
    PRIMARY KEY (job_id, sequence)
);

CREATE TABLE IF NOT EXISTS verity.demo_seeds (
    version INTEGER PRIMARY KEY CHECK (version > 0),
    job_id UUID NOT NULL UNIQUE REFERENCES verity.api_jobs(id)
);
