# Claim extraction and the ledger

Phase 4 adds optional mechanical claim reviews to completed analyses. Every
extracted claim receives one verdict and retains its narrative span and query
references. Statistical and semantic checks are available through the optional
[Phase 5 router](verification.md), [verified retries](retries.md), and the separate
[action gate](actions.md).
`supported` in the mechanical workflow means that numeric bindings passed its
checks; it does not establish the full meaning of an arbitrary sentence.

## Review locally

Start the existing database, then run from the repository root:

```powershell
.\.venv\Scripts\python.exe -m bench.local_postgres start
.\.venv\Scripts\python.exe -m app analyze --fixture-case claim_ledger_demo --claims
.\.venv\Scripts\python.exe -m app show-run REPLACE_WITH_RUN_UUID
.\.venv\Scripts\python.exe -m bench.check_phase4 --output docs/phase4-validation.json
```

The demo uses scripted HTTP model responses and actual PostgreSQL queries. It
deliberately includes an incorrect June amount and an unsupported causal claim:

| Claim | Verdict | Reason |
| --- | --- | --- |
| West revenue was 2,400,000 cents in May 2025. | supported | Matches the cited May cell and passing query checks. |
| West revenue was 1,900,000 cents in June 2025. | contradicted | The June cell is 1,800,000 cents. |
| The drop was caused by pricing. | unverifiable | SQL cannot establish causality. |

The output contains primary and re-derived queries, exact executed SQL, stored
rows, claims, and verdict evidence references. References use query UUIDs and
zero-based row/column indices. A supported verdict cites its numeric cells and
the re-derived query. `show-run` reloads the same saved data.

Existing Phase 2 fixture commands remain available without `--claims`. The claim
fixture is `claim_ledger_demo`; other scripted analyst fixtures do not have claim
annotations. A live integration path is implemented as
`python -m app analyze --question "..." --dataset synthetic_ecommerce --claims`,
using locally configured provider credentials. Live calls and extraction quality
remain untested by the user's choice. No model key is required for fixture review.

## Extraction contract

The extractor receives the narrative, SQL, column names, and the first 50 stored
result rows. Narratives are limited to 12,000 characters and evidence previews
to 200 KB. Its structured response contains at most 100 claims of type `numeric`,
`comparison`, `trend`, `causal`, or `other`.

Each claim copies a verbatim substring with a half-open Python character span
`[start, end)`. Every narrative word must be covered. Spans may overlap to preserve
context when splitting a compound sentence. Changed text, omitted clauses,
out-of-bounds spans, and references outside the evidence preview fail extraction.
Run IDs, query IDs, and claim IDs are bound by the application, rather than chosen
by the model. Numeric spans are relative to their claim; optional label spans
bind entity or period text to result cells.

Coverage guarantees that text is retained; it cannot prove that a live model split
every sentence atomically or classified its meaning correctly. Causal types and
common causal wording always abstain, including when a fixture misclassifies the
wording as numeric. General semantic checks remain Phase 5 work.

## Numeric checks

The matcher audits every recognized numeric mention against its explicit binding.
It recognizes decimal numbers, comma grouping, signs, currency symbols, percentages,
thousand/million/billion suffixes, and number words zero through twenty. ISO date
labels and full month/year labels are context rather than amounts.

Supported operations are a single cell, new minus old, percentage change from old
to new, and numerator divided by denominator times 100. Decimal arithmetic preserves
source precision. Displayed decimal precision uses half-up rounding; counts remain
exact even if extraction labels them as generic numbers. USD cents can be converted
to dollars. EUR, USD, percentages, and percentage points remain distinct.

Units come from a conservative SQL-expression inspection, not the model's assertion
alone. It recognizes the dataset's money/count columns, counts, numeric literals,
selected aggregates and arithmetic, and explicit percentage expressions. Unknown
expression lineage abstains. CTE output aliases, complex conditional expressions,
currency conversions, and arbitrary business metrics are not fully resolved.

Changes need distinct observations with ISO calendar labels in increasing order.
Zero baselines and denominators abstain. Direction words are checked against the
actual change. Explicit region names and month labels must be established by cited
rows or simple query filters; a scalar monthly window must use matching UTC start
and exclusive end bounds. A claim spanning several periods may require splitting
into smaller claims to bind each amount unambiguously. This is deliberately
conservative and does not prove arbitrary SQL predicate semantics.

Failed/truncated queries, NULLs, nonnumeric cells, missing or duplicate numeric
bindings, incompatible units, missing context, and absent or flagged Tier 1
assessments cannot support a numeric claim. Equal values elsewhere in the result
cannot replace an incorrect citation. Recommendations and causal statements remain
unverifiable. Confidence is a deterministic check score, not a probability.

## Persistence and failure behavior

The state writer creates three private tables: `verity.claim_reviews`,
`verity.claims`, and `verity.verdicts`. A snapshot stores the narrative SHA-256,
fixture/live mode, Tier 1 assessment, ordered claims, and one verdict per claim.
Re-derived query evidence and the review are saved in one transaction. Existing
Phase 2 analyses and ordinary query transitions remain compatible.

Saving locks the completed run, checks the narrative hash and provider mode,
revalidates coverage, identities and cell bounds, rejects cross-run evidence, and
enforces complete verdict coverage. Invalid snapshots roll back all new review
records, including the re-derived query. Reads lock the run while assembling the
snapshot. The analytics login cannot read or write these tables.

`ClaimReviewer.review(run_id)` returns an existing review unchanged on subsequent
calls. Direct attempts to replace a saved snapshot are rejected. Concurrent first
reviews may race; one saves and the other receives a storage error rather than
overwriting it. `Ledger.get_review(run_id)` reloads the typed snapshot, including
its query assessment, for later verification phases.

If extraction is unavailable or violates its contract, the complete narrative is
saved as one fallback `other` claim with an `unverifiable` verdict. The run keeps
its completed analysis and receives `verification_status=claim_checks_failed`
plus a sanitized review error. No omitted causal sentence silently disappears.
Database/schema errors and cancellation before saving leave the analysis unreviewed;
a caller can retry. Cancellation during the transaction may leave an intact saved
snapshot, so reload before retrying. No partial review is exposed.

A successful mechanical review sets `verification_status=mechanical_claims_checked`,
even when some claims are contradicted or unverifiable. This status records review
completion, not overall approval. The CLI returns nonzero for extraction failures;
mixed verdicts remain a successfully completed review. The separate
[action gate](actions.md) checks eligibility before any simulated release.

## Acceptance evidence and limits

[The acceptance report](phase4-validation.json) records 20 handwritten paragraphs
with 21 expected claims. Scripted extraction responses match their annotated text,
types, spans and bindings. The matcher produces 11 supported, three contradicted,
and seven unverifiable verdicts from hand-authored result fixtures. Those cases
assume a passing query assessment to isolate the matcher; their SQL is not executed.

Separate full runs execute both SQL attempts against real PostgreSQL, persist and
reload all three verdict styles, prove repeated-review behavior, and exercise
omission failure. Integration tests also verify rollback, stale narratives, mode
separation, invalid snapshots, provider failure, and analytics-role isolation.

These checks measure extraction contracts and numeric logic. Scripted expected
responses cannot measure live extraction accuracy or establish prompt reliability.
Live-model validation and prompt-quality iteration remain explicitly deferred.
The report labels both the model mode and that limitation.
