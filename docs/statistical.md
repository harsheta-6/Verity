# Statistical checks

Phase 5, Step 1 provides three reusable, model-free checks. Each returns a typed
`StatisticalAssessment` with tier `2`, query IDs, evidence references, findings,
and computed summaries. Decisions are `pass`, `flagged`, or `inconclusive`, scoped
to `statistical_risk_only`. A pass means that the requested diagnostic found no
warning; it does not verify a narrative or establish statistical significance.

The [Phase 5 router](verification.md) runs these checks from trusted evidence plans
when needed. They can also be called directly. Statistical diagnostics alone do
not establish a claim's meaning or override a mechanical contradiction.

## Sample sizes

`check_sample_sizes(query, SampleSizeRule(...))` reads an explicitly declared count
column and optional group columns. It warns below the configured minimum, which
defaults to 30. This is a review policy, not a power calculation or a guarantee
that larger samples are adequate. Counts must be nonnegative PostgreSQL bigint
integers. Zero warns; exactly the minimum passes this diagnostic.

The number of returned result rows is never substituted for a group count.
Duplicate group rows, unavailable columns, NULLs, booleans, fractional counts,
and nonnumeric values make the affected check incomplete. The caller must select
the appropriate observation grain, such as distinct customers rather than orders.

## Outlier sensitivity

`check_outlier_sensitivity(query, OutlierRule(...))` needs complete, unaggregated
numeric observations and optional group columns. Within each group it sorts
observations and removes the largest `floor(n / 100)` values, using row position
to break ties. It recomputes the mean with Decimal arithmetic, preserving the
original query and rows. The report includes the observation count, removed row
indices, both means, relative change, and optional reference crossing.

This is an upper-tail diagnostic: it removes the largest numeric values, including
the least negative values in a negative series. It does not trim both tails or
remove the largest absolute deviations. The floor convention is consistent with
[SciPy's documented fractional trimming rule](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.trim_mean.html);
the actual fraction removed can be less than 1%. No SciPy dependency is required.

Two warnings are available:

- `outlier_mean_shift`: `abs(trimmed_mean - full_mean) / abs(full_mean)` meets the
  configured threshold, default `0.10`. A zero full mean changing to a nonzero
  value also warns; its relative change remains null.
- `outlier_reference_crossed`: the mean changes its relation (below, equal, above)
  to an explicit `reference_value`. For example, 99 observations of 1 and one of
  10,001 have mean 101; trimming the largest observation gives mean 1, reversing
  the comparison with a declared reference of 50.

No reference is inferred from a claim. Without one, only numerical sensitivity is
checked. Fewer than 100 observations cannot support this 1% diagnostic and produce
an inconclusive group. NULL, nonnumeric, boolean, or nonfinite observations are
not silently discarded. Excessive numeric precision/range also abstains.

Sensitivity is a warning about dependence on extreme observations; it does not
show that those observations are erroneous or authorize removing them from the
analysis. [NIST's outlier guidance](https://www.itl.nist.gov/div898/handbook/eda/section3/eda35h.htm)
discusses the need to account for outliers when choosing an analysis method.

## Period and population comparability

`check_comparability(left, right, left_period, right_period)` compares two query
records from the same run. Each `PeriodContext` declares an aware start/exclusive
end, population identifier columns, a population definition, and a metric unit.
The caller supplies these trusted contracts; this step does not infer or prove
SQL filter semantics, metric meaning, or population eligibility from model text.

Checks warn for unequal elapsed durations, different population definitions,
different identifier shapes, different units, or different observed members.
Durations are compared exactly in UTC microseconds. May and June have different
elapsed lengths and therefore warn; no automatic rate normalization is applied.
Timezone offsets are respected, including a 47-hour window across a clock change.

Population equality uses complete distinct identifier sets, including composite
keys. Equal counts do not imply equal members. Duplicate observations and result
ordering do not alter membership. String/integer types and leading zeroes are
preserved. NULL, blank, boolean, or floating-point identifiers abstain. The summary
records each population's size, the intersection, and counts unique to each side.
Population equality does not prove representativeness or eliminate confounding.

## Evidence and completeness

Failed, empty, or executor-capped query results cannot pass any check. Explicit SQL
`LIMIT` or `OFFSET`, including inside subqueries, also causes abstention because
they may hide observations or members even when the executor's cap was not hit.
Results describe the caller's declared query scope; this cannot prove that an
arbitrary SQL filter selected the intended full source population.

`complete=false` marks missing or unusable evidence. If a usable part already raises
a warning, the decision remains `flagged` while preserving that incomplete status.
Otherwise incomplete checks are `inconclusive`. All findings retain query evidence;
count warnings also cite their exact result cell. Causal claims receive no support
from these diagnostics.

## Review locally

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_statistical.py -q
.\.venv\Scripts\python.exe -m bench.local_postgres start
.\.venv\Scripts\python.exe -m pytest tests/test_statistical_postgres.py --postgres -q
```

For an explicit sample-size check against the configured database:

```python
from uuid import uuid4

from app.config import Settings
from app.datasets import get_dataset
from app.sandbox.executor import SandboxedExecutor
from app.verify.statistical import check_sample_sizes
from app.verify.statistical_models import SampleSizeRule

executor = SandboxedExecutor(Settings().analytics_database_url)
query = executor.execute(
    "SELECT category, COUNT(*) AS n FROM products GROUP BY category",
    get_dataset("synthetic_ecommerce"),
    uuid4(),
)
assessment = check_sample_sizes(query, SampleSizeRule(count_column=1, group_columns=(0,)))
print(assessment.model_dump_json(indent=2))
```

Validation includes planted mean sensitivity and stable controls, small groups,
precision, zero means, missing data, evidence caps, population turnover, and timezone
boundaries. PostgreSQL integration independently computes the full/trimmed May
order-value means with window functions, checks real group counts and customer
membership changes, and confirms that capped public observations abstain. No model
calls, source-data changes, or new dependencies are involved.
