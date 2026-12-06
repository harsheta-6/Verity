import asyncio
from hashlib import sha256
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.actions.adversary import AdversarialVerifier
from app.actions.drafter import ActionDrafter
from app.actions.models import (
    ActionDraft,
    ActionRequest,
    DraftAttempt,
    EvidenceSnapshot,
)
from app.actions.policy import digest, gate_reasons, proposal_key, render_payload, risk_for
from app.agents.extractor import bind_extraction
from app.claims.contracts import ClaimReview
from app.config import Settings
from app.models import AnalysisResult, NarrativeDraft, QueryRecord, Run, RunStatus
from app.retry.models import RetrySession
from app.verify.models import ComparisonResult, Tier1Assessment
from app.verify.numeric import match_claim
from bench.action_cases import action_provider
from bench.claim_cases import claim_cases


def source_for(case_id="cents", *, rederived=True):
    case = next(case for case in claim_cases() if case.id == case_id)
    query = case.query()
    derived = (
        QueryRecord.model_validate(query.model_dump() | {"id": uuid4(), "role": "rederived"})
        if rederived
        else None
    )
    claims = bind_extraction(case.paragraph, case.extraction, query)
    assessment = Tier1Assessment(
        primary_query_id=query.id,
        rederived_query_id=derived.id if derived else None,
        decision="pass",
        comparison=ComparisonResult(status="agreed", reason="Passing unit-test control"),
    )
    verdicts = [match_claim(claim, query, case.dataset, assessment) for claim in claims]
    run = Run(
        id=query.run_id,
        question="Report the fixture metric.",
        dataset=case.dataset,
        status="completed",
    )
    analysis = AnalysisResult(
        run=run,
        queries=[query] + ([derived] if derived else []),
        narrative=NarrativeDraft(text=case.paragraph),
        claims=claims,
        verdicts=verdicts,
        provider_mode="fixture",
        verification_status="mechanical_claims_checked",
    )
    review = ClaimReview(
        run_id=run.id,
        primary_query_id=query.id,
        narrative_sha256=sha256(case.paragraph.encode()).hexdigest(),
        extraction_mode="fixture",
        claims=claims,
        verdicts=verdicts,
        assessment=assessment,
        rederived=derived,
    )
    return EvidenceSnapshot(analysis=analysis, review=review)


def request_for(source, *, kind="alert", target="regional_lead"):
    return ActionRequest(
        kind=kind, target=target, evidence_claim_ids=[claim.id for claim in source.analysis.claims]
    )


def draft_for(request, **overrides):
    template = {
        "internal_note": "record",
        "alert": "request_review",
        "ticket": "investigate",
        "scheduled_query": "follow_up",
    }[request.kind]
    draft = ActionDraft(
        **({"template": template, "evidence_claim_ids": request.evidence_claim_ids} | overrides)
    )
    return DraftAttempt(state="drafted", draft=draft, model_name="fixture-drafter")


@pytest.mark.parametrize(
    "kind,target,risk",
    [
        ("internal_note", "local_notes", "low"),
        ("alert", "regional_lead", "medium"),
        ("ticket", "ticket_queue", "medium"),
        ("scheduled_query", "query_schedule", "medium"),
        ("internal_note", "external_review", "high"),
        ("ticket", "finance_review", "high"),
        ("alert", "external_review", "high"),
    ],
)
def test_risk_is_assigned_from_kind_and_trusted_destination(kind, target, risk):
    request = ActionRequest(kind=kind, target=target, evidence_claim_ids=[uuid4()])
    assert risk_for(request) == risk


@pytest.mark.parametrize(
    "field,value",
    [
        ("risk_tier", "low"),
        ("approval_state", "approved"),
        ("gate_result", "allowed"),
        ("audience", "internal"),
    ],
)
def test_request_cannot_override_server_gate_or_risk(field, value):
    with pytest.raises(ValidationError):
        ActionRequest(
            kind="ticket", target="external_review", evidence_claim_ids=[uuid4()], **{field: value}
        )


@pytest.mark.parametrize(
    "case,prefix",
    [
        ("money_drift", "claim_contradicted:"),
        ("causal", "claim_unverifiable:"),
        ("missing_evidence", "claim_unverifiable:"),
    ],
)
def test_unsupported_claims_always_block(case, prefix):
    source = source_for(case)
    assert any(reason.startswith(prefix) for reason in gate_reasons(request_for(source), source))


def test_missing_or_foreign_claims_cannot_borrow_another_runs_support():
    source = source_for()
    request = ActionRequest(kind="alert", target="regional_lead", evidence_claim_ids=[uuid4()])
    assert any(
        reason.startswith("missing_or_foreign_claim:") for reason in gate_reasons(request, source)
    )


def test_medium_risk_requires_agreement_even_when_a_low_note_can_use_supported_claims():
    source = source_for(rederived=False)
    assert (
        gate_reasons(request_for(source, kind="internal_note", target="local_notes"), source) == []
    )
    assert "independent_rederivation_not_agreed" in gate_reasons(request_for(source), source)


def test_running_or_superseded_retry_attempts_do_not_release_actions():
    source = source_for()
    source.retry_session = RetrySession(
        question=source.analysis.run.question,
        dataset=source.analysis.run.dataset,
        provider_mode="fixture",
    )
    assert "retry_attempt_not_final_success" in gate_reasons(request_for(source), source)
    source.retry_session.status, source.retry_session.final_run_id = "succeeded", uuid4()
    assert "retry_attempt_not_final_success" in gate_reasons(request_for(source), source)
    source.retry_session.final_run_id = source.analysis.run.id
    assert gate_reasons(request_for(source), source) == []


def test_unreviewed_and_failed_evidence_cannot_release_an_action():
    source = source_for()
    source.review = None
    source.analysis.run.status = RunStatus.FAILED
    source.analysis.verification_status = "not_run"
    reasons = gate_reasons(request_for(source), source)
    assert "analysis_not_verified" in reasons and "review_incomplete" in reasons


def test_invalid_evidence_citations_block_even_if_a_status_is_marked_supported():
    source = source_for()
    source.analysis.verdicts[0].evidence_refs[0].cell.row_index = 999
    assert any(
        reason.startswith("claim_citation_invalid:")
        for reason in gate_reasons(request_for(source), source)
    )


@pytest.mark.parametrize(
    "sql,allowed",
    [
        ("SELECT COUNT(*) FROM orders", True),
        ("DELETE FROM orders", False),
        ("SELECT * FROM verity.runs", False),
        ("SELECT 1; DROP TABLE orders", False),
    ],
)
def test_scheduled_sql_must_pass_the_existing_read_only_guard(sql, allowed):
    source = source_for()
    request = request_for(source, kind="scheduled_query", target="query_schedule")
    payload, errors = render_payload(request, source, draft_for(request, followup_sql=sql))
    assert ("unsafe_followup_sql" not in errors) == allowed
    assert payload.simulation_only is True
    if allowed:
        assert payload.followup_sql and payload.cadence == "daily"


def test_action_text_is_rendered_from_exact_saved_claims_not_model_prose():
    source = source_for()
    request = request_for(source)
    payload, errors = render_payload(request, source, draft_for(request))
    assert errors == []
    assert payload.facts[0].text == source.analysis.claims[0].text
    assert source.analysis.claims[0].text in payload.body
    with pytest.raises(ValidationError):
        ActionDraft(
            template="request_review",
            evidence_claim_ids=request.evidence_claim_ids,
            body="Revenue is 999999 because pricing changed",
        )


def test_changed_model_evidence_ids_cannot_silently_narrow_the_action():
    source = source_for()
    request = request_for(source)
    _, errors = render_payload(request, source, draft_for(request, evidence_claim_ids=[uuid4()]))
    assert "draft_evidence_mismatch" in errors


def test_drafter_does_not_receive_unsupported_claims():
    source = source_for("money_drift")
    requests = []

    async def run():
        async with action_provider(
            Settings(_env_file=None), "drafter", requests=requests
        ) as provider:
            return await ActionDrafter(provider).draft(request_for(source), source)

    assert asyncio.run(run()).state == "skipped"
    assert requests == []


def test_adversary_has_clean_action_evidence_context_and_a_snapshot_bound_clearance():
    source = source_for()
    request = request_for(source, kind="ticket", target="finance_review")
    payload, _ = render_payload(request, source, draft_for(request))
    requests = []

    async def run():
        async with action_provider(
            Settings(_env_file=None), "adversary", requests=requests
        ) as provider:
            return await AdversarialVerifier(provider).verify(request, payload, source)

    assessment = asyncio.run(run())
    assert assessment.outcome == "clear"
    assert gate_reasons(request, source, assessment, payload=payload) == []
    context = requests[0]["context"]
    assert set(context) == {"action", "claims", "question", "queries"}
    assert "verdicts" not in context and "approval_state" not in context["action"]
    assert all(
        query["id"] in {str(source.review.primary_query_id), str(source.review.rederived.id)}
        for query in context["queries"]
    )
    payload.body += " Changed after verification."
    assert "adversarial_evidence_mismatch" in gate_reasons(
        request, source, assessment, payload=payload
    )


@pytest.mark.parametrize(
    "mode",
    [
        "low_confidence",
        "omitted_claim",
        "unknown_query",
        "invalid_cell",
        "issues_with_clear",
        "extra_approval",
    ],
)
def test_adversarial_clearance_fails_closed_for_invalid_or_weak_output(mode):
    source = source_for()
    request = request_for(source, target="external_review")
    payload, _ = render_payload(request, source, draft_for(request))

    def mutate(content):
        if mode == "low_confidence":
            content["confidence"] = 0.1
        elif mode == "omitted_claim":
            content["checked_claim_ids"] = [str(uuid4())]
        elif mode == "unknown_query":
            content["evidence_refs"] = [{"query_id": str(uuid4())}]
        elif mode == "invalid_cell":
            content["evidence_refs"][0]["cell"] = {"row_index": 999, "column_index": 0}
        elif mode == "issues_with_clear":
            content["issues"] = ["Unresolved concern"]
        else:
            content["approval_state"] = "approved"
        return content

    async def run():
        async with action_provider(
            Settings(_env_file=None), "adversary", mutate=mutate
        ) as provider:
            return await AdversarialVerifier(provider).verify(request, payload, source)

    assessment = asyncio.run(run())
    assert assessment.outcome == "unverifiable"
    assert "adversarial_clearance_missing" in gate_reasons(
        request, source, assessment, payload=payload
    )


def test_high_risk_cannot_pass_without_adversarial_clearance():
    source = source_for()
    request = request_for(source, kind="internal_note", target="finance_review")
    assert risk_for(request) == "high"
    assert "adversarial_clearance_missing" in gate_reasons(request, source)


def test_idempotency_key_ignores_evidence_order_but_binds_source_and_destination():
    source = source_for("two_facts")
    request = request_for(source)
    reversed_request = ActionRequest(
        kind=request.kind,
        target=request.target,
        evidence_claim_ids=request.evidence_claim_ids[::-1],
    )
    assert proposal_key(source.analysis.run.id, request, "source-a") == proposal_key(
        source.analysis.run.id, reversed_request, "source-a"
    )
    assert proposal_key(source.analysis.run.id, request, "source-a") != proposal_key(
        source.analysis.run.id, request, "source-b"
    )
    assert digest({"x": 1, "y": 2}) == digest({"y": 2, "x": 1})


def test_request_requires_unique_evidence_and_a_valid_target():
    claim_id = uuid4()
    with pytest.raises(ValidationError):
        ActionRequest(kind="alert", target="unknown", evidence_claim_ids=[claim_id])
    with pytest.raises(ValidationError):
        ActionRequest(kind="alert", target="regional_lead", evidence_claim_ids=[claim_id, claim_id])
    with pytest.raises(ValidationError):
        ActionRequest(
            kind="alert", target="regional_lead", evidence_claim_ids=[claim_id], cadence="daily"
        )
