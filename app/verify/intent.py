"""Checks of explicit question requirements, without reference SQL or answers."""

import re
from datetime import UTC, datetime

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from app.schema import SchemaDescription
from app.verify.models import Finding


def check_question_contract(question: str, sql: str, schema: SchemaDescription) -> list[Finding]:
    findings = []
    try:
        tree = normalize_identifiers(sqlglot.parse_one(sql, read="postgres"), dialect="postgres")
    except (SqlglotError, ValueError, RecursionError):
        return findings
    table_names = {table.name.lower() for table in tree.find_all(exp.Table)}
    if "orders" not in table_names or schema.dataset != "synthetic_ecommerce":
        return findings
    completed = re.search(r"\bcompleted\b", question, re.I)
    negated = re.search(
        r"\b(?:not\s+(?:yet\s+)?|non[- ]|excluding\s+|except\s+)completed\b", question, re.I
    )
    other_status = re.search(r"\bpending\b|\bcancelled\b|\ball-status\b", question, re.I)
    if completed and not negated and not other_status:
        has_status = False
        for comparison in tree.find_all(exp.EQ):
            a, b = comparison.this, comparison.expression
            for column, literal in ((a, b), (b, a)):
                if (
                    isinstance(column, exp.Column)
                    and column.name.lower() == "status"
                    and isinstance(literal, exp.Literal)
                    and literal.this == "completed"
                ):
                    has_status = True
        if not has_status:
            findings.append(
                Finding(
                    code="question_status_filter",
                    severity="warning",
                    reason="Question requests completed orders but no completed-status "
                    "predicate is present",
                )
            )
    if (
        re.search(r"\bdistinct\b", question, re.I)
        and re.search(r"\bcustomers?\b", question, re.I)
        and not re.search(r"\b(?:not\s+|non-)distinct\b", question, re.I)
    ):
        for count in tree.find_all(exp.Count):
            if isinstance(count.this, exp.Column) and count.this.name.lower() == "customer_id":
                findings.append(
                    Finding(
                        code="question_customer_grain",
                        severity="warning",
                        reason="Question requests distinct customers but counts repeated "
                        "order customer keys",
                    )
                )
                break
    months = set(re.findall(r"\b(\d{4})-(0[1-9]|1[0-2])(?!-\d{2})\b", question))
    comparison_question = re.search(
        r"\bcompare\b|\bversus\b|\bprevious month\b|\bprior month\b", question, re.I
    )
    if (
        len(months) != 1
        or comparison_question
        or not re.search(r"\bmonths?\b|\bmonthly\b", question, re.I)
    ):
        return findings
    year, month = map(int, next(iter(months)))
    if not 1 <= year <= 9998:
        return findings
    start = datetime(year, month, 1, tzinfo=UTC)
    end = datetime(year + int(month == 12), month % 12 + 1, 1, tzinfo=UTC)
    timestamp_names = {
        column.name
        for table in schema.tables
        for column in table.columns
        if "timestamp" in column.data_type
    }
    bounds = {}
    for comparison in tree.walk():
        if not isinstance(comparison, (exp.GTE, exp.LT)) or not isinstance(
            comparison.this, exp.Column
        ):
            continue
        column, value = comparison.this, comparison.expression
        if column.name not in timestamp_names:
            continue
        if isinstance(value, exp.Cast):
            value = value.this
        if not isinstance(value, exp.Literal) or not value.is_string:
            continue
        try:
            actual = datetime.fromisoformat(value.this.replace("Z", "+00:00"))
            actual = actual.replace(tzinfo=UTC) if actual.tzinfo is None else actual.astimezone(UTC)
        except ValueError:
            continue
        kind = "start" if isinstance(comparison, exp.GTE) else "end"
        bounds.setdefault((column.table, column.name), {})[kind] = actual
    if not bounds:
        findings.append(
            Finding(
                code="question_period_missing",
                severity="warning",
                reason="Question names a calendar month but no explicit timestamp "
                "window is present",
            )
        )
    elif any(
        window.get("start") != start or window.get("end") != end for window in bounds.values()
    ):
        findings.append(
            Finding(
                code="question_period_mismatch",
                severity="warning",
                reason="Timestamp bounds do not match the explicitly named calendar month",
            )
        )
    return findings
