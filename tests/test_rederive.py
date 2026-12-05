"""Independent-context boundary and honest abstention on provider failures."""

import asyncio
import json
from uuid import uuid4

from app.agents.rederive import Rederiver
from app.datasets import get_dataset
from app.models import QueryRecord, SqlDraft
from app.providers import RateLimitError
from app.schema import SchemaDescription
from app.verify.models import ComparisonOptions
from app.verify.tier1 import Tier1Verifier, assess_query


def record(value=7, *, role="primary", run_id=None):
    return QueryRecord(
        run_id=run_id or uuid4(),
        role=role,
        sql="SELECT 7 AS v",
        result_columns=["v"],
        result_rows=[[value]],
        row_count=1,
        runtime_ms=1,
    )


def schema():
    return SchemaDescription(
        dataset="synthetic_ecommerce",
        schema_name="analytics_synthetic",
        definitions="Metric definitions",
        tables=[],
    )


def test_rederiver_receives_only_question_and_schema_and_marks_its_query_role():
    requests = []

    class Provider:
        async def structured(self, prompt, output_model, *, system_prompt=None):
            requests.append(json.loads(prompt))
            assert output_model is SqlDraft
            return SqlDraft(sql="SELECT 7 AS v")

    class Executor:
        def execute(self, sql, dataset, run_id, *, role):
            return record(role=role, run_id=run_id)

    primary = record()
    result = asyncio.run(
        Tier1Verifier(Rederiver(Provider(), Executor())).verify(
            "Question without a primary SQL leak",
            get_dataset("synthetic_ecommerce"),
            schema(),
            primary,
            comparison=ComparisonOptions(exact_numeric_columns=(0,)),
        )
    )
    assert set(requests[0]) == {"question", "schema"}
    assert "SELECT 7" not in json.dumps(requests[0])
    assert result.rederived.role == "rederived"
    assert result.assessment.decision == "pass"


def test_failed_rederivation_is_inconclusive_and_never_a_pass():
    class Provider:
        async def structured(self, *args, **kwargs):
            raise RateLimitError()

    result = asyncio.run(
        Tier1Verifier(Rederiver(Provider(), None)).verify(
            "Question",
            get_dataset("synthetic_ecommerce"),
            schema(),
            record(),
        )
    )
    assert result.rederived is None
    assert result.assessment.decision == "inconclusive"


def test_same_wrong_results_can_agree_without_proving_correctness():
    # This deliberately demonstrates the blind spot hidden by an oracle fixture.
    assessment = assess_query(
        record(999), schema(), record(999), comparison=ComparisonOptions(exact_numeric_columns=(0,))
    )
    assert assessment.decision == "pass"
    assert assessment.verification_scope == "query_checks_only"
