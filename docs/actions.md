# Gated actions and the simulated outbox

Phase 7 drafts notes, alerts, tickets and read-only follow-up queries from saved
claim evidence. Every proposal receives a server-evaluated gate and a persistent
outbox entry. All delivery is simulated: no messages, external tickets, financial
operations, jobs, or scheduled SQL executions are performed.

## Review locally

```powershell
.\.venv\Scripts\python.exe -m bench.check_phase7
.\.venv\Scripts\python.exe -m app list-actions --run RUN_UUID
.\.venv\Scripts\python.exe -m app show-action ACTION_UUID
```

[The acceptance report](phase7-validation.json) includes before/after snapshots:
a contradicted action is blocked, corrected retry evidence releases a new action,
and a high-risk action waits for approval before a fixture operator approves and
locally simulates it. Approvals in this benchmark apply only to synthetic fixture
records. Live drafting/adversarial model quality remains deferred.

To review a fresh pending item yourself, first create a new source run:

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case retry_prose_demo --retry
.\.venv\Scripts\python.exe -m app draft-action FINAL_RUN_UUID --kind ticket --target finance_review --claim SUPPORTED_CLAIM_UUID --fixture
.\.venv\Scripts\python.exe -m app show-action ACTION_UUID
```

Use the final attempt's run and claim IDs from the session output. Repeat `--claim`
to include more evidence. `--fixture` must match a fixture source; live and fixture
action modes cannot be mixed. A blocked proposal returns a nonzero exit code but
retains its payload, reasons and history for inspection.

## Risk and gate policy

The model cannot choose risk, gate result, approval or destination. Destinations
are server-defined aliases with known scope:

| Kind/destination | Risk | Requirements |
| --- | --- | --- |
| Internal note to `local_notes` | Low | Every cited claim supported. |
| Internal alert, ticket or follow-up | Medium | Supported claims and agreeing independent re-derivation. |
| Any kind to `external_review` or `finance_review` | High | Medium requirements, adversarial clearance, and explicit operator approval. |

Other internal aliases are `regional_lead`, `ticket_queue` and `query_schedule`.
`finance_review` marks financial-impact intent; merely quoting a historical revenue
amount in an internal alert does not turn that alert into a money operation.
Unregistered destinations are rejected.

Any contradicted, unverifiable, missing, foreign, causal, failed or capped evidence
blocks the proposal. A retry source must also be the succeeded session's final
attempt. Supported subsets can be selected explicitly, but the model cannot drop
requested unsupported claims to make a gate pass. The blocked action stays intact.
A new action from a corrected retry may use `--supersedes BLOCKED_ACTION_UUID`;
the store requires an earlier attempt in the same retry family and the same kind,
destination and cadence. It does not rewrite the original action's history.

## Draft and adversarial boundaries

The drafter sees only selected supported claims, requested kind/destination,
dataset and source SQL. It selects a neutral template and returns the same evidence
IDs. Factual body text is rendered from exact saved claims, not new model prose.
Extra risk/approval fields, changed evidence IDs and wrong templates fail closed.

For `scheduled_query`, the drafter can supply a SELECT. It must pass the existing
SQL allowlist and dataset guard. Cadence is `once`, `daily` or `weekly` (default
daily); the query is stored as a draft and is never executed by simulation.

High-risk proposals receive a separate adversarial request instructed to find
wrong grain, population, denominator, dates, NULL handling, causes and unsupported
action scope. Its fresh context contains the action, selected claim text, original
question, primary query and relevant re-derived evidence. It excludes prior gate
decisions, approvals and verifier reasoning. Model identity is recorded.

Clearance requires full claim coverage, valid source citations, no unresolved
issues and confidence meeting the policy floor of `0.8`. Confidence is not a
calibrated probability. Concerns, incomplete/invalid output, missing configuration,
provider failure or oversized context block release. Clearance binds hashes of
the exact payload and evidence; it is not human approval.

Live drafting uses the configured model provider. Optional
`VERITY_ACTION_ADVERSARY_MODEL_NAME` selects the adversarial model on the same
provider endpoint/key through a separate client. A missing adversary blocks high
risk. Fixture commands use HTTP mocks; no live model accuracy or prompt-injection
resistance is claimed by these tests.

## Approval and simulation

```mermaid
stateDiagram-v2
    [*] --> blocked: gate fails
    [*] --> ready: low or medium passes
    [*] --> awaiting_approval: high passes adversarial checks
    awaiting_approval --> ready: explicit approval
    awaiting_approval --> rejected: explicit rejection
    ready --> simulated: local simulation only
```

Inspect the current outbox version, payload and evidence before deciding:

```powershell
.\.venv\Scripts\python.exe -m app approve-action ACTION_UUID --version 0 --actor "your-name" --reason "Reviewed the evidence and proposed scope"
.\.venv\Scripts\python.exe -m app reject-action ACTION_UUID --version 0 --actor "your-name" --reason "Do not proceed"
.\.venv\Scripts\python.exe -m app simulate-action ACTION_UUID --version 1 --actor "local-operator" --reason "Simulate the approved draft"
```

Approval/rejection is valid only from `awaiting_approval`. The expected version
prevents stale decisions; approval increments it. Blocked actions cannot be
approved, and rejected actions cannot be revived or simulated. Simulation requires
`ready` and rechecks current evidence, payload integrity and high-risk approval.
Repeated simulation returns the existing result without another event.

The CLI assumes a trusted local operator. `actor` is an audit label, not an
authentication credential. Authenticated remote approvals belong to the later
API/UI work. There is no delivery adapter or scheduler behind these commands.

## Persistence and validation

Private tables `verity.actions`, `verity.outbox` and `verity.action_events` save
the proposal, draft attempt, gate reasons, adversarial assessment, approval and
ordered events. Source evidence is reloaded under locks at commit and transition
time. Payload/evidence hashes, event chains and versions are checked. All writes
for one proposal or transition commit atomically. Analytics cannot read or write
these tables, even after disabling its read-only transaction default.

Identical proposal/evidence requests reuse the existing immutable action. Advisory
locks and a unique key prevent duplicate persisted proposals under concurrency;
versioned row locks allow only one competing approval. A blocked action is not
resampled until a model eventually clears it. Changed evidence creates a new
proposal; payload editing and in-place retries are not exposed. Decisions apply
to saved evidence snapshots and do not refresh the underlying business data.

Acceptance and tests cover correction release, all risk tiers, high-risk waiting,
rejection, adversarial concerns and missing clearance, forged citations, altered
payloads, unsafe SQL, duplicate proposals, concurrent approvals, stale versions,
foreign claims, mode separation, role isolation and CLI reload. The scripted
adversary tests contracts and enforcement, not live reasoning quality.
