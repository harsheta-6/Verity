# Build progress

Review checkpoints are at the end of each phase, per the updated user instruction.
Commits and pushes are manual.
A phase is complete only when its stated acceptance test passes.

## Phase 0: Foundations

- [x] Step 1: Repository, Python project, and configuration for keys and database URLs.
- [x] Step 2: Pydantic contracts for runs, queries, claims, verdicts, actions, and benchmark cases.
- [x] Step 3: Model-provider interface, structured output validation, retry/backoff, and clear errors.
- [x] Step 4: Structured logging with a run ID on every log line.

Acceptance test: call the provider interface and receive a validated structured object.
Passed using offline HTTP fixtures through the real provider adapter. A validated
Pydantic object is returned. Live API credentials and model availability remain
untested; the fixture check makes no model-quality claim.

### Step 1 verification

Validated locally on Python 3.13.0:

- `python -m pytest -q`: 12 tests passed.
- `python -m ruff check .`: passed.
- `python -m ruff format --check .`: passed.
- `python -m app`: printed valid configuration without credentials or network access.
- Git ignore checks: `.env`, `.env.local`, and `.venv` are excluded.

Step 1 review checkpoint passed: the user requested continuation to Step 2.

### Step 2 verification

Implemented all six contracts in `app/models.py`, with enums and typed cell/evidence
references. See [the contract reference](data-contracts.md) for field semantics,
result caps, precision handling, defaults, and enforcement boundaries.

Validated locally on Python 3.13.0:

- `python -m pytest -q`: 66 tests passed (54 contract tests and 12 configuration tests).
- `python -m ruff check .`: passed.
- `python -m ruff format --check .`: passed.
- All six records serialize to JSON and validate back into equivalent models.
- Invalid row shapes/counts, implicit decimal precision loss, missing evidence,
  invalid confidence, and inconsistent gate/mutation metadata are rejected.

The user requested completion of the whole phase before the next review.

### Steps 3 and 4 verification

Implemented the async provider protocol, OpenAI-compatible adapter, plain/structured
methods, bounded retries with backoff/jitter, typed failures, timeout handling, and
JSON logs with async-safe run context. See [the provider guide](providers.md).

Validated locally on Python 3.13.0:

- `python -m pytest -q`: 122 tests passed.
- `python -m ruff check .`: passed.
- `python -m ruff format --check .`: passed.
- `python -m app --provider-demo`: plain completion and validated structured object;
  all six log records carried the same run ID as the output.
- `python -m app`: configuration check passed without network access.
- Rate limits, retries, malformed envelopes/JSON, invalid structured output,
  refusals, authentication errors, timeouts, cancellation, redaction, and concurrent
  run-ID isolation are covered by offline tests.

Phase 0 implementation and offline acceptance are complete. Review checkpoint:
the user requested Phase 1, Steps 1 and 2. No Phase 0 changes were staged,
committed, or pushed by the implementation assistant.

## Phase 1: The data

- [x] Step 1: E-commerce schema: customers, orders, order_items, products, regions, refunds.
- [x] Step 2: Fixed-seed generator with planted revenue, regional drop, pricing error, and inactivity.
- [x] Step 3: Data dictionary documenting the planted truths.
- [x] Step 4: Load a real, messy public dataset as a second dataset.
- [x] Step 5: Read-only database role with a statement timeout.

The user requested completion of the remaining steps before review. See
[the generator guide](../bench/README.md), [data dictionary](data-dictionary.md),
and [database guide](database.md).

### Steps 1 and 2 verification

- Shared DDL includes primary/foreign keys, money/quantity checks, indexes, and
  a composite refund-to-item/order foreign key.
- Default data includes four regions, 240 customers, 16 products, 1,968 orders
  (1,920 completed), multiple items per order, and 261 partial refunds.
- Same-seed exports are byte-identical and preserve global random state.
- Independent SQL checks verify all six monthly revenue totals, a 25% West drop,
  eight pricing-error lines, and 75% versus 10% May-to-June cohort inactivity.
- SQL checks verify exact line/order reconciliation, refund limits, nulls,
  timestamp boundaries, and foreign-key integrity on seeds 42 and 7.
- Tests demonstrate that join fan-out and missing status filters inflate revenue.
- Full suite: 160 tests passed, including 38 synthetic-data tests; lint and
  formatting checks passed.
- Generated the default PostgreSQL artifact at `data/generated/synthetic.sql`:
  13,547 item rows, with generated output excluded from Git.

The first two steps were initially validated in SQLite. The final phase acceptance
below uses actual PostgreSQL, including privileges and timestamps.

### Steps 3–5 and phase acceptance

- Documented every synthetic column, joins/grains, money/time/null semantics,
  all monthly regional targets, and the exact drop/pricing/inactivity truths.
- Downloaded and SHA-256 pinned UCI Bank Marketing's complete 45,211-row CSV.
  Loaded it into `analytics_public`, preserving original strings in JSONB and
  source row positions alongside normalized fields. Attribution: CC BY 4.0.
- Installed a SHA-512-verified portable PostgreSQL 19.0 runtime under ignored
  `.local/`. The localhost-only cluster uses generated credentials and SCRAM.
- Loaded both datasets into separate analytics schemas, with NOLOGIN data
  ownership and an isolated state-writer role.
- Logged in as `verity_analytics` and checked every planted truth with plain SQL.
  Checked public row counts, source hashes, and missing-value transformations.
- Verified 12 prohibited operations return insufficient-privilege SQLSTATE
  `42501`, including DML, table/schema/temp creation, state access, and role
  escalation. Probes disable the read-only transaction default to prove actual
  ACL enforcement and always roll back.
- Verified the real three-second statement timeout cancels `pg_sleep(4)` with
  SQLSTATE `57014`.
- Verified setup can run repeatedly without duplicate imports, state-writer
  isolation, and SELECT-only defaults for future data-owner tables.
- Full suite with `--postgres`: 175 tests passed, including all four PostgreSQL
  integration tests. Regular offline suite: 171 passed, four explicitly skipped.
- Lint/formatting checks passed. Graceful local database stop/restart passed.

Acceptance evidence: [phase1-validation.json](phase1-validation.json).
Phase 1 is complete. The user requested continuation to Phase 2.
The local database is running for review. Credentials, runtime files, source
archives, and generated SQL are ignored by Git. No changes have been staged,
committed, or pushed by the implementation assistant.

## Phase 2: Analyst agent and sandboxed executor

- [x] Step 1: Live schema introspection with compact column/key descriptions.
- [x] Step 2: SQLGlot SELECT policy, dataset scoping, read-only execution, row/time limits.
- [x] Step 3: Structured SQL generation, sandbox execution, and structured narrative drafting.
- [x] Step 4: Persist and reload runs, query records, result rows, and narrative/error states.

The user explicitly deferred live-model validation and selected fixture testing.
Acceptance used scripted provider responses with actual PostgreSQL for metadata,
SQL execution, and persistence. Ten CLI-ready questions returned expected SQL
results and saved narratives; thirteen malicious SQL drafts were blocked before
untrusted SQL execution and persisted as failed attempts. This demonstrates pipeline
behavior, not live text-to-SQL reasoning quality.

Additional validation covers schema primary/composite foreign keys, original and
executed SQL history, truncation, real executor timeout, exact numerics, empty and
failed queries, result size limits, role/state isolation, ledger transitions,
provider failures, cancellation, and CLI reload. In-flight query attempts remain
recorded when a run is cancelled. All outputs retain `verification_status=not_run`.

Final validation: 268 tests passed with live PostgreSQL enabled, including 14
PostgreSQL integration tests. Lint, formatting, and dependency checks passed.

Review [the analysis guide](analysis.md) and [acceptance report](phase2-validation.json).
Phase 2 implementation and fixture acceptance are complete. Live model validation
remains deferred by user choice. The user requested continuation to Phase 3;
no files were staged, committed, or pushed by the implementation assistant.

## Phase 3: Tier 1 verifiers and mutation benchmark

- [x] Step 1: Schema-aware SQL lints for fan-out, duplicated entity counts,
  timestamp bounds, and nullable aggregates, with known-bad and safe controls.
- [x] Step 2: Result sanity checks, explicit metric units and live population bounds.
- [x] Step 3: Question/schema-only re-deriver and Decimal-safe result comparison.
- [x] Step 4: 32 reference questions with independent ground truth and six mutation families.
- [x] Step 5: PostgreSQL benchmark with overall/component/per-family catch and false-positive rates.

The benchmark executes 113 cases: 32 clean controls and 81 mutations. It verifies
that 68 mutations change the answer and records 13 unchanged-result controls.
Invalid/failed/truncated mutation executions abort rather than count as catches.

Measured model-free catch rate is 54/68 (79.41%), up from 22/68 (32.35%) for SQL
lint plus result sanity alone. Additional checks use explicit completed-status,
distinct-customer and ISO-month requirements from the question, without expected
answers. There are zero alerts on 32 clean controls, and three alerts on 45
correct-outcome controls when unchanged-result mutations are included (6.67%).

Known-correct clean-query fixtures bring catch rate to 68/68 and retain the same
three outcome-control alerts. That figure tests pipeline comparison, not live
LLM reasoning. Live model validation remains deferred as requested. A deliberate
shared-wrong-result unit test preserves the comparator's known blind spot.

At the Phase 3 checkpoint, implementation recorded query-level risk assessments
only. Claim extraction and verdict persistence are added in Phase 4 below;
retry feedback and action gating are added in Phases 6 and 7 below.

Final validation: 313 tests passed with live PostgreSQL enabled, including 16
PostgreSQL integration tests. Lint, formatting, and diff whitespace checks passed.

Review [the Tier 1 guide](tier1.md) and [complete benchmark evidence](tier1-benchmark.json).
Phase 3 implementation and fixture-assisted benchmark are ready for review before
Phase 4. No changes have been staged, committed, or pushed by the implementation assistant.

## Phase 4: Claim extraction and the ledger

- [x] Step 1: Structured claim extraction with typed atomic drafts, verbatim spans,
  numeric/label bindings, application-assigned identity, and full narrative coverage checks.
- [x] Step 2: 20 handwritten paragraphs with 21 annotated expected claims and
  fixture extraction contract tests. Live prompt reliability validation remains deferred.
- [x] Step 3: Decimal-safe numeric matching with explicit citations, units, rounding,
  currency scaling, exact counts, ratios, changes, context, and conservative abstention.
- [x] Step 4: Atomic private claim/verdict snapshots, complete verdict coverage,
  re-derived query evidence, sanitized fallback, idempotent review, and CLI reload.

The user continues to defer live model validation. Scripted HTTP extraction
responses match the annotated text, types, spans, and bindings in all 20 cases.
The numeric matcher produces 11 supported, three contradicted, and seven
unverifiable verdicts from hand-authored result fixtures. Query checks in these
isolated matcher cases are assumed passing. These results measure contracts and
numeric logic, not live extraction accuracy or prompt reliability.

Separate full runs execute primary and re-derived SQL against actual PostgreSQL.
The saved demo includes a supported May revenue claim, a deliberately incorrect
June amount marked contradicted, and an unverifiable pricing cause. Every claim
has one verdict and reloads with its evidence. Omitting the causal sentence fails
coverage and saves the whole narrative as an unverifiable fallback instead.

Integration checks cover atomic rollback of invalid cross-run references,
stale narratives, provider-mode separation, missing verdicts, bad cells,
provider failure, repeated-review behavior, and analytics-role denial on all
three new tables. Supported records represent mechanical numeric evidence;
statistical and semantic verification follow in Phase 5, with action gating in Phase 7.

Final validation: 373 tests passed with live PostgreSQL enabled, including 28
PostgreSQL integration tests. Lint, formatting, dependency, and diff whitespace
checks passed. No additional dependencies were introduced.

Review [the claim guide](claims.md) and [acceptance evidence](phase4-validation.json).
Phase 4 implementation and fixture acceptance are complete. Live extraction
quality and prompt iteration remain deferred by user choice. Awaiting user review
before Phase 5. No changes were staged, committed, or pushed by the implementation assistant.

## Phase 5: Statistical checks, judge, and routing

- [x] Step 1: Sample-size warnings, upper-tail mean sensitivity, and period/population comparability.
- [x] Step 2: Independent LLM judge and causal-claim enforcement.
- [x] Step 3: Tier routing.
- [x] Step 4: Benchmark with each tier's added value and false-positive rates.

Statistical checks return typed Tier 2 risk assessments with explicit observation
contracts. The judge requires a different configured model and receives only the
claim, SQL and result. Causal claims, unresolved numeric bindings, unsafe query
evidence and statistical gaps cannot be promoted by later stages. Low-confidence
or invalid judge output abstains. No retry or action engine is included.

The optional `--verify` workflow runs Tier 1 on every claim, then statistics and
the judge only when needed. Trusted statistical plans remain caller configuration;
the CLI abstains when a required plan is missing. `show-review` reloads per-tier
traces and evidence. Final verdicts and supplemental statistical queries save
atomically, including rollback for invalid references in intermediate traces.
Existing mechanical-only runs and saved Phase 4 snapshots remain compatible.

The rerun SQL benchmark retains 68/68 answer-changing fault catches with clean-query
fixtures. Model-free checks remain 54/68; later tiers add zero SQL catches on this
already-settled corpus. There are zero alerts on 32 clean controls and the same
three alerts on 45 correct-outcome controls (6.67%) including equivalent mutations.
Tier 2 adds eight risk flags on 12 controlled cases, with no alerts on four safe
controls. The scripted judge adds two supports and two contradictions on eight
semantic contract cases; causal cases never call it. No new false positives or
scripted false supports are introduced on these controls. Risk flags, SQL faults,
and semantic contract outcomes are reported separately.

Final validation: 484 tests passed, including 40 PostgreSQL integration tests.
Lint, formatting, dependency and diff whitespace checks passed. No dependencies
were added. Validation covers judge isolation/model identity, policy, abstention,
routing, all statistical checks, persistence, rollback, and CLI reload.

Review [the verification guide](verification.md), [statistical contracts](statistical.md),
and [the complete Phase 5 benchmark](phase5-benchmark.json). Implementation and
fixture acceptance are complete. Live extraction, re-derivation and judge quality
remain deferred by user choice; these measurements do not establish live model
accuracy or production false-positive rates. The user requested continuation to Phase 6.
No files were staged, committed, or pushed by the implementation assistant.

## Phase 6: Verified retry loop

- [x] Step 1: Feed saved verifier diagnostics back to the analyst for at most two retries.
- [x] Step 2: Preserve each attempt, its exact input feedback and its complete ledger history.

Each retry uses a separate run with the same question, dataset and provider mode.
A parent session records the bounded lifecycle and final run ID. Success requires
a completed routed review with supported claims and passing query checks; exhaustion
retains unresolved verdicts. The analyst receives bounded diagnostics, while the
re-deriver, extractor and judge retain their independent input boundaries.

Reservations atomically create pending runs and attempt membership, reject duplicate
positions and false feedback, and enforce the retry budget. Retry-mode verifier
queries save immediately and settle before cancellation propagates. Failed or
cancelled reviews retain their partial evidence. Closed attempts reject new evidence.
SQL AVG evidence still requires statistics even if the draft rephrases it as a value.

Acceptance: the seeded missing-filter question is flagged, receives feedback and
corrects its totals on the next attempt. Original inflated values of 2,437,459 and
1,838,864 cents remain recorded beside corrected values of 2,400,000 and 1,800,000.
All eight fixture scenarios pass, covering query/prose correction, third-attempt
success, immediate success, unsafe SQL rejection, causal abstention and exhaustion.
These use real PostgreSQL and scripted providers; live correction quality remains
deferred by user choice.

Final validation: 514 tests passed, including 51 PostgreSQL integration tests.
Checks cover provenance, budgets, terminal-state rules, cancellation, partial
evidence, concurrent reservations, role isolation, immutable history and CLI reload.
Lint, formatting, dependency and diff whitespace checks passed; no dependencies
were added.

Review [the retry guide](retries.md) and [the complete acceptance histories](phase6-validation.json).
Phase 6 implementation and fixture acceptance are complete. The user requested
continuation to Phase 7. No files were staged, committed, or pushed by the implementation assistant.

## Phase 7: Action layer and simulated outbox

- [x] Step 1: Structured action drafting from selected supported claims, with grounded payload text.
- [x] Step 2: Server-assigned risk tiers and enforced evidence/re-derivation gates.
- [x] Step 3: Snapshot-bound adversarial verification for high-risk proposals.
- [x] Step 4: Private outbox, immutable payloads, versioned approvals and ordered events.

Action kinds cover internal notes, alerts, tickets and read-only scheduled query
drafts. Registered destinations determine scope and financial impact. Model output
cannot lower risk, override verdicts, drop requested unsupported evidence, approve
an action or add factual prose. Failed/foreign/causal/unsupported evidence blocks
release; medium/high risk additionally requires agreeing independent re-derivation.

High-risk clearance requires complete adversarial claim coverage, valid citations,
no concerns and sufficient policy confidence. It binds the source and payload but
still waits for explicit operator approval. Stale versions and competing decisions
cannot both apply. Rejection is terminal; simulation is idempotent and performs
no external delivery or scheduled SQL execution.

Acceptance preserves the blocked action from a contradicted attempt, then releases
a new medium-risk action from corrected evidence with a checked supersedes link.
The report records high-risk pending/approved/simulated snapshots, rejection,
scheduled drafts and adversarial blocking. Duplicate proposals produce one persisted
outbox item; payload tampering and changed source evidence cannot be released.

Final validation: 568 tests passed, including 69 PostgreSQL integration tests.
Checks cover all risk tiers, privacy/ACLs, draft/adversary schema boundaries,
concurrent proposals and approvals, explicit operator events, payload integrity,
foreign evidence, mode separation, rollback and CLI reload. Lint, formatting,
dependency and diff whitespace checks passed; no dependencies were added.

Review [the action/operator guide](actions.md) and [acceptance evidence](phase7-validation.json).
All effects are local simulations. Fixture approvals are test-only; the CLI assumes
a trusted local operator and does not authenticate remote identities. Live model
and adversarial reasoning quality remain deferred. Phase 7 implementation and
fixture acceptance are complete. The user requested continuation to Phase 8.
No files were staged, committed, or pushed by the implementation assistant.

## Phase 8: Evidence-linked reports

- [x] Step 1: Render reports from saved claim/verdict ledger snapshots.
- [x] Step 2: Persist reports with stable identities and relative URL paths.
- [x] Step 3: Add a linked evidence page for every claim.

Reports retain all claims and visibly distinguish supported, contradicted and
unverifiable findings. Contradictions are struck through with the recorded
verifier finding and cited values; unverifiable claims carry an explicit caveat.
No new model-generated factual prose is introduced. Each evidence page includes
submitted/executed SQL, stored rows, highlighted citations, re-derivation and
applicable statistical/judge notes. The header reports all three verdict counts
and labels fixture mode and verification scope.

The private report table preserves a validated analysis/review snapshot with a
canonical hash. Creation is idempotent per run, including concurrent requests;
reloads do not depend on mutable source records. Missing/foreign evidence and
altered records fail closed. Reports survive viewer restarts while the state
database is retained. Application immutability does not prevent a privileged
database owner from rewriting both the snapshot and hash.

The loopback-only viewer serves reports and evidence through GET/HEAD, rejects
writes, escapes ledger text, loads no active/remote content and sanitizes errors.
This is a local review server; the general API/UI and public deployment remain
in later phases. The analytics role cannot read or modify the report table.

Acceptance: all three verdict styles appear, with two supported, one contradicted
and one unverifiable claim. All 19 links and anchors resolve across five HTTP
pages. Identity/content survive reload; HEAD metadata and rejected writes pass.
This uses scripted model fixtures and real PostgreSQL; live model quality remains
deferred by user choice. Automated visual browser review was unavailable because
the browser tool failed before opening the page; the local viewer is available
for user review.

Final validation: 615 tests passed, including 79 PostgreSQL integration tests.
The 47 new report tests cover rendering, citations, HTML injection, snapshot
validation, concurrency, integrity, extraction fallback, tier traces, ACLs and CLI.
No dependencies were added. See [the report guide](reports.md) and
[acceptance evidence](phase8-validation.json). Phase 8 implementation and fixture
acceptance are complete. Awaiting user review before Phase 9.
No files were staged, committed, or pushed by the implementation assistant.

## Remaining phases

- [x] Phase 1: Synthetic data, planted truths, public dataset, and read-only database role.
- [x] Phase 2: Analyst agent, sandboxed executor, and run/query persistence (fixture acceptance).
- [x] Phase 3: Tier 1 verifiers and measured benchmark (live-model reasoning deferred).
- [x] Phase 4: Claim extraction, numeric matching, and claim/verdict ledger (fixture acceptance).
- [x] Phase 5: Statistical checks, independent LLM judge, and tier routing (fixture acceptance).
- [x] Phase 6: Retry loop with every attempt recorded (fixture acceptance).
- [x] Phase 7: Action drafting, risk gates, adversarial checks, outbox, and approvals (simulation).
- [x] Phase 8: Reports, stable URLs, and claim evidence pages (local viewer).
- [ ] Phase 9: API, progress streaming, and UI.
- [ ] Phase 10: Hardening, deployment, and seeded demo.
- [ ] Phase 11: Documentation, demo video, and submission.
