# Phase 2: Analyst, executor, and saved runs

Phase 2 provides a CLI workflow that inspects the selected dataset, requests
structured SQL, executes it through guardrails, requests a structured narrative,
and saves the analysis. Every narrative remains an **unverified draft**.
`completed` means the analysis pipeline finished; claim verification has not run.

```mermaid
flowchart LR
    Q[Question and dataset] --> S[Live column and key metadata]
    S --> P[Structured SQL draft]
    P --> G[SQLGlot policy]
    G --> E[Read-only PostgreSQL executor]
    E --> N[Structured narrative draft]
    P --> L[Private run and query ledger]
    E --> L
    N --> L
```

## Try it locally

Use the existing Phase 1 database and environment. If the server is stopped:

```powershell
.\.venv\Scripts\python.exe -m bench.local_postgres start
```

Inspect the exact metadata available to the analyst:

```powershell
.\.venv\Scripts\python.exe -m app schema --dataset synthetic_ecommerce
```

Run a named fixture without a model key:

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case west_revenue
```

This uses scripted HTTP responses for the SQL and narrative, and real PostgreSQL
for schema inspection, execution, and persistence. Output identifies
`provider_mode="fixture"` and `verification_status="not_run"`. Copy the returned
run UUID to reload it in a separate command:

```powershell
.\.venv\Scripts\python.exe -m app show-run REPLACE_WITH_RUN_UUID
```

State tables are initialized automatically through `verity_owner`. The explicit
initialization command is `python -m app init-state`; no admin credential is used.

## Ten fixture questions

| Fixture ID | Dataset | Question |
| --- | --- | --- |
| `may_revenue` | synthetic | Completed-order revenue in May 2025 |
| `monthly_revenue` | synthetic | Revenue by UTC month |
| `west_revenue` | synthetic | West revenue in May and June |
| `customer_count` | synthetic | Number of customer records |
| `product_count` | synthetic | Distinct catalogue SKUs |
| `pricing_mismatch` | synthetic | Lines with a catalogue-price mismatch |
| `refund_count` | synthetic | Number of partial refund events |
| `completed_count` | synthetic | Completed orders, using a SELECT CTE |
| `public_count` | public | Number of campaign records |
| `subscription_rate` | public | Subscribed campaign rows and percentage |

Run all ten, plus thirteen malicious-SQL scenarios, and save the acceptance record:

```powershell
.\.venv\Scripts\python.exe -m bench.check_phase2 --output docs/phase2-validation.json
```

Each positive fixture must match its expected query results and reload from the
ledger. Each negative fixture must persist a failed run and rejected query with
no executed SQL or narrative. This validates pipeline behavior, not an LLM's
ability to translate arbitrary questions. Live model validation was explicitly
deferred by the user. No API key was used in these checks.

## Live-provider path

After configuring `VERITY_MODEL_API_KEY`, endpoint and model in `.env`, use:

```powershell
.\.venv\Scripts\python.exe -m app analyze --dataset synthetic_ecommerce --question "What was completed-order revenue in May 2025, in cents?"
```

This makes real model requests for both the SQL and narrative. Model reasoning
quality, provider schema support, and live output reliability remain untested.
The same SQL policy, read-only execution, persistence, and unverified status apply.

## Metadata and prompt boundaries

`app/datasets.py` fixes dataset IDs, schema/table boundaries, and business metric
definitions. `SchemaInspector` reads live columns, primary/unique keys and foreign
keys through the analytics login. Composite foreign-key column order is preserved.
The public dataset exposes only `contacts` to model SQL, not provenance tables.

Prompts receive metadata and definitions, without seed targets, reference answers,
source rows, private state, or database/API credentials. Fixture reference answers
live in `bench/phase2_cases.py`; they are used by the explicit test provider rather
than the real analyst prompt. The narrative step receives the executed SQL and a
bounded result preview. Question and result strings are treated as data.

## SQL policy and execution

The policy parses PostgreSQL with SQLGlot and accepts one SELECT from a reviewed
expression allowlist. It supports ordinary aggregates, filters, joins, grouping,
ordering, simple SELECT CTEs/subqueries, casts to reviewed built-in types, and a
small set of string/date/window functions. Unsupported syntax fails closed.

It rejects multiple statements, DML/DDL (including data-modifying CTEs), SELECT
INTO, locking, recursive queries, UNION/set operations, table functions, arbitrary
function calls, schema-qualified function calls, settings changes, filesystem
functions, system catalogs, private state, and other datasets. Quoted identifiers
follow PostgreSQL case rules. String literals and comments are parsed as such.

Physical tables are qualified to the selected schema. The executor runs the
validated AST serialization, with comments removed, inside an outer row limit;
the original draft SQL is retained separately. This is syntax/access enforcement,
not a proof of the query's business logic. Verification is later work.

The executor uses only the analytics connection, checks its role identity, and
sets read-only transactions, `search_path=pg_catalog`, UTC, and a timeout of at
most three seconds for each statement. It never falls back to admin/state
credentials. Row limits range from one to 1,000. One extra row detects truncation:
`row_count` is observed rows, a lower bound when truncated, not a hidden full count.

Results normalize exact numerics to decimal strings and dates/times to ISO text.
JSON values become serialized JSON strings in cells. Non-finite/unsupported values
are rejected. Additional post-fetch bounds are 100 columns, 64 KiB per string
cell, and 1 MiB of serialized stored rows. These are result payload limits, not
an operating-system memory sandbox. SQL input is capped at 20,000 characters and
2,000 expression nodes.

Narratives receive at most 50 stored rows and 200 KB of context, with explicit
preview/truncation flags. The full capped query result remains in the ledger.
No numeric claim matching, judge, retry feedback loop, action gate or report UI
is implemented in this phase.

## Persistence and failure behavior

`verity.runs` stores the question, dataset, status, timestamp, provider mode,
structured narrative/error, and `verification_status="not_run"`.
`verity.query_records` stores the proposed SQL, exact bounded `executed_sql`,
columns, rows, observed count, runtime, role, error and truncation state.
The analytics login cannot access either table.

The ledger permits `pending -> running -> completed/failed`, prevents queries
from attaching to non-running parents, validates records before storage, and uses
bound parameters. A rejected SQL draft is saved without executing it. Query errors
skip narration; narrative-provider failures retain already-saved query evidence.
Database errors contain SQLSTATE summaries, not driver messages or credentials.
Cancelled analyses retain any in-flight bounded query attempt before finalizing
their failed status; cancellation then propagates. A terminal status already
committed is not overwritten by a late cancellation.

Run IDs flow through async tasks and thread-based database work. Logs omit SQL,
questions, result cells and generated prose; those belong in private state.
SQLGlot warnings that could echo submitted SQL are suppressed at CLI entry points.

## Validation

```powershell
.\.venv\Scripts\python.exe -m pytest --postgres -q
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
```

The PostgreSQL tests cover the ten-question path, malicious SQL persistence,
metadata keys, caps, real query timeout, empty/error results, precision, large
cells, wrong-role refusal, private-table isolation, ledger transitions, and CLI
reload. Unit tests cover SQL policy and provider/schema/cancellation failures.
See [phase2-validation.json](phase2-validation.json) for saved fixture run IDs.

Technical references: [SQLGlot](https://sqlglot.com/sqlglot.html) and
[Psycopg cursor behavior](https://www.psycopg.org/psycopg3/docs/advanced/cursors.html).
