# Phase 3: Tier 1 verification and mutation benchmark

Phase 3 adds query-level risk linting, result sanity checks, a clean-context
re-derivation agent, and result comparison. It also provides a reproducible
PostgreSQL benchmark with 32 reference questions and independently stated answers.
Claim extraction, claim verdicts, and verification-driven retries are later phases.

## Run the benchmark

With the Phase 1 database running:

```powershell
.\.venv\Scripts\python.exe -m bench.run
.\.venv\Scripts\python.exe -m pytest --postgres -q
```

The benchmark writes [tier1-benchmark.json](tier1-benchmark.json), including every
question, expected result, candidate SQL/result, clean re-derivation query/result,
finding, decision, and component metric. It uses the restricted analytics login
and the existing sandbox. It does not write benchmark cases into application run
history or modify either dataset. The JSON artifact is the benchmark record.

## Measured results

The final run executed **113 cases**: 32 clean references and 81 mutations.
Of the mutations, 68 changed the answer and 13 returned the same answer. Only
answer-changing mutations enter the faulty-case catch-rate denominator.

| Component | Faults caught / 68 | Catch rate | Alerts on 32 clean references |
| --- | ---: | ---: | ---: |
| Schema-aware SQL lint | 18 | 26.47% | 0 |
| Result sanity | 5 | 7.35% | 0 |
| Question contracts | 35 | 51.47% | 0 |
| Lint plus sanity | 22 | 32.35% | 0 |
| All model-free checks | 54 | **79.41%** | 0 |
| Comparison with clean query fixtures | 68 | 100% | 0 |
| Combined Tier 1 with those fixtures | 68 | 100% | 0 |

These components overlap. Question contracts add 32 catches over lint plus sanity;
fixture-assisted comparison adds another 14 over all model-free checks.

**Correct-outcome controls are reported separately as well.** Three of the 13
unchanged-result mutations raise a question-contract warning: they drop the
requested completed-order filter, but distinct customer counts happen to remain
the same. Counting these alongside the 32 clean references gives **3 alerts / 45
correct-outcome controls (6.67%)** for model-free and combined Tier 1 checks.
The report exposes both definitions through `metrics` and
`metrics_with_equivalent_controls`; no unchanged-result mutation is counted as
a caught wrong answer. Zero alerts on the clean references is a finite-sample
observation, not a guarantee of a zero production false-positive rate.

### Contribution by mutation family

| Mutation | Answer-changing cases | Model-free catches | With clean-query comparison |
| --- | ---: | ---: | ---: |
| Drop a filter | 23 | 18 | 23 |
| LEFT to INNER join | 3 | 0 | 3 |
| Introduce fan-out | 18 | 18 | 18 |
| Shift a date boundary | 16 | 14 | 16 |
| Remove DISTINCT | 5 | 4 | 5 |
| Change a denominator | 3 | 0 | 3 |

The remaining static misses include plausible percentages with wrong denominators,
cohort population mistakes, some shifted windows, and filters whose meaning
requires more context. These are visible misses, not silently treated as passes
by a later model. Comparison catches them here because its reference queries are
known-correct fixtures.

## What the model-assisted number means

Live model validation remains deferred by the user's instruction. The benchmark's
second provider returns a prewritten query fixture selected for the question.
It does not generate SQL with an LLM. Primary revenue queries use order totals;
clean re-derivations independently aggregate item values. Other reference pairs
use different formulations such as DISTINCT versus EXISTS and count versus sum.
Every primary and clean query must first match independently stated ground truth.

The **100% fixture-assisted result tests the comparison pipeline against this
corpus**. It does not establish that a real second model will choose the right
grain or catch these errors. A unit test deliberately shows that two identical
wrong results can agree and pass mechanical checks. That shared-error failure
mode remains an open live-model evaluation task.

The corpus covers monthly/regional money, distinct populations, pricing errors,
refunds, cohort percentages, public-data counts and two labelled grouped results.
Several questions share templates and all use these two fixed datasets. Their
results do not estimate general text-to-SQL quality on arbitrary databases.

## Checks and data contracts

`app/verify/lint.py` inspects SELECT scopes and actual schema keys. It flags
one-to-many multiplication of one-side SUM/AVG values, counting duplicated
entity keys without DISTINCT, incomplete/inclusive timestamp windows, and
unprotected aggregates over nullable columns. Duplicate-insensitive aggregates,
distinct entity counts, child-grain sums, explicit null policy, and pre-aggregated
derived sources have safe controls in the tests. Derived-table lineage is not a
complete cardinality proof; unknown structures can still hide risk.

`app/verify/intent.py` checks narrowly explicit requirements without receiving
reference SQL or answers: completed-only wording, distinct customer keys, and a
single named ISO calendar month. Negated/all-status questions and comparisons
are handled conservatively. It is a heuristic English contract checker, not a
general natural-language interpreter. Its additional value and alerts are
reported separately, making the tuning contribution inspectable.

`app/verify/sanity.py` always checks execution failures, empty/all-null and capped
results. Optional `ResultRule` contracts declare count/percentage/nonnegative
semantics and population upper bounds. Units are not guessed from aliases:
negative euro balances remain valid numbers. Benchmark population bounds come
from separate actual table-count queries, not from the expected answer.

`app/agents/rederive.py` accepts only the question, dataset, schema and run ID.
The provider request contains just `question` and `schema`, with no primary SQL,
answer, result, candidate mutation or verdict. Its SQL runs through the same
sandbox and is recorded with role `rederived`. Provider failure produces an
inconclusive comparison rather than a pass.

`app/verify/compare.py` compares the entire available result, preserving duplicate
multiplicity. Declared numeric columns use Decimal arithmetic, explicit absolute
and relative tolerances, and exact comparison for counts. Other cells retain
their type and string spelling, so `"001"` is not silently changed into a label
`"1"`. Alias names do not align semantics; column positions and numeric roles
are an explicit caller contract. Ordered comparisons are optional. Unordered
matching uses augmenting paths so near-tolerance duplicates cannot fool a greedy
match. Errors, truncation, empty results, and invalid numeric contracts abstain.

`Tier1Verifier` returns a `Tier1Result` containing the rederived query and a
`Tier1Assessment`: `pass`, `flagged`, or `inconclusive`. Warnings cause review;
they do not prove a claim contradicted. Every assessment is explicitly scoped
to `query_checks_only`. Matching queries do not verify narrative claims.

The Phase 2 `analyze` command remains an unverified drafting workflow. This phase
exposes the reusable verifier and benchmark; claim-level ledger integration is
Phase 4. It does not change completed analyses into verified reports or authorize
actions.

## Benchmark integrity and regression checks

`bench/references.py` supplies all 32 questions and ground truth. It never labels
a baseline correct merely because SQL executed. `bench/mutations.py` transforms
AST nodes for all six families. Generated SQL must pass the executor policy and
execute successfully; errors or truncation abort the benchmark instead of
inflating its catch rate. SQL changes with unchanged results are explicitly
retained as equivalent mutations.

The denominator mutator wraps the changed denominator in parentheses, with both
AST and real-PostgreSQL regression tests proving that `100/4` becomes `100/(4*2)`.
This avoids a serialization-precedence mistake that would double the result.

`bench/run.py` uses each question's clean derivation once and reuses its result
across mutations on the fixed dataset. Re-derivation never receives a candidate.
The report contains overall/component metrics, Tier 1 contribution, metrics per
mutation family, neutral-outcome alerts, and every underlying case. Controls for
each mutation family are its eligible clean references; neutral-outcome counts
are also exposed globally. No paid model calls are made.

Relevant implementation references: [SQLGlot](https://sqlglot.com/sqlglot.html)
and [PostgreSQL aggregate/NULL semantics](https://www.postgresql.org/docs/current/functions-aggregate.html).
