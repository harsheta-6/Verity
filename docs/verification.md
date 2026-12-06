# Tiered verification

The verification pipeline combines mechanical checks, statistical diagnostics,
conditional routing and an independent semantic judge, with a saved trace for
each claim. Statistical warnings are risk signals, and causal claims remain
unverifiable. [Retries](retries.md) provides verified retry sessions;
[Actions](actions.md) provides gated proposals and local outbox simulation.

## Review a complete run

With the existing local database running:

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case tiered_ledger_demo --verify
.\.venv\Scripts\python.exe -m app show-run REPLACE_WITH_RUN_UUID
.\.venv\Scripts\python.exe -m app show-review REPLACE_WITH_RUN_UUID
.\.venv\Scripts\python.exe -m bench.check_verification
```

`--verify` includes extraction and tier routing. The demo uses scripted HTTP model
responses and real PostgreSQL. It saves the correct May amount as supported, the
deliberately incorrect June amount as contradicted, the pricing cause as
unverifiable, and a statement about monthly grouping as supported by the judge.
`show-run` exposes final verdicts; `show-review` includes mechanical verdicts,
statistics, judge results/model identities, routing reasons, and final verdicts.
Existing `--claims` commands retain mechanical-only behavior. Saved reviews are
immutable; repeated review returns the same snapshot.

## Judge isolation

`LLMJudge` requires an explicit provider model name different from the analyst's,
ignoring surrounding whitespace and letter case. Live use requires
`VERITY_JUDGE_MODEL_NAME` in the local `.env`. It uses the configured provider
endpoint/key with a separate provider instance. Choose a genuinely different
supported model; name comparison cannot detect aliases of one underlying model.

Each judge request contains only claim text/type, SQL, and complete columns/rows.
It excludes the question, conversation, IDs, prior verdicts, statistical feedback,
and other agents' reasoning. The adapter sends one system and one user message
without conversation history. SQL and result strings are treated as untrusted data.

The structured response supplies status, confidence, reason, and optional cells.
Application code assigns IDs and tier, validates cell bounds, and rejects extra
fields. Invalid output, provider failure, incomplete/capped evidence, oversized
context, or confidence below the default `0.8` policy threshold cause abstention.
Confidence is not a calibrated probability.

Causal types and common causal wording are blocked before any judge request.
Snapshot validation also prohibits their support. These checks cannot prove that
all natural-language causal overreach was recognized; live evaluation is still
needed.

## Routing policy

Every claim receives its Tier 1 numeric check, alongside the run's query checks
and re-derivation comparison. Routing follows these rules:

1. Causal statements abstain; mechanical contradictions stay contradicted.
2. Failed, capped, empty, mismatched, flagged, or inconclusive query evidence cannot
   be rescued by the judge. Unresolved quantitative bindings also block promotion.
3. Statistics run for a configured trusted plan or a comparison/trend/mean claim,
   including quantitative evidence containing SQL `AVG`.
   A required but missing plan makes the claim unverifiable.
4. Statistical warnings or incomplete checks make the claim unverifiable. They do
   not prove the reported number wrong. Passing diagnostics preserve numeric
   support and record the last applied tier as Tier 2.
5. Remaining `other`, comparison, and trend claims reach the independent judge.
   Simple numeric claims settled earlier skip it.

Formal significance claims abstain: these diagnostics do not supply hypothesis
tests, p-values, or confidence intervals. Subsequent checks cannot override earlier
contradictions or statistical gaps. `routed_claims_checked` records completion,
including mixed verdicts, and does not authorize actions.

## Statistical evidence plans

The caller supplies `SampleCheck`, `OutlierCheck`, or `ComparabilityCheck` through
`TierRouter.statistics_planner(claim, primary)`. Each contract names SQL and
explicit rules; comparisons also declare trusted period/population context.
`StatisticsRunner` uses the existing dataset allowlist, read-only analytics role,
timeout, and row limits. Successful and failed queries use role `statistical`.

Plans must match the claim's metric, grain, filters, units, periods, and population.
They are trusted server configuration, not model-generated evidence or inferred
aliases. The CLI has no general-purpose plan generator: means, comparisons, and
trends without a configured plan abstain. Custom callers can pass a planner to
`TierRouter`, then pass that router to `ClaimReviewer`. See
[the statistical guide](statistical.md) for rule contracts and limits.

The benchmark exercises configured plans, including a mean that drops from 101
to 1 after trimming its largest observation. This is controlled sensitivity data,
not a newly discovered business anomaly.

## Persistence

One final verdict remains stored per claim, alongside ordered routing traces.
Statistical queries, re-derived evidence, claims, verdicts, and traces save in one
transaction under the completed run's lock. An invalid reference anywhere in an
intermediate trace rolls back all new review evidence.

The migration adds a `statistical` query role and a default-empty JSON routing
column. existing review snapshots still load. Analytics retains no state-table access.
Extraction failure keeps the whole-narrative unverifiable fallback. Storage/schema
errors leave an unreviewed analysis. Retry mode additionally records verifier
queries as they finish, so an incomplete review can retain its evidence. See
[the retry guide](retries.md) for session-level failure and interruption behavior.

## Benchmark results

The report records every case and its evidence. Different
corpora are kept separate rather than pooled into one accuracy number:

| Corpus | Result | Added value |
| --- | --- | --- |
| 32 SQL references, 81 mutations | 68 answer-changing faults caught with clean-query fixtures | Later tiers add zero SQL catches because Tier 1 already settles them. |
| 12 statistical cases | Eight risky cases flagged; four safe controls unflagged | Tier 2 adds eight risk flags. |
| Eight scripted semantic cases | Two supports, two contradictions, four abstentions | Tier 3 resolves four earlier abstentions; causal cases make no judge calls. |

The SQL corpus retains zero alerts on 32 clean references. Including 13 equivalent
mutations as correct-outcome controls gives three alerts on 45 controls (6.67%),
Those alerts warn about removed requested filters even though the answers remain
unchanged. Model-free SQL checks still catch 54/68 faults; the 68/68 result
depends on known-correct re-derivation fixtures.

Statistical cases use existing rows and controlled SELECT expressions, with labels
checked after diagnostics rather than given to the checks. The benchmark requires no
increase in existing SQL control alerts, zero alerts on the new safe risk controls,
and zero false supports in scripted semantic controls. These small control sets
do not estimate production false-positive rates.

Judge responses are handwritten expected outputs through the real provider
adapter. They test isolation, schema validation, routing, policy and persistence.
They do not measure semantic reasoning accuracy or live prompt-injection resistance.
Live model reasoning quality has not been measured.
