"""Result-shape checks and explicit metric bounds, without guessing units."""

from app.models import QueryRecord
from app.verify.compare import decimal_value
from app.verify.models import Finding, ResultRule


def check_result(query: QueryRecord, rules: tuple[ResultRule, ...] = ()) -> list[Finding]:
    findings = []
    if query.error:
        return [Finding(code="execution_error", severity="error", reason="Query execution failed")]
    if query.truncated:
        findings.append(
            Finding(
                code="truncated_result",
                severity="warning",
                reason="Only a capped subset of the result is available",
            )
        )
    if not query.result_rows:
        findings.append(
            Finding(code="empty_result", severity="warning", reason="Query returned no rows")
        )
    elif all(value is None for row in query.result_rows for value in row):
        findings.append(
            Finding(code="null_result", severity="warning", reason="All result cells are NULL")
        )
    for rule in rules:
        if rule.column >= len(query.result_columns):
            findings.append(
                Finding(
                    code="invalid_result_contract",
                    severity="error",
                    reason="A declared metric column does not exist",
                )
            )
            continue
        for row in query.result_rows:
            value = row[rule.column]
            if value is None:
                findings.append(
                    Finding(
                        code="null_metric",
                        severity="warning",
                        reason="A declared numeric metric is NULL",
                    )
                )
                continue
            number = decimal_value(value)
            if number is None:
                findings.append(
                    Finding(
                        code="nonnumeric_metric",
                        severity="error",
                        reason="A declared numeric metric is not a finite number",
                    )
                )
                continue
            if rule.kind == "count" and (number < 0 or number != number.to_integral_value()):
                findings.append(
                    Finding(
                        code="invalid_count",
                        severity="error",
                        reason="A count is negative or fractional",
                    )
                )
            elif rule.kind == "percent" and not 0 <= number <= 100:
                findings.append(
                    Finding(
                        code="invalid_percent",
                        severity="error",
                        reason="A percentage is outside zero to one hundred",
                    )
                )
            elif rule.nonnegative and number < 0:
                findings.append(
                    Finding(
                        code="negative_metric",
                        severity="error",
                        reason="A declared nonnegative metric is negative",
                    )
                )
            if rule.upper_bound is not None and number > rule.upper_bound:
                findings.append(
                    Finding(
                        code="above_population",
                        severity="error",
                        reason="A metric exceeds its explicit population bound",
                    )
                )
    return list({(finding.code, finding.reason): finding for finding in findings}.values())
