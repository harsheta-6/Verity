# Build progress

Each step pauses for review before the next begins. Commits and pushes are manual.
A phase is complete only when its stated acceptance test passes.

## Phase 0: Foundations

- [x] Step 1: Repository, Python project, and configuration for keys and database URLs.
- [ ] Step 2: Pydantic contracts for runs, queries, claims, verdicts, actions, and benchmark cases.
- [ ] Step 3: Model-provider interface, structured output validation, retry/backoff, and clear errors.
- [ ] Step 4: Structured logging with a run ID on every log line.

Acceptance test: call the provider interface and receive a validated structured object.
This test is pending; Step 1 alone does not complete Phase 0.

### Step 1 verification

Validated locally on Python 3.13.0:

- `python -m pytest -q`: 12 tests passed.
- `python -m ruff check .`: passed.
- `python -m ruff format --check .`: passed.
- `python -m app`: printed valid configuration without credentials or network access.
- Git ignore checks: `.env`, `.env.local`, and `.venv` are excluded.

Review checkpoint: awaiting evaluation before starting Step 2. No files have been
staged, committed, or pushed by the implementation assistant.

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
