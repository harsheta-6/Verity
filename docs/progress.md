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
awaiting user evaluation before Phase 1. No Phase 0 changes have been staged,
committed, or pushed by the implementation assistant.

## Remaining phases

- [ ] Phase 1: Synthetic data, planted truths, public dataset, and read-only database role.
- [ ] Phase 2: Analyst agent, sandboxed executor, and run/query persistence.
- [ ] Phase 3: Tier 1 verifiers and mutation benchmark with measured results.
- [ ] Phase 4: Claim extraction, numeric matching, and claim/verdict ledger.
- [ ] Phase 5: Statistical checks, independent LLM judge, and tier routing.
- [ ] Phase 6: Retry loop with every attempt recorded.
- [ ] Phase 7: Action drafting, risk gates, adversarial checks, outbox, and approvals.
- [ ] Phase 8: Reports, stable URLs, and claim evidence pages.
- [ ] Phase 9: API, progress streaming, and UI.
- [ ] Phase 10: Hardening, deployment, and seeded demo.
- [ ] Phase 11: Documentation, demo video, and submission.
