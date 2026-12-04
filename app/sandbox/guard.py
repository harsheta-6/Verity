"""A deliberately small, fail-closed PostgreSQL SELECT subset."""

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import traverse_scope

from app.datasets import Dataset

# Every expression class must be reviewed before widening this set. In
# particular Anonymous, Dot, Into, Lock, Command, DML and table functions are out.
ALLOWED_NODES = frozenset(
    """
Select With CTE Subquery Table TableAlias Identifier Column Alias From Join
Where Having Group Order Ordered Limit Offset Distinct Star Literal Null Boolean
And Or Not EQ NEQ GT GTE LT LTE Is In Between Like ILike Paren Exists
Add Sub Mul Div IntDiv Mod Neg DPipe Case If Filter
Sum Count Avg Min Max Abs Round Floor Ceil Coalesce Nullif Greatest Least
Lower Upper Length Substring Trim Concat Cast DataType DataTypeParam
AtTimeZone Extract Var Interval TimestampTrunc DateTrunc TimeToStr
Window WindowSpec RowNumber Rank DenseRank Lag Lead
JSONExtract JSONExtractScalar JSONPath JSONPathRoot JSONPathKey JSONPathSubscript
""".split()
)
SAFE_TYPES = frozenset(
    """
BIGINT INT SMALLINT TINYINT DECIMAL DOUBLE FLOAT REAL TEXT VARCHAR CHAR BOOLEAN
DATE TIMESTAMP TIMESTAMPTZ TIME TIMETZ INTERVAL JSON JSONB UUID
""".split()
)
SAFE_UNITS = frozenset(
    """
YEAR MONTH DAY HOUR MINUTE SECOND WEEK QUARTER EPOCH DOW DOY ISODOW ISOYEAR
MILLISECOND MICROSECOND MILLISECONDS MICROSECONDS CENTURY DECADE MILLENNIUM
CURRENT ROW UNBOUNDED PRECEDING FOLLOWING
""".split()
)


class SqlRejected(ValueError):
    pass


def validate_sql(sql: str, dataset: Dataset) -> str:
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 20_000:
        raise SqlRejected("SQL must be non-blank and at most 20000 characters")
    try:
        statements = sqlglot.parse(sql, read="postgres")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise SqlRejected("Only a single SELECT statement is allowed")
        tree = normalize_identifiers(statements[0], dialect="postgres")
        nodes = list(tree.walk())
        if len(nodes) > 2_000:
            raise SqlRejected("SQL expression is too complex")
        for node in nodes:
            if type(node).__name__ not in ALLOWED_NODES:
                raise SqlRejected("SQL uses an expression outside the allowed SELECT subset")
            if isinstance(node, exp.With) and node.args.get("recursive"):
                raise SqlRejected("Recursive queries are not allowed")
            if isinstance(node, exp.DataType) and node.this.value not in SAFE_TYPES:
                raise SqlRejected("SQL uses an unsupported cast type")
            if isinstance(node, exp.Var) and str(node.this).upper() not in SAFE_UNITS:
                raise SqlRejected("SQL uses an unsupported keyword expression")
        scopes = list(traverse_scope(tree))
        if not scopes:
            raise SqlRejected("SQL scope could not be resolved")
        for scope in scopes:
            for _, source in scope.selected_sources.values():
                if not isinstance(source, exp.Table):
                    continue  # Derived tables and CTEs are checked in their own scopes.
                if (
                    not isinstance(source.this, exp.Identifier)
                    or source.catalog
                    or source.db not in ("", dataset.schema)
                    or source.name not in dataset.tables
                ):
                    raise SqlRejected("SQL references a table outside the selected dataset")
                source.set("db", exp.to_identifier(dataset.schema))
        # Execute the validated serialization, never the original untrusted text.
        return tree.sql(dialect="postgres", comments=False)
    except SqlRejected:
        raise
    except (SqlglotError, RecursionError, ValueError, TypeError):
        raise SqlRejected("SQL could not be parsed safely") from None
