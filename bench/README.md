# Synthetic e-commerce generator

The benchmark defines six synthetic tables, a reproducible generator, a full public
dataset import, and restricted PostgreSQL access. The schema is in `schema.sql`;
generation and export are in `generate.py`. See the
[data dictionary and ground-truth key](../docs/data-dictionary.md) and
[database setup guide](../docs/database.md).

```mermaid
flowchart LR
    regions -->|one to many| customers
    regions -->|one to many| orders
    customers -->|one to many| orders
    orders -->|one to many| order_items
    products -->|one to many| order_items
    orders -->|one to many| refunds
    order_items -->|one to many| refunds
```

Orders store their region at purchase time. Item prices are snapshots of the
price charged, allowing comparisons against catalogue prices. A composite foreign
key ensures each refund references an item on that refund's order. Some items
have multiple partial refunds, giving the verifier a second fan-out opportunity.

All monetary amounts are integer USD cents. Generated timestamps carry UTC
offsets. Completed-order revenue means the sum of completed order totals after
line discounts and before refunds. Pending/cancelled orders are excluded. Refunds
are separate events and may occur in the next month. Monthly windows are full
calendar months in UTC; local-time interpretation is a separate analysis choice.

## Generate a PostgreSQL seed

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m bench.generate
```

The default seed is `42`. Output is `data/generated/synthetic.sql`, which is
ignored by Git. The command opens no database connection. The script includes a
transaction, a new `analytics_synthetic` schema, the table/index definitions, and
all inserts. The database setup guide loads both datasets directly; this export
is also available for manual loading into a fresh schema.
Loading requires a fresh schema; the script contains no deletion or replacement
of existing data. Existing output files are also preserved.

To generate another artifact, choose a new path:

```powershell
.\.venv\Scripts\python.exe -m bench.generate --seed 7 --output data/generated/seed7.sql
```

The same seed, generator version, and Python runtime produce the same bytes.
Changing the seed changes customer details, baskets, timestamps, and refunds
while preserving the planted revenue/drop/pricing/cohort signals.

## Local SQL validation

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_synthetic_data.py -q
```

The tests load the shared DDL and generated inserts into in-memory SQLite with
foreign keys enabled. Independent SQL checks verify exact revenue, the regional
drop, catalogue price mismatches, and cohort inactivity, along with line/order
reconciliation, refund limits, constraints, nulls, and month-boundary cases.
Both the default seed and an alternate seed must retain the planted truths.

For a standalone SQLite-compatible SQL export, use a different output path:

```powershell
.\.venv\Scripts\python.exe -m bench.generate --dialect sqlite --output data/generated/local.sql
```

This mode omits PostgreSQL schema setup and enables SQLite foreign keys. It is a
local generator check. Full acceptance uses the real PostgreSQL connection:

```powershell
.\.venv\Scripts\python.exe -m bench.check_database
.\.venv\Scripts\python.exe -m pytest --postgres -q
```

`public_data.py` fetches the pinned UCI archive and parses its complete CSV.
`database.py` loads both datasets and provisions the state/data/reader roles.
`ground_truth.py` contains plain PostgreSQL queries for each planted truth.
`check_database.py` checks the truths, public import provenance, write denial,
role isolation, and timeout. The command writes actual PostgreSQL results under `.local/validation/database.json`.

## Tier 1 mutation benchmark

`python -m bench.run` executes the 32 questions in `references.py`, checks their
independent ground truth, and runs AST mutations from `mutations.py`. It reports
real static catch/false-positive measurements separately from comparison against
prewritten clean re-derivation fixtures. See [the Tier 1 guide](../docs/tier1.md).
No live model call is used. The benchmark preserves all unchanged-result
mutations and lists their alerts instead of counting them as caught faulty answers.
