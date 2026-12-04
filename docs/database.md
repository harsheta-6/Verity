# Phase 1 database setup and verification

Phase 1 uses a real PostgreSQL database with three schemas:

| Schema | Purpose | Owner |
| --- | --- | --- |
| `analytics_synthetic` | Six generated e-commerce tables | `verity_data_owner` (NOLOGIN) |
| `analytics_public` | Full UCI bank marketing import and provenance | `verity_data_owner` (NOLOGIN) |
| `verity` | Private dataset registry and future application state | `verity_owner` |

Runtime state connections use `VERITY_DATABASE_URL` as `verity_owner`. Dataset
queries use `VERITY_ANALYTICS_DATABASE_URL` as `verity_analytics`. Setup alone uses
`VERITY_ADMIN_DATABASE_URL`; agents and the future executor must never receive it.
All three URLs must target the same host, port, and database.

## Local Windows setup

From the repository root, with Python 3.12 or newer:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m bench.local_postgres download
.\.venv\Scripts\python.exe -m bench.local_postgres start
.\.venv\Scripts\python.exe -m bench.public_data
.\.venv\Scripts\python.exe -m bench.database
.\.venv\Scripts\python.exe -m bench.check_phase1
```

The optional portable helper downloads pinned Windows x64 PostgreSQL 19 binaries
from the [embedded-postgres distribution](https://github.com/leinelissen/embedded-postgres),
verifies the npm SHA-512 integrity value, and extracts them under `.local/`.
The distribution's package version is `19.0.0-beta.20`; the server reports
PostgreSQL `19.0`. Package licensing and native notices are retained locally.
It starts a hidden process bound to `127.0.0.1:55432`, with SCRAM authentication,
UTC SQL timezone, and no installed Windows service or system PATH changes.

Random credentials are generated in ignored `.local/credentials.json`. A missing
`.env` is created with the three database URLs. Existing `.env` files are preserved;
when using the helper with an existing file, configure the three URLs from that
local credentials file. Do not print or commit the credentials. Download/start
need network/process permissions when run through a restricted agent environment;
localhost connections also require network permission in that environment.

Status and graceful stop commands:

```powershell
.\.venv\Scripts\python.exe -m bench.local_postgres status
.\.venv\Scripts\python.exe -m bench.local_postgres stop
```

On another OS, use an existing dedicated PostgreSQL database and set the three
URLs in `.env`, with `verity_owner` and `verity_analytics` as the runtime usernames.
The setup credential needs database ownership and role-management privileges.
`bench.database` provisions these roles from the configured runtime passwords.
Use a database dedicated to Verity: setup restricts its PUBLIC schema/database
permissions. It does not drop schemas, tables, or existing datasets.

## Import behavior

`bench.public_data` downloads UCI's archive into ignored `data/raw/`, checks pinned
SHA-256 values, and validates the complete source CSV. `bench.database` imports
both datasets in one transaction. PostgreSQL COPY streams the public records,
preserving raw values and all source positions. Failed imports roll back.

Subsequent setup runs preserve existing datasets and reapply role settings and
permissions. They do not append duplicate source rows. Existing schemas are not
silently replaced; acceptance checks detect wrong contents or provenance.
Seeded generated SQL remains available via `python -m bench.generate` for review
or manual loading into a fresh schema. The loader generates seed 42 directly.

## Analytics role enforcement

`verity_analytics` has LOGIN and CONNECT, USAGE on the two analytics schemas,
and SELECT on their tables. It has no role memberships, superuser, database/role
creation, replication, or row-security bypass privileges. It cannot read `verity`
state, create schemas or temporary tables, or write either dataset.

Default SELECT grants apply to future tables created by `verity_data_owner` in
the two analytics schemas. The role defaults are:

- `default_transaction_read_only = on`
- `statement_timeout = 3s`
- `lock_timeout = 1s`
- `idle_in_transaction_session_timeout = 10s`
- `search_path = pg_catalog`
- Connection limit: 5

Qualify dataset tables with their schema name. PostgreSQL table/schema permissions
enforce write denial even if a user turns off the read-only transaction default.
Timeout/read-only session settings are defaults, rather than immutable caps.
Phase 2's executor must independently enforce allowed SQL and time limits and
prevent setting-changing queries; the role is one layer of that design.

## Acceptance evidence

```powershell
.\.venv\Scripts\python.exe -m bench.check_phase1 --output docs/phase1-validation.json
.\.venv\Scripts\python.exe -m pytest --postgres -q
```

The acceptance command logs in through the analytics credential itself. It checks
every planted truth with plain SQL, confirms the full public import and pinned
provenance, verifies raw-to-clean missing-value mappings, and tests prohibited
operations after disabling the read-only transaction default. Each probe runs
inside a forced-rollback transaction, so unexpected privileges cannot leave a
probe's writes behind. A `pg_sleep(4)` query must be cancelled by the actual
three-second role timeout.

The saved [validation report](phase1-validation.json) contains no credentials.
It records server version, role, results, source hashes, permission-denial SQLSTATE
`42501`, and timeout SQLSTATE `57014`. PostgreSQL exact numeric aggregates appear
as decimal strings in JSON to preserve precision.

The regular `pytest` command keeps database integration tests explicitly skipped.
`--postgres` enables them and fails if the configured database is unavailable;
it also checks repeatable imports, state-writer isolation, and future-table grants.
The SQLite tests remain fast checks of generated data; PostgreSQL integration is
the authority for privileges and timestamp behavior.
