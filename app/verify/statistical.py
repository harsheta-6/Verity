from datetime import UTC, timedelta
from decimal import Decimal, DecimalException, localcontext

import sqlglot
from sqlglot import exp

from app.models import CellReference, EvidenceReference, QueryRecord
from app.verify.compare import decimal_value
from app.verify.statistical_models import (
    OutlierGroup,
    OutlierRule,
    PeriodContext,
    PopulationComparison,
    SampleGroup,
    SampleSizeRule,
    StatisticalAssessment,
    StatisticalFinding,
)


def _finding(code, reason, queries, *, warning=False, cells=()):
    return StatisticalFinding(
        code=code,
        severity="warning" if warning else "info",
        reason=reason,
        evidence_refs=[EvidenceReference(query_id=query.id) for query in queries]
        + [EvidenceReference(query_id=queries[0].id, cell=cell) for cell in cells],
    )


def _assessment(check, queries, findings, *, complete=True, **details):
    decision = (
        "flagged"
        if any(finding.severity in ("warning", "error") for finding in findings)
        else "pass"
        if complete
        else "inconclusive"
    )
    return StatisticalAssessment(
        check=check,
        query_ids=tuple(query.id for query in queries),
        decision=decision,
        complete=complete,
        findings=findings,
        **details,
    )


def _unavailable(queries):
    if len({query.run_id for query in queries}) != 1:
        return "different_runs", "Statistical evidence must belong to the same run"
    for query in queries:
        if query.error:
            return "execution_error", "A statistical evidence query failed"
        if query.truncated:
            return (
                "truncated_evidence",
                "Capped observations cannot establish statistical robustness",
            )
        if not query.result_rows:
            return "empty_evidence", "No observations are available"
        try:
            trees = sqlglot.parse(query.sql, read="postgres")
            if len(trees) != 1 or not isinstance(trees[0], exp.Select):
                return "unknown_evidence_scope", "Evidence scope is not a single SELECT"
            if any(trees[0].find_all(exp.Limit, exp.Offset)):
                return (
                    "limited_evidence",
                    "SQL LIMIT/OFFSET may hide observations or population members",
                )
        except (sqlglot.errors.SqlglotError, ValueError, RecursionError):
            return "unknown_evidence_scope", "Evidence query scope could not be inspected"
    return None


def _valid_columns(query, columns):
    return all(column < len(query.result_columns) for column in columns)


def _key(values):
    return tuple((type(value).__name__, value) for value in values)


def check_sample_sizes(query: QueryRecord, rule: SampleSizeRule) -> StatisticalAssessment:
    queries, findings, groups = [query], [], []
    unavailable = _unavailable(queries)
    if unavailable is None and not _valid_columns(query, (rule.count_column, *rule.group_columns)):
        unavailable = "invalid_columns", "A declared count/group column does not exist"
    if unavailable:
        return _assessment(
            "sample_size",
            queries,
            [_finding(*unavailable, queries)],
            complete=False,
            sample_rule=rule,
        )
    seen, complete = set(), True
    for index, row in enumerate(query.result_rows):
        group = [row[column] for column in rule.group_columns]
        key = _key(group)
        cell = CellReference(row_index=index, column_index=rule.count_column)
        if key in seen:
            findings.append(
                _finding(
                    "duplicate_groups",
                    "Group counts are not uniquely aggregated",
                    queries,
                    cells=[cell],
                )
            )
            complete = False
            continue
        seen.add(key)
        count = decimal_value(row[rule.count_column])
        if (
            count is None
            or count < 0
            or count > 9_223_372_036_854_775_807
            or count != count.to_integral_value()
        ):
            findings.append(
                _finding(
                    "invalid_sample_count",
                    "Sample size is not a nonnegative PostgreSQL bigint count",
                    queries,
                    cells=[cell],
                )
            )
            complete = False
            continue
        small = count < rule.minimum
        groups.append(
            SampleGroup(group=group, row_index=index, count=int(count), below_minimum=small)
        )
        if small:
            findings.append(
                _finding(
                    "small_sample",
                    f"Group has {int(count)} observations; warning threshold is {rule.minimum}",
                    queries,
                    warning=True,
                    cells=[cell],
                )
            )
    return _assessment(
        "sample_size", queries, findings, complete=complete, sample_rule=rule, sample_groups=groups
    )


def _precision(values):
    span = max(value.adjusted() for value in values) - min(
        value.as_tuple().exponent for value in values
    )
    if span > 5000:
        raise ValueError("Numeric range is too wide")
    return max(80, span + 30)


def check_outlier_sensitivity(query: QueryRecord, rule: OutlierRule) -> StatisticalAssessment:
    queries, findings, summaries = [query], [], []
    unavailable = _unavailable(queries)
    if unavailable is None and not _valid_columns(query, (rule.value_column, *rule.group_columns)):
        unavailable = "invalid_columns", "A declared observation/group column does not exist"
    if unavailable:
        return _assessment(
            "outlier_sensitivity",
            queries,
            [_finding(*unavailable, queries)],
            complete=False,
            outlier_rule=rule,
        )
    grouped, labels = {}, {}
    for index, row in enumerate(query.result_rows):
        group = [row[column] for column in rule.group_columns]
        key = _key(group)
        labels[key] = group
        grouped.setdefault(key, []).append((index, decimal_value(row[rule.value_column])))
    complete = True
    for key, observations in grouped.items():
        if any(value is None for _, value in observations):
            findings.append(
                _finding(
                    "invalid_observation",
                    "A group contains NULL or nonnumeric observations",
                    queries,
                )
            )
            complete = False
            continue
        try:
            values = [value for _, value in observations]
            with localcontext() as context:
                context.prec = _precision(
                    values + ([rule.reference_value] if rule.reference_value is not None else [])
                )
                count = len(values)
                full_mean = sum(values, Decimal(0)) / count
                removed = count // 100
                if removed == 0:
                    summaries.append(
                        OutlierGroup(group=labels[key], count=count, full_mean=full_mean)
                    )
                    findings.append(
                        _finding(
                            "insufficient_for_trim",
                            "At least 100 observations are needed to remove 1%",
                            queries,
                        )
                    )
                    complete = False
                    continue
                ordered = sorted(observations, key=lambda item: (item[1], item[0]))
                trimmed_mean = sum((value for _, value in ordered[:-removed]), Decimal(0)) / (
                    count - removed
                )
                change = abs(trimmed_mean - full_mean)
                relative = change / abs(full_mean) if full_mean != 0 else None
                crossed = None
                if rule.reference_value is not None:
                    crossed = (full_mean > rule.reference_value) - (
                        full_mean < rule.reference_value
                    ) != (
                        (trimmed_mean > rule.reference_value)
                        - (trimmed_mean < rule.reference_value)
                    )
                summaries.append(
                    OutlierGroup(
                        group=labels[key],
                        count=count,
                        full_mean=full_mean,
                        trimmed_mean=trimmed_mean,
                        removed_rows=[index for index, _ in ordered[-removed:]],
                        relative_change=relative,
                        reference_crossed=crossed,
                    )
                )
                if crossed:
                    findings.append(
                        _finding(
                            "outlier_reference_crossed",
                            "Removing the largest 1% changes the mean's relation "
                            "to the declared reference",
                            queries,
                            warning=True,
                        )
                    )
                if (relative is not None and relative >= rule.relative_change_threshold) or (
                    full_mean == 0 and change != 0
                ):
                    findings.append(
                        _finding(
                            "outlier_mean_shift",
                            "Removing the largest 1% materially changes the mean",
                            queries,
                            warning=True,
                        )
                    )
        except (DecimalException, ValueError, OverflowError):
            findings.append(
                _finding(
                    "numeric_range_unavailable",
                    "Observation precision/range could not be evaluated safely",
                    queries,
                )
            )
            complete = False
    return _assessment(
        "outlier_sensitivity",
        queries,
        findings,
        complete=complete,
        outlier_rule=rule,
        outlier_groups=summaries,
    )


def _microseconds(delta: timedelta):
    return ((delta.days * 86400 + delta.seconds) * 1000000) + delta.microseconds


def _population(query, columns):
    members = set()
    for row in query.result_rows:
        values = [row[column] for column in columns]
        if any(
            type(value) not in (str, int) or (isinstance(value, str) and not value.strip())
            for value in values
        ):
            return None
        members.add(_key(values))
    return members


def check_comparability(
    left: QueryRecord,
    right: QueryRecord,
    left_period: PeriodContext,
    right_period: PeriodContext,
) -> StatisticalAssessment:
    queries, findings = [left, right], []
    periods = (left_period, right_period)
    unavailable = _unavailable(queries)
    if unavailable is None and left.id == right.id:
        unavailable = "same_evidence", "Compared periods require separate evidence queries"
    if unavailable is None and any(
        not _valid_columns(query, period.population_columns)
        for query, period in zip(queries, periods, strict=True)
    ):
        unavailable = "invalid_columns", "A declared population column does not exist"
    if unavailable:
        return _assessment(
            "comparability",
            queries,
            [_finding(*unavailable, queries)],
            complete=False,
            period_contexts=periods,
        )
    durations = [
        _microseconds(period.end.astimezone(UTC) - period.start.astimezone(UTC))
        for period in periods
    ]
    if durations[0] != durations[1]:
        findings.append(
            _finding(
                "unequal_period_lengths",
                "Compared windows have different elapsed durations",
                queries,
                warning=True,
            )
        )
    if left_period.population_definition != right_period.population_definition:
        findings.append(
            _finding(
                "different_population_definitions",
                "Population definitions differ across periods",
                queries,
                warning=True,
            )
        )
    if len(left_period.population_columns) != len(right_period.population_columns):
        findings.append(
            _finding(
                "different_population_keys",
                "Population identifier shapes differ across periods",
                queries,
                warning=True,
            )
        )
    if left_period.metric_unit != right_period.metric_unit:
        findings.append(
            _finding(
                "different_metric_units",
                "Compared metrics have different declared units",
                queries,
                warning=True,
            )
        )
    populations = [
        _population(query, period.population_columns)
        for query, period in zip(queries, periods, strict=True)
    ]
    population = PopulationComparison(
        left_duration_microseconds=durations[0], right_duration_microseconds=durations[1]
    )
    complete = all(members is not None for members in populations)
    if complete:
        a, b = populations
        population.left_members, population.right_members = len(a), len(b)
        population.common_members = len(a & b)
        population.left_only_members, population.right_only_members = len(a - b), len(b - a)
        if a != b:
            findings.append(
                _finding(
                    "different_population_members",
                    "Compared periods contain different population members",
                    queries,
                    warning=True,
                )
            )
    else:
        findings.append(
            _finding(
                "missing_population_identity",
                "Population identifiers must be nonblank strings or integers",
                queries,
            )
        )
    return _assessment(
        "comparability",
        queries,
        findings,
        complete=complete,
        period_contexts=periods,
        population=population,
    )
