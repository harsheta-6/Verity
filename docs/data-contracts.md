# Data contracts

`app/models.py` defines the shared Pydantic contracts. Use
`model_validate()` or `model_validate_json()` at incoming boundaries and
`model_dump_json()` for JSON storage or transport. Unknown fields, invalid enum
values, blank text, and non-finite numeric result values are rejected. JSON
schemas are available through `model_json_schema()` for structured output.

These are record validation rules. Referenced records are resolved by the ledger;
SQL passes through the executor, and the action service evaluates eligibility.
Constructing a record does not perform those operations. Revalidate changed records at persistence boundaries;
in-place mutation and unchecked `model_copy(update=...)` bypass construction checks.

## Records

| Contract | Contents |
| --- | --- |
| `Run` | UUID, question, dataset, status, and timezone-aware creation time (UTC by default) |
| `QueryRecord` | UUID, run UUID, role, proposed SQL, optional executed SQL, capped result columns/rows, observed row count, duration in milliseconds, error, and truncation flag |
| `Claim` | UUID, run UUID, text, claim type, cell coordinates, and optional linked query UUID |
| `Verdict` | Claim UUID, verification tier, status, confidence from 0 to 1, reason, and evidence references |
| `Action` | UUID, run UUID, kind, JSON payload, risk tier, evidence claim UUIDs, gate result/reasons, and approval state |
| `BenchmarkCase` | UUID, correct base SQL, optional mutated candidate SQL, mutation type, expected label, and optional verifier outcome |

IDs are generated for new records; foreign IDs must be supplied. New runs start
`pending`; neither construction nor parsing marks them completed or verified.

## Query results and evidence

The analysis workflow uses `SqlDraft`, `NarrativeDraft`, and `AnalysisResult`. Analysis results
include `provider_mode` (`live` or `fixture`) and a fixed `verification_status` of
`not_run`. Completed analyses are unverified drafts until verification runs. `QueryRecord.executed_sql` holds the exact bounded SQL used by the
executor; it stays null when the SQL guard rejects a draft before execution.

Results store at most 1,000 rows. Each row must have exactly as many cells as there
are column labels. Duplicate column labels are supported: references use positions
rather than names. Empty successful results retain their column labels. Failed
queries contain an error and no result data, with a zero row count.

`row_count` counts rows observed by the executor. For complete results, it equals
the stored row count. For truncated results, it must exceed the stored row count
and is a lower bound on the full result. The future executor can fetch one extra
row to detect truncation without materializing the entire result.

Cells contain JSON scalars: strings, integers, finite floats, booleans, or null.
The executor will normalize dates to ISO strings and exact decimals to strings
without losing precision. Numeric verification must parse decimal strings as
decimals rather than compare them lexically.

`CellReference(row_index=0, column_index=1)` points to the second cell in the first
stored row. A claim with cell references must have a `linked_query`. An
`EvidenceReference` supplies a query UUID and optionally a cell coordinate.
Coordinates cannot be negative or fractional. The ledger service will check
that the query exists, belongs to the same run, and contains the referenced cell.

## Categories and defaults

- Run status: `pending`, `running`, `completed`, `failed`.
- Query role: `primary`, `rederived`, `statistical`.
- Claim type: `numeric`, `comparison`, `trend`, `causal`, `other`.
- Verification tier: `1` mechanical, `2` statistical, `3` LLM judge.
- Verdict status: `supported`, `contradicted`, `unverifiable`.
- Action kind: `internal_note`, `alert`, `ticket`, `scheduled_query`.
- Risk tier: `low`, `medium`, `high` (must be supplied explicitly).
- Gate result: `pending` (default), `allowed`, `blocked`.
- Approval state: `not_required` (default), `pending`, `approved`, `rejected`.
- Mutation type: `none`, `drop_filter`, `join_type`, `fan_out`, `date_boundary`,
  `remove_distinct`, `denominator`.

Supported verdicts require at least one evidence reference. A reference alone
does not prove a claim; verifiers will decide its validity. Confidence records a
verifier's score, not a calibrated probability.

Actions require at least one evidence claim UUID. Blocked actions require a
reason. High-risk actions must supply an explicit approval state other than
`not_required`; they should start `pending`. Gate eligibility and approval are
separate: an allowed gate does not authorize dispatch without any required
approval. The [action layer](actions.md) enforces gates, versioned approval
transitions and local outbox simulation.

Correct benchmark baselines use `mutation_type="none"` and have no candidate.
Faulty cases require a mutation type and changed candidate SQL. Expected labels
are ground truth supplied by the benchmark author; these models do not prove
that a mutation actually changes the result. `verifier_outcome` starts null until
evaluation and then uses the three verdict statuses, preserving abstention.

## Example

```python
from app.models import Claim, QueryRecord, Run, Verdict

run = Run(question="What is revenue?", dataset="synthetic_ecommerce")
query = QueryRecord(
    run_id=run.id,
    role="primary",
    sql="SELECT 91 AS revenue",
    result_columns=["revenue"],
    result_rows=[[91]],
    row_count=1,
    runtime_ms=1.5,
)
claim = Claim(
    run_id=run.id,
    text="Revenue is 91.",
    type="numeric",
    linked_query=query.id,
    referenced_cells=[{"row_index": 0, "column_index": 0}],
)
verdict = Verdict(
    claim_id=claim.id,
    tier=1,
    status="supported",
    confidence=1.0,
    reason="Example only: the number matches the referenced result cell.",
    evidence_refs=[{"query_id": query.id, "cell": {"row_index": 0, "column_index": 0}}],
)
assert Verdict.model_validate_json(verdict.model_dump_json()) == verdict
```

This example constructs and validates records locally. It does not execute SQL
or run a verifier. See the contract tests for linked records and invalid inputs.

Pydantic references: [models](https://docs.pydantic.dev/latest/concepts/models/)
and [validators](https://docs.pydantic.dev/latest/concepts/validators/).

## Claim extraction and review contracts

`TextSpan` uses nonempty zero-based character offsets with an exclusive end.
`ClaimDraft` adds a required source span, numeric assertions, and optional label
bindings; `ExtractedClaims` contains 1–100 drafts. A numeric assertion binds an
exact mention span to one cell or two arithmetic operands and an explicit unit.
The application assigns UUIDs and query identity when converting drafts into claims.
Older `Claim` construction remains compatible; source spans and assertions are
optional at the general contract boundary and required where the review needs them.

`ClaimReview` is the review snapshot: run/query identity, narrative
SHA-256, provider mode, ordered claims/verdicts, optional re-derived query and
Tier 1 assessment, and a sanitized failure. It requires exactly one aligned verdict
per claim. Mechanical support requires numeric bindings and matching references;
all support requires passing query checks. Tier routing saves traces and saved
statistical query records. Traces must match every final verdict; later tiers cannot
override mechanical contradictions, statistical warnings, or causal policy.
The ledger enforces coverage, ownership, cell bounds, and atomic persistence.

`AnalysisResult` exposes saved `claims`, `verdicts`, and `claim_review_error`.
Its status is `not_run`, `mechanical_claims_checked`, `routed_claims_checked`, or
`claim_checks_failed`. Query roles include `statistical` for supplemental evidence.
Mechanical completion can include contradicted/unverifiable claims and does not
authorize actions. See [the claim guide](claims.md) for precision, units, fallback
behavior, and the boundary between numeric checks and later semantic verification.

## Retry sessions

`RetrySession` stores the original question/dataset, provider mode, a strict 0–2
retry budget, lifecycle status, and final run ID. `RetryAttempt` links an index to
its `AnalysisResult`, optional `ClaimReview`, and the exact `VerifierFeedback`
supplied to the analyst. `RetryResult` validates contiguous positions, unique run
IDs, unchanged context, preceding feedback identity, the budget and terminal state.

Success requires a matching completed routed review with supported claims and
passing query checks. Feedback is bounded and marks any omitted diagnostics;
source records are retained. See [the retry guide](retries.md) for persistence,
cancellation and CLI semantics.

## Action and outbox contracts

`ActionRequest` names the kind, a registered destination, unique evidence claim IDs,
optional schedule cadence and optional corrected-action provenance. It has no risk,
gate or approval override. `ActionDraft` selects a constrained template and may
supply a read-only follow-up SELECT; factual payload text comes from stored claims.

`ActionRecord` combines the general `Action` with its request, `DraftAttempt`,
optional `AdversarialAssessment`, `OutboxRecord` and ordered `ActionEvent` history.
Hashes bind the payload and evidence. The event chain must match the outbox version
and state; high-risk approval requires an explicit operator event. The store
recomputes gates from saved source data rather than trusting client status fields.
See [the action guide](actions.md) for lifecycle and simulation boundaries.

## Report contracts

`ReportSnapshot` contains the saved `AnalysisResult` and matching `ClaimReview`.
It requires a completed analysis, reviewed status, identical ordered claims and
verdicts, matching provider mode and narrative hash, complete text coverage,
same-run queries and valid citations. Failed extraction remains reportable as
an explicitly unverifiable fallback. Unsupported evidence is retained with its
verdict; reports do not require every claim to be supported.

`ReportRecord` adds an application-assigned UUID, aware creation time and renderer
version. Its stable path is `/reports/{id}`; evidence paths additionally identify
a claim within that snapshot. The store saves a canonical SHA-256 digest, validates
it on reload and enforces one report per run. Rendering escapes saved text and
introduces no new model-authored facts. See [the report guide](reports.md) for
presentation, snapshot immutability and local viewer boundaries.

## API jobs and progress

`StartRun` accepts an explicit fixture/live mode, registered dataset, optional
question, a strict 0–2 retry budget and an alert-drafting preference. Scripted
requests cannot override the fixture question or dataset. Live requests require
a nonblank question. No gate, verdict or approval overrides are accepted.

`JobRecord` stores the request, job/session UUID, creation time, lifecycle status
and sanitized failure. Queued/running jobs transition to completed, failed or
cancelled; terminal jobs reject further changes. `ProgressEvent` records a strictly
positive sequence, stage, message, optional attempt run ID and creation time.
The store serializes events per job and SSE supports replay by sequence.

`ActionDecision` requires a nonnegative expected version, nonblank operator label
and reason. The existing action store enforces legal transitions, actor policy,
immutable payloads and evidence gates. See [the API/UI guide](api-ui.md) for ID
relationships, request protection, single-worker recovery and local operator scope.

## Runtime and seed metadata

`Settings` now validates the workflow deadline, bind address, port, canonical
public origin and operator access mode. Non-loopback binding requires password
access and an explicit origin; non-loopback origins require HTTPS. The operator
password is a masked secret. Password-mode API requests cannot invoke live model
workflows or draft actions from legacy live analyses.

`verity.demo_seeds` links an integer seed version to a completed API job. Metadata
is published only after both reviewed attempts, reports and simulated proposals
are saved. A seed lock serializes creation; the existing server lock prevents a
new seed worker from racing an active API worker. Reuse preserves all subsequent
operator decisions. `demo_job_id` and `demo_seed_version` are authenticated config
metadata in password mode, not evidence of a fresh model analysis.

Terminal jobs can carry a sanitized user-facing diagnostic for exhausted
verification. An overall deadline settles cancellation before recording failure;
the saved retry session and partial evidence remain inspectable. See
[the runtime guide](runtime.md) for caching and deployment boundaries.
