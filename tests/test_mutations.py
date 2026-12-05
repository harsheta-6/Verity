"""Benchmark construction and scoring do not assume changed SQL means faulty data."""

from sqlglot import exp, parse_one

from app.datasets import get_dataset
from app.sandbox.guard import validate_sql
from bench.mutations import mutate
from bench.references import references
from bench.run import metrics


def test_reference_corpus_and_every_mutation_pass_the_executor_policy():
    refs = references()
    assert len(refs) == 32 and len({ref.id for ref in refs}) == 32
    kinds = set()
    for ref in refs:
        dataset = get_dataset(ref.dataset)
        validate_sql(ref.sql, dataset)
        validate_sql(ref.rederived_sql, dataset)
        for mutation in mutate(ref.sql):
            kinds.add(mutation.kind)
            validate_sql(mutation.sql, dataset)
    assert kinds == {
        "drop_filter",
        "join_type",
        "fan_out",
        "date_boundary",
        "remove_distinct",
        "denominator",
    }


def test_score_excludes_equivalent_mutations_and_has_correct_denominators():
    rows = [
        {"expected": label, "flags": {"x": flag}}
        for label, flag in [
            ("correct", False),
            ("correct", True),
            ("faulty", True),
            ("faulty", False),
            ("equivalent", True),
        ]
    ]
    report = metrics(rows, "x")
    assert report["faulty_cases"] == 2 and report["correct_controls"] == 2
    assert report["catch_rate_percent"] == 50 and report["false_positive_rate_percent"] == 50
    assert metrics([], "x")["catch_rate_percent"] is None


def test_denominator_mutation_preserves_operator_precedence():
    mutation = next(
        item for item in mutate("SELECT 100.0/4 AS value") if item.kind == "denominator"
    )
    division = parse_one(mutation.sql, read="postgres").find(exp.Div)
    assert isinstance(division.expression, exp.Paren)
    assert isinstance(division.expression.this, exp.Mul)
