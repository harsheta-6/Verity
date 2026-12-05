"""Real PostgreSQL benchmark and semantic validation of generated mutations."""

import asyncio
from uuid import uuid4

import pytest

from app.config import Settings
from app.datasets import get_dataset
from app.sandbox.executor import SandboxedExecutor
from bench.mutations import mutate
from bench.run import run_benchmark

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for Tier 1 benchmark integration")
    return Settings()


def test_benchmark_separates_static_checks_from_oracle_assisted_comparison(settings):
    report = asyncio.run(run_benchmark(settings))
    assert report["reference_questions"] == 32
    assert report["valid_faulty_cases"] > 40
    assert report["equivalent_mutations_excluded_from_rates"] > 0
    assert set(report["per_mutation_type"]) == {
        "drop_filter",
        "join_type",
        "fan_out",
        "date_boundary",
        "remove_distinct",
        "denominator",
    }
    static = report["metrics"]["static"]
    assert static["catch_rate_percent"] >= 75
    assert static["false_positive_rate_percent"] == 0
    assert (
        static["true_positives"]
        > report["metrics"]["static_without_question_contract"]["true_positives"]
    )
    assert report["metrics"]["combined"]["catch_rate_percent"] == 100
    assert report["rederivation_mode"] == "clean_reference_fixture"
    assert report["live_model_validation"] == "deferred_by_user"


def test_denominator_mutation_halves_a_real_postgresql_ratio(settings):
    mutation = next(
        item for item in mutate("SELECT 100.0/4 AS value") if item.kind == "denominator"
    )
    result = SandboxedExecutor(settings.analytics_database_url).execute(
        mutation.sql, get_dataset("synthetic_ecommerce"), uuid4()
    )
    assert result.error is None
    assert float(result.result_rows[0][0]) == 12.5
