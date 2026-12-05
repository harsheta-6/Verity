import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, DecimalException, localcontext

import sqlglot
from sqlglot import exp

from app.claims.text import CAUSAL, MONTH_PATTERN, MONTHS, mentions
from app.models import Claim, EvidenceReference, QueryRecord, Verdict
from app.verify.compare import decimal_value
from app.verify.models import Tier1Assessment

REGIONS = {"North", "South", "East", "West"}


def _unit(node, dataset):
    if isinstance(node, exp.Alias):
        return _unit(node.this, dataset)
    if isinstance(
        node,
        (exp.Paren, exp.Neg, exp.Round, exp.Cast, exp.Filter, exp.Sum, exp.Avg, exp.Min, exp.Max),
    ):
        return _unit(node.this, dataset)
    if isinstance(node, exp.Count):
        return "count"
    if isinstance(node, exp.Case):
        branches = [item.args.get("true") for item in node.args.get("ifs", [])]
        branches.append(node.args.get("default"))
        units = {_unit(branch, dataset) for branch in branches}
        return units.pop() if len(units) == 1 and None not in units else None
    if isinstance(node, exp.Coalesce):
        unit = _unit(node.this, dataset)
        return unit if all(_unit(item, dataset) == unit for item in node.expressions) else None
    if isinstance(node, exp.Column):
        if node.name.endswith("_cents") and dataset == "synthetic_ecommerce":
            return "usd_cents"
        if node.name == "balance_eur":
            return "eur"
        if node.name == "quantity":
            return "count"
        return None
    if isinstance(node, exp.Literal) and not node.is_string:
        return "number"
    if isinstance(node, (exp.Add, exp.Sub)):
        a, b = _unit(node.this, dataset), _unit(node.expression, dataset)
        return a if a == b else None
    if isinstance(node, exp.Mul):
        a, b = _unit(node.this, dataset), _unit(node.expression, dataset)
        return b if a in ("number", "count") else a if b in ("number", "count") else None
    if isinstance(node, exp.Div):
        numerator = node.this
        while isinstance(numerator, exp.Paren):
            numerator = numerator.this
        if not isinstance(numerator, exp.Mul):
            return None
        a = None
        for scalar, operand in (
            (numerator.this, numerator.expression),
            (numerator.expression, numerator.this),
        ):
            if (
                isinstance(scalar, exp.Literal)
                and not scalar.is_string
                and (decimal_value(scalar.this) == 100)
            ):
                a = _unit(operand, dataset)
        b = _unit(node.expression, dataset)
        if isinstance(node.expression, exp.Nullif):
            b = _unit(node.expression.this, dataset)
        if a == b and a is not None:
            return "percent"
        return None
    return None


def column_units(query: QueryRecord, dataset: str) -> list[str | None]:
    try:
        root = sqlglot.parse_one(query.sql, read="postgres")
        return [_unit(expression, dataset) for expression in root.expressions]
    except (ValueError, sqlglot.errors.SqlglotError):
        return [None] * len(query.result_columns)


def _cell(query, reference):
    if reference.row_index >= len(query.result_rows) or reference.column_index >= len(
        query.result_columns
    ):
        raise ValueError("A cited cell is unavailable")
    return query.result_rows[reference.row_index][reference.column_index]


def _periods(query, cells):
    return {
        str(value)
        for cell in cells
        for value in query.result_rows[cell.row_index]
        if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?", value)
    }


def _chronological(query, cells):
    if len(cells) != 2 or cells[0] == cells[1]:
        return False
    old, new = [_periods(query, [cell]) for cell in cells]
    return len(old) == len(new) == 1 and next(iter(old)) < next(iter(new))


def _context_error(claim, query, cells):
    try:
        tree = sqlglot.parse_one(query.sql, read="postgres")
    except sqlglot.errors.SqlglotError:
        return "Query context could not be inspected"
    rows = [query.result_rows[cell.row_index] for cell in cells]
    aliases = {table.alias_or_name for table in tree.find_all(exp.Table) if table.name == "regions"}
    where = tree.args.get("where")

    def conjuncts(node):
        if isinstance(node, (exp.Paren, exp.Where)):
            return conjuncts(node.this)
        if isinstance(node, exp.And):
            return [*conjuncts(node.this), *conjuncts(node.expression)]
        return [node]

    conditions = conjuncts(where) if where is not None else []
    filtered = set()
    for eq in conditions:
        if (
            isinstance(eq, exp.EQ)
            and isinstance(eq.this, exp.Column)
            and eq.this.name == "name"
            and eq.this.table in aliases
            and isinstance(eq.expression, exp.Literal)
        ):
            filtered.add(eq.expression.this)
    for region in REGIONS:
        if re.search(rf"\b{region}\b", claim.text, re.I):
            if not any(region in row for row in rows) and filtered != {region}:
                return "The cited rows/query do not establish the claimed region"
    months = []
    for match in re.finditer(r"\b(" + MONTH_PATTERN + r")(?:\s+(\d{4}))?\b", claim.text, re.I):
        month = next(
            index for index, name in enumerate(MONTHS, 1) if name.lower() == match[1].lower()
        )
        months.append((match[2], f"{month:02d}"))
    for match in re.finditer(r"\b(\d{4})-(\d{2})\b", claim.text):
        months.append((match[1], match[2]))
    available = _periods(query, cells)
    # A scalar monthly aggregate may have no period label in its result.
    starts, ends = [], []
    for node in conditions:
        if (
            isinstance(node, (exp.GTE, exp.LT))
            and isinstance(node.this, exp.Column)
            and node.this.name == "ordered_at"
        ):
            literal = node.expression
            if isinstance(literal, exp.Literal) and literal.is_string:
                try:
                    boundary = datetime.fromisoformat(literal.this.replace("Z", "+00:00"))
                    boundary = (
                        boundary.replace(tzinfo=UTC)
                        if boundary.tzinfo is None
                        else boundary.astimezone(UTC)
                    )
                    (starts if isinstance(node, exp.GTE) else ends).append(
                        (node.this.sql(), boundary)
                    )
                except ValueError:
                    pass
    if len(starts) == len(ends) == 1 and starts[0][0] == ends[0][0]:
        start, end = starts[0][1], ends[0][1]
        next_month = datetime(
            start.year + int(start.month == 12), start.month % 12 + 1, 1, tzinfo=UTC
        )
        if start == datetime(start.year, start.month, 1, tzinfo=UTC) and end == next_month:
            available.add(start.strftime("%Y-%m"))
    for year, month in months:
        if not any(
            value[:7] == f"{year}-{month}" if year else value[5:7] == month for value in available
        ):
            return "The cited rows/query do not establish the claimed period"
    return None


def match_claim(
    claim: Claim, query: QueryRecord, dataset: str, assessment: Tier1Assessment | None
) -> Verdict:
    evidence = []

    def verdict(status, reason):
        return Verdict(
            claim_id=claim.id,
            tier=1,
            status=status,
            confidence=0.0 if status == "unverifiable" else 1.0,
            reason=reason,
            evidence_refs=evidence,
        )

    if claim.run_id != query.run_id or claim.linked_query != query.id:
        return verdict("unverifiable", "Claim/query identity does not match")
    if claim.type == "causal" or CAUSAL.search(claim.text):
        return verdict("unverifiable", "SQL and numeric matching cannot establish causality")
    if claim.type == "other":
        return verdict(
            "unverifiable", "This nonnumeric statement requires later semantic verification"
        )
    if query.error or query.truncated:
        return verdict("unverifiable", "Failed or capped query evidence cannot support this claim")
    tokens = mentions(claim.text)
    if not tokens or {(token.start, token.end) for token in tokens} != {
        (assertion.span.start, assertion.span.end) for assertion in claim.assertions
    }:
        return verdict("unverifiable", "Every numeric mention needs its own exact text binding")
    if len(claim.assertions) != len(tokens):
        return verdict("unverifiable", "Numeric mentions have duplicate bindings")
    units = column_units(query, dataset)
    direction_down = bool(
        re.search(r"\bfell\b|\bdropped\b|\bdeclined\b|\bdecreased\b", claim.text, re.I)
    )
    direction_up = bool(re.search(r"\brose\b|\bgrew\b|\bincreased\b", claim.text, re.I))
    if direction_down and direction_up:
        return verdict("unverifiable", "Mixed change directions must be split into atomic claims")
    direct_values, direct_cells = [], []
    try:
        for label in claim.labels:
            evidence.append(EvidenceReference(query_id=query.id, cell=label.cell))
            if (
                str(_cell(query, label.cell)).casefold()
                != claim.text[label.span.start : label.span.end].casefold()
            ):
                return verdict("contradicted", "A cited entity/period label differs from the claim")
        for assertion in sorted(claim.assertions, key=lambda item: item.span.start):
            token = next(
                token
                for token in tokens
                if (token.start, token.end) == (assertion.span.start, assertion.span.end)
            )
            values = [decimal_value(_cell(query, cell)) for cell in assertion.cells]
            if any(value is None for value in values):
                return verdict("unverifiable", "A cited numeric value is NULL or nonnumeric")
            source_units = [
                units[cell.column_index] if cell.column_index < len(units) else None
                for cell in assertion.cells
            ]
            evidence += [
                EvidenceReference(query_id=query.id, cell=cell) for cell in assertion.cells
            ]
            context_error = _context_error(claim, query, assertion.cells)
            if context_error:
                return verdict("unverifiable", context_error)
            if token.currency and token.currency != assertion.unit:
                return verdict(
                    "unverifiable", "Text currency/percentage differs from the declared unit"
                )
            lowered = claim.text.lower()
            required = (
                "percentage_points"
                if "percentage points" in lowered
                else "usd_cents"
                if "cents" in lowered
                else "usd"
                if "dollars" in lowered or " usd" in lowered
                else "eur"
                if "euros" in lowered
                else None
            )
            if required and required != assertion.unit:
                return verdict("unverifiable", "Text unit differs from its numeric binding")
            with localcontext() as context:
                context.prec = max(80, *(len(value.as_tuple().digits) + 30 for value in values))
                if assertion.operation == "cell":
                    calculated, source_unit = values[0], source_units[0]
                    direct_values.append(values[0])
                    direct_cells.append(assertion.cells[0])
                else:
                    if source_units[0] is None or source_units[0] != source_units[1]:
                        return verdict(
                            "unverifiable", "Arithmetic operands have unknown or incompatible units"
                        )
                    if assertion.operation in (
                        "difference",
                        "percent_change",
                    ) and not _chronological(query, assertion.cells):
                        return verdict(
                            "unverifiable",
                            "A change needs distinct, chronologically labelled observations",
                        )
                    if assertion.operation == "difference":
                        calculated = values[1] - values[0]
                        source_unit = (
                            "percentage_points" if source_units[0] == "percent" else source_units[0]
                        )
                    elif assertion.operation == "percent_change":
                        if values[0] == 0:
                            return verdict(
                                "unverifiable", "A percentage change has a zero baseline"
                            )
                        calculated, source_unit = (
                            (values[1] - values[0]) / values[0] * 100,
                            "percent",
                        )
                    else:
                        if values[1] == 0:
                            return verdict(
                                "unverifiable", "A percentage ratio has a zero denominator"
                            )
                        calculated, source_unit = values[0] / values[1] * 100, "percent"
                    if assertion.operation in ("difference", "percent_change"):
                        if direction_down and calculated >= 0 or direction_up and calculated <= 0:
                            return verdict(
                                "contradicted",
                                "The cited observations contradict the claimed change direction",
                            )
                        if direction_down or direction_up:
                            calculated = abs(calculated)
                        elif calculated != 0 and token.value >= 0:
                            return verdict(
                                "unverifiable", "An unsigned change needs an explicit direction"
                            )
                exact_count = source_unit == "count"
                if source_unit == "usd_cents" and assertion.unit == "usd":
                    calculated, source_unit = calculated / 100, "usd"
                if assertion.unit == "number" and source_unit == "count":
                    source_unit = "number"
                if source_unit != assertion.unit:
                    return verdict(
                        "unverifiable", "Query expression units do not establish the claimed unit"
                    )
                rounded = (calculated / token.quantum).quantize(
                    Decimal(1), rounding=ROUND_HALF_UP
                ) * token.quantum
                agrees = calculated == token.value if exact_count else rounded == token.value
                if not agrees:
                    return verdict(
                        "contradicted",
                        "A numeric mention differs from its cited value at the displayed precision",
                    )
        if (direction_up or direction_down) and direct_values:
            if len(direct_values) != 2:
                return verdict("unverifiable", "A direct-cell trend needs both old and new values")
            if not _chronological(query, direct_cells):
                return verdict("unverifiable", "A direct-cell trend needs chronological labels")
            if len({units[cell.column_index] for cell in direct_cells}) != 1:
                return verdict("unverifiable", "A direct-cell trend needs matching operand units")
            if (
                direction_down
                and direct_values[1] >= direct_values[0]
                or direction_up
                and direct_values[1] <= direct_values[0]
            ):
                return verdict(
                    "contradicted", "The direct-cell values contradict the claimed direction"
                )
    except (ValueError, IndexError, DecimalException):
        return verdict("unverifiable", "Numeric evidence could not be evaluated safely")
    if (
        assessment is None
        or assessment.primary_query_id != query.id
        or assessment.decision != "pass"
    ):
        return verdict(
            "unverifiable", "Numeric values match, but the query has not passed Tier 1 checks"
        )
    return verdict(
        "supported",
        "Numeric bindings, units and cited context match; semantic judgement is pending",
    )
