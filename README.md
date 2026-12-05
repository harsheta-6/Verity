# Verity

A data-analysis agent that verifies claims before presenting them as facts or
allowing an action. The planned system combines safe SQL execution, a claim
ledger, independent verification, evidence-linked reports, and gated actions.

## Current status

Phase 0 foundations are implemented: configuration, shared
[data contracts](docs/data-contracts.md), the async model-provider interface,
validated structured output, bounded retries, and JSON logging with run IDs.
Phase 1 is implemented and verified on PostgreSQL: seeded e-commerce data,
a complete 45,211-row public dataset, the ground-truth dictionary, and a restricted
analytics login with a statement timeout. Phase 2 adds schema introspection,
guarded SELECT execution, an analyst workflow, and persistent runs/queries.
Its ten-question acceptance uses scripted model fixtures and real PostgreSQL;
live model validation is deferred. All narratives remain unverified drafts.
Phase 3 adds Tier 1 query checks and a 32-question mutation benchmark. Model-free
checks catch 54/68 answer-changing faults (79.41%) on this corpus. They raise
three alerts on 45 correct-outcome controls (6.67%); clean references alone have
zero alerts in 32 cases. Clean-query fixtures bring catch rate to 100%, which
does not measure live LLM reasoning. Phase 4 adds structured claim extraction,
numeric evidence checks, and atomic claim/verdict storage. Its 20-paragraph
acceptance uses scripted model responses; live extraction accuracy remains deferred.
Phase 5 adds statistical checks, a separate-model semantic judge, conditional
tier routing, saved traces, and a per-tier benchmark. Acceptance uses scripted
model responses and real PostgreSQL; live judge quality remains unmeasured.
Phase 6 adds bounded verified retries with separate runs and saved feedback for
every attempt. Phase 7 adds action drafting, enforced risk gates, adversarial
checks, an approval state machine and a simulated outbox. Phase 8 adds ledger
reports with stable paths, claim evidence pages and a local read-only viewer.
The broader API and application UI are pending.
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
| `VERITY_ADMIN_DATABASE_URL` | Setup/import credential; kept away from agents | Unconfigured |
| `VERITY_MODEL_API_KEY` | Credential for the model provider | Unconfigured |
| `VERITY_MODEL_BASE_URL` | OpenAI-compatible API base URL | `https://api.openai.com/v1` |
| `VERITY_MODEL_NAME` | Model used by the configured provider | `gpt-4.1-mini` |
| `VERITY_JUDGE_MODEL_NAME` | Different judge model for live `--verify` | Unconfigured |
| `VERITY_ACTION_ADVERSARY_MODEL_NAME` | Adversarial model for high-risk live action proposals | Unconfigured |
| `VERITY_MODEL_TIMEOUT_SECONDS` | Timeout per attempt, greater than 0 and at most 300 | `30` |
| `VERITY_MODEL_MAX_ATTEMPTS` | Total attempts per call, from 1 to 5 | `3` |

Database URLs must include a database name, for example
`postgresql://USER:PASSWORD@localhost:5432/verity`. Both URLs and the API key are
masked in settings representations. `.env` and local environments are ignored by
Git. Phase 1 provisions the read-only role; Phase 2 will add executor SQL
restrictions. Configuration alone does not enforce query safety.

Configuration uses [Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/).

## Generate synthetic data

```powershell
.\.venv\Scripts\python.exe -m bench.generate
```

This exports a PostgreSQL seed to `data/generated/synthetic.sql` with six related
tables, exact monthly revenue, a regional drop, a pricing error, and abnormal
cohort inactivity. Existing files are preserved. The default seed is `42`.
See [the generator guide](bench/README.md) for the schema diagram, alternate
seeds, and local SQL validation.

## PostgreSQL and the public dataset

Follow [the database setup guide](docs/database.md) for the portable Windows
runtime or an existing dedicated PostgreSQL database. It loads both datasets,
creates separate state/data ownership, and grants the analytics role SELECT only.
The public import is the complete UCI Bank Marketing `bank-full.csv`, with source
attribution, pinned checksums, raw fields, and explicit missing-value handling.

Review [the data dictionary](docs/data-dictionary.md) for every field and planted
truth. Re-run the full acceptance and integration checks after setup:

```powershell
.\.venv\Scripts\python.exe -m bench.check_phase1
.\.venv\Scripts\python.exe -m pytest --postgres -q
```

The [saved acceptance report](docs/phase1-validation.json) records actual
PostgreSQL results and permission/timeout SQLSTATEs, without credentials.

## Analyze and reload a run

With the Phase 1 database running:

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case west_revenue
.\.venv\Scripts\python.exe -m bench.check_phase2 --output docs/phase2-validation.json
```

The first command saves SQL, actual results, and an unverified narrative. Use
`python -m app show-run REPLACE_WITH_RUN_UUID` to load it again. The second runs
all ten fixture questions and thirteen unsafe SQL scenarios. See
[the analyst/executor guide](docs/analysis.md) for all CLI commands, the live-model
path, supported SQL, result limits, and persistence behavior.

## Tier 1 benchmark

```powershell
.\.venv\Scripts\python.exe -m bench.run
```

This runs 32 clean references and 81 SQL mutations against real PostgreSQL,
separating answer-changing faults from unchanged-result controls. Review
[the Tier 1 guide](docs/tier1.md) and [full benchmark evidence](docs/tier1-benchmark.json)
for component/per-mutation metrics, known misses, and the fixture-only re-derivation
scope. The Phase 2 analyst still returns unverified drafts.

## Claim ledger review

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case claim_ledger_demo --claims
.\.venv\Scripts\python.exe -m bench.check_phase4 --output docs/phase4-validation.json
```

The demo executes real PostgreSQL queries and saves a supported numeric claim,
a deliberately contradicted amount, and an unverifiable causal statement. Use
`show-run` with its run UUID to reload the claims and evidence. Mechanical numeric
support does not establish full sentence semantics. See [the claim guide](docs/claims.md)
and [Phase 4 acceptance evidence](docs/phase4-validation.json) for scope and failure behavior.

## Statistical checks

Statistical checks use explicit count, observation, and period contracts and
return risk assessments. The router runs configured checks when needed. See
[the statistical-check guide](docs/statistical.md) for usage, thresholds, evidence
requirements, and the PostgreSQL validation commands.

## Tiered verification

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case tiered_ledger_demo --verify
.\.venv\Scripts\python.exe -m app show-review REPLACE_WITH_RUN_UUID
.\.venv\Scripts\python.exe -m bench.check_phase5
```

The [verification guide](docs/verification.md) covers isolation, routing, trusted
statistical plans, abstention, and persistence. The [Phase 5 report](docs/phase5-benchmark.json)
separates SQL faults, statistical risks, and scripted semantic contracts, with
each tier's added value and control alerts. Live-model accuracy remains deferred.

## Verified retries

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case retry_west_demo --retry
.\.venv\Scripts\python.exe -m app show-session REPLACE_WITH_SESSION_UUID
.\.venv\Scripts\python.exe -m bench.check_phase6
```

The seeded missing-filter case is caught and corrected while both attempts remain
in the ledger. The loop allows at most two retries and never turns exhaustion into
support. See [the retry guide](docs/retries.md) and [acceptance evidence](docs/phase6-validation.json)
for stop conditions, feedback isolation, interruption behavior, and fixture limits.

## Action gate and outbox

```powershell
.\.venv\Scripts\python.exe -m bench.check_phase7
.\.venv\Scripts\python.exe -m app show-action REPLACE_WITH_ACTION_UUID
```

Actions remain local simulations. Contradicted or unverifiable evidence blocks
release; high-risk drafts require adversarial clearance and explicit approval.
See [the action guide](docs/actions.md) and [acceptance evidence](docs/phase7-validation.json)
for drafting, risk rules, versioned decisions and outbox inspection.

## Evidence-linked reports

```powershell
.\.venv\Scripts\python.exe -m bench.check_phase8
.\.venv\Scripts\python.exe -m app serve-reports --port 8000
```

Open the acceptance report's `path` from [phase8-validation.json](docs/phase8-validation.json)
under `http://127.0.0.1:8000`. Reports show supported, contradicted and unverifiable
claims, with links to SQL, saved rows and verifier notes. Use `create-report RUN_UUID`
for any reviewed run. See [the report guide](docs/reports.md) for stable URLs,
snapshot behavior and local viewer commands.

## Checks

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
```
