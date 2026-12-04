# Verity

A data-analysis agent that verifies claims before presenting them as facts or
allowing an action. The planned system combines safe SQL execution, a claim
ledger, independent verification, evidence-linked reports, and gated actions.

## Current status

Phase 0 foundations are implemented: configuration, shared
[data contracts](docs/data-contracts.md), the async model-provider interface,
validated structured output, bounded retries, and JSON logging with run IDs.
The analysis agent, database, verification pipeline, and UI are not built yet.
See [the progress checklist](docs/progress.md) for the review checkpoints.

## Local setup (PowerShell)

Use Python 3.12 or newer. Run these commands from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m app
```

Copy the example only when creating your local `.env`; preserve an existing one.
No API key or running database is needed for this step. The command prints the
environment and whether credentials are configured. It validates configuration
syntax without making network connections or displaying credential values.

## Phase 0 acceptance check

```powershell
.\.venv\Scripts\python.exe -m app --provider-demo
```

This calls both provider methods through offline HTTP fixtures and returns a
Pydantic-validated object with `ready: true`. The result is explicitly labeled
`offline-fixture`; no real model or network is involved. JSON logs go to stderr
with the same run ID as the result on stdout.

For a live smoke check, put your provider key in `.env` as `VERITY_MODEL_API_KEY`,
set the endpoint/model if needed, then run:

```powershell
.\.venv\Scripts\python.exe -m app --provider-live
```

Live mode makes two real model requests and requires API access. The Phase 0
checks were validated offline; live authentication and model availability have
not been tested. See [the provider and logging guide](docs/providers.md) for the
interface, retry rules, errors, and logging behavior.

## Configuration

Settings load from `.env` in the current working directory, with environment
variables taking precedence. Start commands from the repository root. Settings
are cached for the process lifetime; restart after changing configuration.

| Variable | Purpose | Default |
| --- | --- | --- |
| `VERITY_ENVIRONMENT` | `development`, `test`, or `production` | `development` |
| `VERITY_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL` | `INFO` |
| `VERITY_DATABASE_URL` | PostgreSQL connection for Verity's state | Unconfigured |
| `VERITY_ANALYTICS_DATABASE_URL` | PostgreSQL connection for the analyzed data | Unconfigured |
| `VERITY_MODEL_API_KEY` | Credential for the model provider | Unconfigured |
| `VERITY_MODEL_BASE_URL` | OpenAI-compatible API base URL | `https://api.openai.com/v1` |
| `VERITY_MODEL_NAME` | Model used by the configured provider | `gpt-4.1-mini` |
| `VERITY_MODEL_TIMEOUT_SECONDS` | Timeout per attempt, greater than 0 and at most 300 | `30` |
| `VERITY_MODEL_MAX_ATTEMPTS` | Total attempts per call, from 1 to 5 | `3` |

Database URLs must include a database name, for example
`postgresql://USER:PASSWORD@localhost:5432/verity`. Both URLs and the API key are
masked in settings representations. `.env` and local environments are ignored by
Git. The separate read-only analytics role will be provisioned and enforced in
the database and executor phases; configuration alone does not enforce it.

Configuration uses [Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/).

## Checks

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
```
