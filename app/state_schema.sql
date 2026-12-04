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
