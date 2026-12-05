"""Schema-aware risk linting; warnings are review signals, not proofs of error."""

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import traverse_scope

from app.schema import SchemaDescription
from app.verify.models import Finding


def lint_sql(sql: str, schema: SchemaDescription) -> list[Finding]:
    findings = []

    def warn(code, reason):
        findings.append(Finding(code=code, severity="warning", reason=reason))

    try:
        statements = sqlglot.parse(sql, read="postgres")
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise ValueError("Not a single SELECT")
        tree = normalize_identifiers(statements[0], dialect="postgres")
        definitions = {table.name: table for table in schema.tables}
        for scope in traverse_scope(tree):
            nodes = list(scope.walk())
            tables = {
                alias: definitions[source.name]
                for alias, (_, source) in scope.selected_sources.items()
                if isinstance(source, exp.Table) and source.name in definitions
            }

            def resolve(column, tables=tables):
                if column.table:
                    return column.table if column.table in tables else None
                candidates = [
                    alias
                    for alias, table in tables.items()
                    if any(item.name == column.name for item in table.columns)
                ]
                return candidates[0] if len(candidates) == 1 else None

            def unique(alias, columns, tables=tables):
                table = tables.get(alias)
                return bool(
                    table
                    and any(
                        key and set(key) <= columns
                        for key in [table.primary_key, *table.unique_keys]
                    )
                )

            multiplied = set()
            joins = list(scope.expression.args.get("joins") or [])
            joined_aliases = {join.this.alias_or_name for join in joins}
            previous = set(tables) - joined_aliases
            for join in joins:
                right = join.this.alias_or_name
                on = join.args.get("on")
                if right not in tables:
                    previous.add(right)
                    continue
                right_columns = set()
                left_columns = {}
                if on is not None:
                    for equality in on.find_all(exp.EQ):
                        a, b = equality.this, equality.expression
                        if not isinstance(a, exp.Column) or not isinstance(b, exp.Column):
                            continue
                        aa, ba = resolve(a), resolve(b)
                        if aa == right and ba in previous:
                            right_columns.add(a.name)
                            left_columns.setdefault(ba, set()).add(b.name)
                        elif ba == right and aa in previous:
                            right_columns.add(b.name)
                            left_columns.setdefault(aa, set()).add(a.name)
                if not right_columns:
                    if any(isinstance(node, exp.AggFunc) for node in nodes):
                        warn(
                            "join_cardinality_unknown",
                            "An aggregate joins relations without a resolved equality key",
                        )
                    multiplied.update(previous | {right})
                else:
                    left_unique = any(
                        unique(alias, columns) and alias not in multiplied
                        for alias, columns in left_columns.items()
                    )
                    if not unique(right, right_columns):
                        multiplied.update(previous)
                    if not left_unique:
                        multiplied.add(right)
                previous.add(right)

            aggregates = [node for node in nodes if isinstance(node, (exp.Sum, exp.Avg, exp.Count))]
            for aggregate in aggregates:
                columns = list(aggregate.find_all(exp.Column))
                aliases = {resolve(column) for column in columns} - {None}
                distinct = isinstance(aggregate.this, exp.Distinct)
                if len(aliases) == 1 and aliases & multiplied:
                    if isinstance(aggregate, (exp.Sum, exp.Avg)):
                        warn(
                            "join_fanout",
                            "A one-side aggregate can be multiplied by a one-to-many join",
                        )
                    elif not distinct and any(
                        unique(resolve(column), {column.name}) for column in columns
                    ):
                        warn(
                            "missing_distinct",
                            "Counting a duplicated entity key may require DISTINCT",
                        )
                if isinstance(aggregate, (exp.Sum, exp.Avg)):
                    for column in columns:
                        alias = resolve(column)
                        if alias is None:
                            continue
                        definition = next(
                            (item for item in tables[alias].columns if item.name == column.name),
                            None,
                        )
                        coalesce = column.find_ancestor(exp.Coalesce) or aggregate.find_ancestor(
                            exp.Coalesce
                        )
                        protected = coalesce is not None and any(
                            not isinstance(item, exp.Null) for item in coalesce.expressions
                        )
                        if definition and definition.nullable and not protected:
                            warn(
                                "nullable_aggregate",
                                "An aggregate ignores nullable values without an explicit "
                                "missing-value policy",
                            )

            # Require a half-open lower/upper pair when filtering a raw timestamp
            # column by a literal. Valid but shifted windows require re-derivation.
            date_bounds = {}
            for node in nodes:
                if not isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.Between)):
                    continue
                column = node.this
                if not isinstance(column, exp.Column):
                    continue
                alias = resolve(column)
                if alias is None:
                    continue
                definition = next(
                    (item for item in tables[alias].columns if item.name == column.name), None
                )
                if not definition or "timestamp" not in definition.data_type:
                    continue
                key = alias, column.name
                bounds = date_bounds.setdefault(key, set())
                if node.find_ancestor(exp.Or) is not None:
                    bounds.add("unsafe")
                if isinstance(node, exp.GTE) and isinstance(
                    node.expression, (exp.Literal, exp.Cast)
                ):
                    bounds.add("lower")
                elif isinstance(node, exp.LT) and isinstance(
                    node.expression, (exp.Literal, exp.Cast)
                ):
                    bounds.add("upper")
                else:
                    bounds.add("unsafe")
            for bounds in date_bounds.values():
                if bounds != {"lower", "upper"}:
                    warn(
                        "date_bounds",
                        "A timestamp filter lacks explicit half-open lower and upper bounds",
                    )
    except (SqlglotError, ValueError, RecursionError):
        warn("sql_lint_unavailable", "SQL could not be analyzed as a single SELECT")
    return list({(finding.code, finding.reason): finding for finding in findings}.values())
