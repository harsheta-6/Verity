# Verified retries

Retry sessions run the analyst and verifier repeatedly for the same question and dataset,
using saved diagnostics to correct unresolved output. It allows one initial attempt
and up to two retries. Every attempt has its own run, SQL, results, narrative,
claims, verdicts and routing trace; previous attempts are preserved.

## Review locally

With the existing database running:

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case retry_west_demo --retry
.\.venv\Scripts\python.exe -m app show-session REPLACE_WITH_SESSION_UUID
.\.venv\Scripts\python.exe -m app show-run REPLACE_WITH_ATTEMPT_RUN_UUID
.\.venv\Scripts\python.exe -m bench.check_retries
```

`--retry` includes routed verification. It returns a session and its ordered
attempts. `--max-retries 0`, `1`, or `2` sets the number of additional attempts;
the default is two. `show-run` and `show-review` still inspect individual runs.
`show-session` reloads the complete history and exact input feedback for every retry.

The West fixture first omits the completed-order filter, producing inflated
totals of 2,437,459 and 1,838,864 cents. Question checks and clean re-derivation
flag it. The retry receives those findings, restores the filter, and returns
2,400,000 and 1,800,000 cents with supported numeric claims. Both SQL versions,
both result sets, and their verdicts remain available.

All model responses in these commands are scripted HTTP fixtures. PostgreSQL
execution, verification, feedback construction, limits and persistence are real.
Live correction quality remains deferred; no reasoning-accuracy claim is made.

## Stop conditions

A session succeeds only when its latest attempt has a completed routed review,
passing query checks, at least one claim, and a supported final verdict for every
claim. Finishing SQL execution or generating a draft alone is insufficient.

Unresolved verdicts, extraction failure, and recorded analysis failures can trigger
another attempt. The loop stops early after success, or ends `exhausted` after its
configured budget. Exhaustion retains the unresolved result and never relabels it
supported. Unexpected review/storage errors end `failed` when the state store is
available; cancellation ends `cancelled` after in-flight work settles.

Analysis commands return zero only for a succeeded retry session. Exhausted or
failed execution returns nonzero. Reading an existing session returns zero even
when it describes an exhausted workflow. Provider HTTP retry/backoff is separate
from this maximum of three analysis attempts.

## Feedback and independence

Only the analyst receives feedback: the previous run ID and SQL, query findings,
unresolved claims/reasons, and sanitized analysis/extraction errors. Exact feedback
is saved before the next attempt begins. Text is byte-bounded; omitted diagnostics
and truncation are explicitly marked. Full source records remain in the ledger.
Neither corrected SQL nor expected answers are supplied by the runtime feedback
builder. The original question and dataset are enforced across attempts.

The re-deriver continues to see only the question/schema, the extractor only the
current narrative/query, and the judge only the current claim/SQL/result. Retry
feedback is diagnostic data, not permission to relax the sandbox or verification
rules. Causal claims stay unverifiable. Means require statistical context even if
the analyst rephrases an SQL `AVG` result as a generic value.

Statistical plans remain trusted server configuration as described in
[the verification guide](verification.md). Missing evidence is not invented to
make a retry pass. Success reflects the configured verification policy; it does
not prove answer completeness or real-model accuracy. The separate
[Action gate](actions.md) only releases actions from eligible evidence.

## Persistence and interruption

`verity.retry_sessions` stores the budget, status and final run ID.
`verity.retry_attempts` stores ordered run membership and input feedback. Reserving
an attempt creates its pending run and membership in one transaction before model
execution. Unique positions/run IDs and a locked parent prevent duplicate or
out-of-budget reservations. Feedback must match the immediately preceding saved
attempt, and a supported attempt cannot be retried.

In retry mode, re-derived/statistical queries are recorded immediately through a
state-writing wrapper around the read-only executor. Review saving reuses those
records only if they match exactly. An interrupted review can therefore retain its
queries without claiming that verification finished. Cancellation waits for an
already-started query and its recording, then stops without another attempt.
Completed sessions reject further evidence or reviews on their child attempts.

Review snapshots themselves remain atomic. Normal `--verify` behavior is unchanged.
Analytics cannot read retry state tables. Logs contain IDs and event names rather
than prompts or feedback. Abrupt process termination or a state-store outage can
leave a recorded session `running`; inspect its history rather than assuming
success. Automatic crash recovery/resumption is not implemented.

## Retry behavior

The retry checks exercise retry histories and feedback; the command writes output under `.local/validation/retries.json`.

| Fixture | Expected outcome | Attempts |
| --- | --- | ---: |
| `retry_west_demo` | Correct omitted status filter | 2 |
| `retry_prose_demo` | Correct a contradicted June amount | 2 |
| `retry_last_attempt_demo` | Correct on the last allowed attempt | 3 |
| `retry_clean_demo` | Stop immediately after support | 1 |
| `retry_query_error_demo` | Reject unsafe SQL, then correct it | 2 |
| `retry_causal_demo` | Remove unsupported causal overreach | 2 |
| `retry_exhausted_demo` | Retain unresolved output after the cap | 3 |
| `retry_exhausted_demo --max-retries 0` | Retain unresolved initial attempt | 1 |

Successful final totals are checked against independent independent ground truth.
Additional tests cover feedback provenance, concurrent reservations, cancellation,
partial verifier evidence, closed histories, bounded feedback and CLI reload.
