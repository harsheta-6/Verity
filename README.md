# Verity

Verity is a local data-analysis application that turns questions into SQL-backed findings, checks claims against evidence, and gates proposed actions. It includes a FastAPI service, a browser workspace, and a command-line interface. The application is built with Python 3.12+, PostgreSQL, and plain HTML, CSS, and JavaScript.

## How it works

```mermaid
flowchart LR
    U[Browser or CLI] --> W[Analysis workflow]
    W --> A[Analyst]
    A --> G[SQL guard]
    G -->|Read only, bounded queries| D[(Analytics schemas)]
    W --> C[Claim extraction]
    C --> V[Verification]
    V --> L[(Claim ledger in private state schema)]
    V -->|Bounded feedback, up to two retries| A
    L --> R[Evidence linked report]
    L --> X[Action risk gate]
    X -->|High risk requires operator approval| O[Operator]
    X --> M[Simulated outbox]
    O --> M
```

The analytics connection uses a read-only PostgreSQL role. The sandbox accepts SELECT queries and applies a three-second timeout, a 1,000-row cap, and a 1 MiB result limit. Claims are recorded as **supported**, **contradicted**, or **unverifiable**. Verification combines SQL and result checks, independent SQL re-derivation, numeric matching, statistical checks, and a separate model judge where needed. Causal claims are always marked unverifiable.

Retries create separate attempts and are limited to two. Reports link claims to saved queries, result rows, and verifier notes. Action gates use evidence and risk rules; high-risk actions require adversarial clearance and operator approval. Actions remain in a simulated outbox and are not dispatched externally.

## Quick start

Use Python 3.12 or newer and PowerShell from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Verity requires a provisioned PostgreSQL database with separate private state and analytics schemas and runtime roles. The admin credential is for setup only; agents and the analytics executor use separate runtime credentials. Follow the [database setup guide](docs/database.md) for the portable Windows PostgreSQL helper or an existing database, its exact setup commands, and required configuration. Preserve any existing `.env`; never commit credentials.

After configuring the database URLs in `.env`, initialize the saved demo while the API is stopped, then start the app:

```powershell
.\.venv\Scripts\python.exe -m bench.seed_demo
.\.venv\Scripts\python.exe -m app.runtime
```

Open [http://127.0.0.1:8001](http://127.0.0.1:8001) and choose **Open saved demo**. The demo is available without a live model provider. Verified live workflows require provider credentials and a judge model distinct from the analyst.

## Configuration

Settings come from `.env`; environment variables override it. Restart the process after changes. The most used settings are:

| Variable | Purpose |
| --- | --- |
| `VERITY_DATABASE_URL` | Private state database connection |
| `VERITY_ANALYTICS_DATABASE_URL` | Read-only analytics connection |
| `VERITY_ADMIN_DATABASE_URL` | Setup/import credential only |
| `VERITY_MODEL_API_KEY` | Optional live model credential |
| `VERITY_MODEL_NAME` | Analyst model (default `gpt-4.1-mini`) |
| `VERITY_JUDGE_MODEL_NAME` | Optional separate verification model |
| `VERITY_WORKFLOW_TIMEOUT_SECONDS` | Workflow deadline (default 120 seconds) |
| `VERITY_ACCESS_MODE` | `local` by default; `password` enables operator password access |
| `VERITY_OPERATOR_PASSWORD` | Required for password access; use a strong secret |

The default bind is `127.0.0.1:8001`. Non-loopback binding requires password mode and a public origin. Password mode provides a single trusted operator account, not multi-user access control. Keep secrets out of source control and logs.

## Validation

Install the optional browser automation dependency only when needed:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,ui]"
```

Run the standard checks, then the PostgreSQL integration checks with a provisioned database:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest --postgres -q
```

Additional workspace and runtime acceptance checks are available as `python -m bench.check_workspace` and `python -m bench.check_runtime`. The saved measurements in [the verification benchmark](docs/verification-benchmark.json) and [the bundled benchmark summary](bench/benchmark-summary.json) describe fixture and database checks; they do not establish live model quality.

## Guides

- [Analysis and SQL execution](docs/analysis.md)
- [Claim verification](docs/verification.md)
- [Action gates](docs/actions.md)
- [Evidence-linked reports](docs/reports.md)
- [Browser workspace and API](docs/api-ui.md)
- [Runtime configuration](docs/runtime.md)
- [Database setup and permissions](docs/database.md)
- [Data dictionary](docs/data-dictionary.md)
- [Native hosting notes](docs/native-hosting.md)

## Limits

Verity does not dispatch external actions. Operator approval applies to high-risk actions, and no claim should be treated as approved solely because it appears in a report. Live model and judge quality has not been established by fixture benchmarks. The password mode is intended for a trusted operator and does not provide multi-user identity or permissions. Native hosting instructions are guidance; a hosted deployment has not been validated.
