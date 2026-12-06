import asyncio
import json
from uuid import uuid4

import pytest

from app.agents.judge import JudgeConfigurationError, LLMJudge
from app.config import Settings
from app.models import Claim
from app.providers import ProviderUnavailableError
from bench.claim_cases import claim_cases
from bench.verification_cases import judge_provider


def evidence():
    query = claim_cases()[0].query()
    claim = Claim(
        run_id=query.run_id, linked_query=query.id, text="The SQL aggregates revenue.", type="other"
    )
    return claim, query


@pytest.mark.parametrize(
    "analyst,model", [("same", "same"), (" Same ", "same"), ("", "judge"), ("analyst", "")]
)
def test_judge_requires_explicit_different_model_identities(analyst, model):
    class Provider:
        model_name = model

    with pytest.raises(JudgeConfigurationError):
        LLMJudge(Provider(), analyst_model=analyst)


def test_context_is_limited_to_claim_sql_and_result_and_ids_are_bound_locally():
    claim, query = evidence()
    requests = []

    async def run():
        async with judge_provider(Settings(_env_file=None), requests=requests) as provider:
            return await LLMJudge(provider, analyst_model="analyst").judge(claim, query)

    result = asyncio.run(run())
    body = requests[0]
    assert [message["role"] for message in body["messages"]] == ["system", "user"]
    payload = json.loads(body["messages"][-1]["content"])
    assert set(payload) == {"claim", "sql", "result"}
    assert set(payload["claim"]) == {"text", "type"}
    assert str(query.id) not in body["messages"][-1]["content"]
    assert str(query.run_id) not in body["messages"][-1]["content"]
    assert result.claim_id == claim.id and result.tier == 3
    assert all(reference.query_id == query.id for reference in result.evidence_refs)


@pytest.mark.parametrize(
    "kind,text",
    [
        ("causal", "Pricing changed revenue."),
        ("other", "Revenue fell because pricing changed."),
        ("numeric", "Revenue rose thanks to pricing."),
        ("other", "Pricing causes the revenue drop."),
        ("other", "Revenue results from pricing."),
    ],
)
def test_causal_policy_prevents_even_a_supportive_judge_request(kind, text):
    claim, query = evidence()
    claim.type, claim.text = kind, text
    requests = []

    async def run():
        async with judge_provider(Settings(_env_file=None), requests=requests) as provider:
            return await LLMJudge(provider, analyst_model="analyst").judge(claim, query)

    assert asyncio.run(run()).status == "unverifiable"
    assert requests == []


@pytest.mark.parametrize(
    "draft",
    [
        {"status": "supported", "confidence": 0.1, "reason": "Unsure", "cells": []},
        {
            "status": "supported",
            "confidence": 0.99,
            "reason": "Invented cell",
            "cells": [{"row_index": 999, "column_index": 0}],
        },
    ],
)
def test_low_confidence_or_invented_cells_abstain(draft):
    claim, query = evidence()

    async def run():
        async with judge_provider(Settings(_env_file=None), draft) as provider:
            return await LLMJudge(provider, analyst_model="analyst").judge(claim, query)

    assert asyncio.run(run()).status == "unverifiable"


def test_provider_failure_is_sanitized_and_does_not_approve():
    class Failure(ProviderUnavailableError):
        message = "private internal provider details"

    class Provider:
        model_name = "judge"

        async def structured(self, *args, **kwargs):
            raise Failure()

    claim, query = evidence()
    result = asyncio.run(LLMJudge(Provider(), analyst_model="analyst").judge(claim, query))
    assert result.status == "unverifiable"
    assert "private internal" not in result.model_dump_json()


@pytest.mark.parametrize("state", ["identity", "error", "cap", "empty", "large"])
def test_unusable_evidence_never_calls_the_judge(state):
    class Provider:
        model_name = "judge"

        async def structured(self, *args, **kwargs):
            raise AssertionError("Unusable evidence reached the judge")

    claim, query = evidence()
    if state == "identity":
        claim.linked_query = uuid4()
    elif state == "error":
        query.error = "query_timeout"
    elif state == "cap":
        query.truncated = True
    elif state == "empty":
        query.result_rows = []
    else:
        query.result_rows = [["x" * 1000] for _ in range(1000)]
    result = asyncio.run(LLMJudge(Provider(), analyst_model="analyst").judge(claim, query))
    assert result.status == "unverifiable"


def test_blank_optional_judge_setting_is_unconfigured():
    assert Settings(_env_file=None, judge_model_name="").judge_model_name is None


def test_judge_cannot_choose_a_claim_identity_in_structured_output():
    claim, query = evidence()
    draft = {
        "status": "supported",
        "confidence": 0.95,
        "reason": "Forged identity",
        "cells": [],
        "claim_id": str(uuid4()),
    }

    async def run():
        async with judge_provider(
            Settings(_env_file=None, model_max_attempts=1), draft
        ) as provider:
            return await LLMJudge(provider, analyst_model="analyst").judge(claim, query)

    result = asyncio.run(run())
    assert result.claim_id == claim.id and result.status == "unverifiable"
