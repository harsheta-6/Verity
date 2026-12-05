"""Structural SQL mutations; execution determines whether each changed an answer."""

from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope


@dataclass(frozen=True)
class Mutation:
    kind: str
    sql: str
    detail: str


def _terms(node):
    if isinstance(node, exp.And):
        return _terms(node.this) + _terms(node.expression)
    return [node]


def mutate(sql: str) -> tuple[Mutation, ...]:
    original = sqlglot.parse_one(sql, read="postgres")
    result = []
    # One filter mutation per reference. Only a SELECT's WHERE is touched;
    # FILTER(WHERE ...) has a different AST parent and remains syntactically valid.
    tree = original.copy()
    for select in tree.find_all(exp.Select):
        where = select.args.get("where")
        if where is not None:
            remaining = _terms(where.this)[1:]
            select.set("where", exp.Where(this=exp.and_(*remaining)) if remaining else None)
            result.append(
                Mutation(
                    "drop_filter", tree.sql(dialect="postgres"), "Removed first WHERE conjunct"
                )
            )
            break

    for index, join in enumerate(original.find_all(exp.Join)):
        if str(join.args.get("side", "")).upper() == "LEFT":
            tree = original.copy()
            target = list(tree.find_all(exp.Join))[index]
            target.set("side", None)
            target.set("kind", "INNER")
            result.append(
                Mutation(
                    "join_type", tree.sql(dialect="postgres"), f"LEFT to INNER at join {index}"
                )
            )

    tree = original.copy()
    for scope in traverse_scope(tree):
        orders = [
            (alias, source)
            for alias, (_, source) in scope.selected_sources.items()
            if isinstance(source, exp.Table) and source.name == "orders"
        ]
        if orders:
            alias, _ = orders[0]
            if "mutation_items" in scope.sources:
                raise ValueError("Mutation alias collision")
            joined = exp.Table(
                this=exp.to_identifier("order_items"),
                alias=exp.TableAlias(this=exp.to_identifier("mutation_items")),
            )
            on = exp.EQ(
                this=exp.column("order_id", table="mutation_items"),
                expression=exp.column("id", table=alias),
            )
            scope.expression.append("joins", exp.Join(this=joined, on=on))
            result.append(
                Mutation(
                    "fan_out", tree.sql(dialect="postgres"), "Added an order-items one-to-many join"
                )
            )
            break

    tree = original.copy()
    for comparison in tree.find_all(exp.GTE):
        literal = comparison.expression
        if isinstance(literal, exp.Literal) and literal.is_string:
            try:
                boundary = datetime.fromisoformat(literal.this.replace("Z", "+00:00"))
            except ValueError:
                continue
            comparison.set(
                "expression", exp.Literal.string((boundary + timedelta(days=1)).isoformat())
            )
            result.append(
                Mutation(
                    "date_boundary",
                    tree.sql(dialect="postgres"),
                    "Shifted inclusive start forward one day",
                )
            )
            break

    tree = original.copy()
    for distinct in tree.find_all(exp.Distinct):
        parent = distinct.parent
        if isinstance(parent, exp.Count) and len(distinct.expressions) == 1:
            parent.set("this", distinct.expressions[0].copy())
        elif isinstance(parent, exp.Select):
            parent.set("distinct", None)
        else:
            continue
        result.append(
            Mutation("remove_distinct", tree.sql(dialect="postgres"), "Removed one DISTINCT")
        )
        break

    tree = original.copy()
    division = next(tree.find_all(exp.Div), None)
    if division is not None:
        division.set(
            "expression",
            exp.Paren(
                this=exp.Mul(this=division.expression.copy(), expression=exp.Literal.number(2))
            ),
        )
        result.append(
            Mutation("denominator", tree.sql(dialect="postgres"), "Doubled the denominator")
        )
    return tuple(result)
