"""Decimal-safe row comparison with duplicate-aware unordered matching."""

from collections import deque
from decimal import Decimal, InvalidOperation, localcontext

from app.models import QueryRecord
from app.verify.models import ComparisonOptions, ComparisonResult


def decimal_value(value) -> Decimal | None:
    if (
        value is None
        or isinstance(value, bool)
        or not isinstance(value, (int, float, str, Decimal))
    ):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _equal(left, right, column: int, options: ComparisonOptions) -> bool:
    if left is None or right is None:
        return left is right
    if column not in options.numeric_columns and column not in options.exact_numeric_columns:
        return type(left) is type(right) and left == right
    a, b = decimal_value(left), decimal_value(right)
    if a is None or b is None:
        return False
    if column in options.exact_numeric_columns:
        return a == b
    # Avoid the process-wide Decimal context rounding large monetary values.
    with localcontext() as context:
        context.prec = max(50, len(a.as_tuple().digits), len(b.as_tuple().digits)) + 20
        tolerance = max(
            options.absolute_tolerance, options.relative_tolerance * max(abs(a), abs(b))
        )
        return abs(a - b) <= tolerance


def compare_results(
    primary: QueryRecord, rederived: QueryRecord, options: ComparisonOptions | None = None
) -> ComparisonResult:
    options = options or ComparisonOptions()
    if primary.error or rederived.error:
        return ComparisonResult(
            status="inconclusive", reason="A query did not execute successfully"
        )
    if primary.truncated or rederived.truncated:
        return ComparisonResult(
            status="inconclusive", reason="Capped results cannot prove full agreement"
        )
    width = len(primary.result_columns)
    if width != len(rederived.result_columns) or len(primary.result_rows) != len(
        rederived.result_rows
    ):
        return ComparisonResult(status="disagreed", reason="Result dimensions differ")
    if any(index >= width for index in (*options.numeric_columns, *options.exact_numeric_columns)):
        return ComparisonResult(
            status="inconclusive", reason="Comparison column contract is out of range"
        )
    if not primary.result_rows:
        return ComparisonResult(status="inconclusive", reason="Both results are empty")
    for rows in (primary.result_rows, rederived.result_rows):
        for row in rows:
            for column in set(options.numeric_columns) | set(options.exact_numeric_columns):
                if row[column] is not None and decimal_value(row[column]) is None:
                    return ComparisonResult(
                        status="inconclusive", reason="A numeric column has a nonnumeric cell"
                    )

    def row_equal(a, b):
        return all(
            _equal(left, right, column, options)
            for column, (left, right) in enumerate(zip(a, b, strict=True))
        )

    if options.ordered:
        agrees = all(
            row_equal(a, b) for a, b in zip(primary.result_rows, rederived.result_rows, strict=True)
        )
    else:
        # Maximum bipartite matching avoids greedy errors near tolerance boundaries
        # and preserves duplicate multiplicity. Iterative augmenting paths avoid
        # recursion limits on the executor's maximum 1000 stored rows.
        adjacency = [
            [j for j, other in enumerate(rederived.result_rows) if row_equal(row, other)]
            for row in primary.result_rows
        ]
        size = len(adjacency)
        matched_left = [-1] * size
        matched_right = [-1] * size
        agrees = True
        for start in range(size):
            queue = deque([start])
            seen_left = {start}
            parent_right = {}
            terminal = None
            while queue and terminal is None:
                left = queue.popleft()
                for right in adjacency[left]:
                    if right in parent_right:
                        continue
                    parent_right[right] = left
                    if matched_right[right] == -1:
                        terminal = right
                        break
                    following = matched_right[right]
                    if following not in seen_left:
                        seen_left.add(following)
                        queue.append(following)
            if terminal is None:
                agrees = False
                break
            right = terminal
            while right != -1:
                left = parent_right[right]
                previous = matched_left[left]
                matched_left[left], matched_right[right] = right, left
                right = previous
    return ComparisonResult(
        status="agreed" if agrees else "disagreed",
        reason="Result rows agree within the explicit comparison contract"
        if agrees
        else "Result values or duplicate multiplicities differ",
    )
