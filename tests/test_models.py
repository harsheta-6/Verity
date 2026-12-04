"""Exercise the ledger contracts with a linked analysis and malformed records."""

import json
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models import (
    MAX_RESULT_ROWS,
    Action,
    BenchmarkCase,
    CellReference,
    Claim,
    EvidenceReference,
    QueryRecord,
    Run,
    Verdict,
)


def query_data(**changes):
    return {
        "run_id": uuid4(),
        "role": "primary",
        "sql": "SELECT 91 AS revenue",
        "result_columns": ["revenue"],
        "result_rows": [[91]],
        "row_count": 1,
        "runtime_ms": 1.5,
    } | changes


def verdict_data(**changes):
    return {
        "claim_id": uuid4(),
        "tier": 1,
        "status": "supported",
        "confidence": 1.0,
        "reason": "The value matches the referenced cell.",
        "evidence_refs": [{"query_id": uuid4(), "cell": {"row_index": 0, "column_index": 0}}],
    } | changes


def action_data(**changes):
    return {
        "run_id": uuid4(),
        "kind": "alert",
        "payload": {"message": "Review West revenue."},
        "risk_tier": "medium",
        "evidence_claim_ids": [uuid4()],
    } | changes


def test_linked_analysis_round_trips_through_json():
    run = Run(question="What is West revenue?", dataset="synthetic_ecommerce")
    query = QueryRecord(**query_data(run_id=run.id))
    cell = CellReference(row_index=0, column_index=0)
    claim = Claim(
        run_id=run.id,
        text="West revenue is 91.",
        type="numeric",
        linked_query=query.id,
        referenced_cells=[cell],
    )
    verdict = Verdict(
        **verdict_data(
            claim_id=claim.id,
            evidence_refs=[EvidenceReference(query_id=query.id, cell=cell)],
        )
    )
    action = Action(**action_data(run_id=run.id, evidence_claim_ids=[claim.id]))
    case = BenchmarkCase(base_query=query.sql, expected="correct")

    for record in (run, query, claim, verdict, action, case):
        assert type(record).model_validate_json(record.model_dump_json()) == record
    assert run.created_at.utcoffset().total_seconds() == 0
    assert action.gate_result == "pending"
    assert case.verifier_outcome is None


@pytest.mark.parametrize("field", ["question", "dataset"])
@pytest.mark.parametrize("value", ["", " \n\t"])
def test_run_rejects_blank_inputs(field, value):
    with pytest.raises(ValidationError):
        Run(**({"question": "Revenue?", "dataset": "demo"} | {field: value}))


def test_run_rejects_unknown_fields_and_naive_timestamps():
    with pytest.raises(ValidationError, match="extra_forbidden"):
        Run(question="Revenue?", dataset="demo", verified=True)
    with pytest.raises(ValidationError, match="timezone_aware"):
        Run(question="Revenue?", dataset="demo", created_at=datetime(2026, 1, 1))


def test_empty_successful_result_keeps_columns():
    query = QueryRecord(**query_data(result_rows=[], row_count=0))
    assert query.result_columns == ["revenue"]


def test_truncated_result_preserves_observed_row_lower_bound():
    query = QueryRecord(**query_data(truncated=True, row_count=2))
    assert len(query.result_rows) == 1
    assert query.row_count == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"result_rows": [[1, 2]]},
        {"result_columns": []},
        {"row_count": 2},
        {"row_count": -1},
        {"row_count": True},
        {"truncated": True},
        {"runtime_ms": -0.1},
        {"runtime_ms": True},
        {"runtime_ms": float("inf")},
        {"result_rows": [[float("nan")]]},
        {"result_rows": [[{"unexpected": "object"}]]},
        {"result_rows": [[Decimal("10.000000000000000001")]]},
        {"result_rows": [[datetime(2026, 1, 1)]]},
        {"result_rows": [[0]] * (MAX_RESULT_ROWS + 1), "row_count": MAX_RESULT_ROWS + 1},
        {"error": "Timeout"},
    ],
)
def test_query_rejects_inconsistent_or_unsafe_result_shapes(changes):
    with pytest.raises(ValidationError):
        QueryRecord(**query_data(**changes))


def test_failed_query_has_no_result():
    query = QueryRecord(
        run_id=uuid4(), role="primary", sql="SELECT 1", row_count=0, runtime_ms=10, error="Timeout"
    )
    assert query.result_rows == []
    assert query.error == "Timeout"


def test_query_preserves_cell_types_and_duplicate_column_positions():
    cells = [None, True, 7, 1.25, "10.000000000000000001"]
    query = QueryRecord(**query_data(result_columns=["value"] * len(cells), result_rows=[cells]))
    assert [type(cell) for cell in query.result_rows[0]] == [type(cell) for cell in cells]
    assert QueryRecord.model_validate_json(query.model_dump_json()).result_rows == [cells]


@pytest.mark.parametrize("index", [-1, True, 0.5, "0"])
def test_cell_reference_requires_nonnegative_integer_coordinates(index):
    with pytest.raises(ValidationError):
        CellReference(row_index=index, column_index=0)


def test_claim_cells_require_a_query_but_uncertain_claims_can_be_unlinked():
    with pytest.raises(ValidationError, match="linked query"):
        Claim(
            run_id=uuid4(),
            text="Revenue is 91.",
            type="numeric",
            referenced_cells=[{"row_index": 0, "column_index": 0}],
        )
    claim = Claim(run_id=uuid4(), text="A campaign caused the drop.", type="causal")
    assert claim.linked_query is None


@pytest.mark.parametrize("confidence", [-0.01, 1.01, float("nan"), float("inf"), True, "1.0"])
def test_verdict_rejects_invalid_confidence(confidence):
    with pytest.raises(ValidationError):
        Verdict(**verdict_data(confidence=confidence))


def test_supported_verdict_requires_evidence_but_abstention_does_not():
    with pytest.raises(ValidationError, match="evidence reference"):
        Verdict(**verdict_data(evidence_refs=[]))
    verdict = Verdict(
        **verdict_data(status="unverifiable", evidence_refs=[], reason="No causal evidence.")
    )
    assert verdict.status == "unverifiable"


@pytest.mark.parametrize("changes", [{"tier": 4}, {"status": "probably"}, {"reason": " "}])
def test_verdict_rejects_unknown_categories_or_missing_reason(changes):
    with pytest.raises(ValidationError):
        Verdict(**verdict_data(**changes))


def test_blocked_action_explains_its_gate_and_high_risk_needs_approval_state():
    with pytest.raises(ValidationError, match="require a reason"):
        Action(**action_data(gate_result="blocked"))
    with pytest.raises(ValidationError, match="explicit approval state"):
        Action(**action_data(risk_tier="high"))
    action = Action(
        **action_data(
            risk_tier="high",
            approval_state="pending",
            gate_result="blocked",
            gate_reasons=["Independent queries disagree."],
        )
    )
    assert action.approval_state == "pending"
    assert action.gate_result == "blocked"


def test_action_requires_evidence_and_json_serializable_payload():
    with pytest.raises(ValidationError):
        Action(**action_data(evidence_claim_ids=[]))
    with pytest.raises(ValidationError):
        Action(**action_data(payload={"unsupported": object()}))


@pytest.mark.parametrize(
    "changes",
    [
        {"expected": "faulty"},
        {"expected": "faulty", "mutation_type": "drop_filter"},
        {"expected": "faulty", "mutation_type": "drop_filter", "candidate_query": "SELECT 1"},
        {"expected": "correct", "mutation_type": "drop_filter"},
        {"expected": "correct", "candidate_query": "SELECT 2"},
    ],
)
def test_benchmark_rejects_inconsistent_mutation_metadata(changes):
    with pytest.raises(ValidationError):
        BenchmarkCase(**({"base_query": "SELECT 1"} | changes))


def test_faulty_benchmark_keeps_both_queries_and_outcome():
    case = BenchmarkCase(
        base_query="SELECT COUNT(DISTINCT customer_id) FROM orders",
        candidate_query="SELECT COUNT(customer_id) FROM orders",
        mutation_type="remove_distinct",
        expected="faulty",
        verifier_outcome="contradicted",
    )
    assert case.base_query != case.candidate_query


@pytest.mark.parametrize("model", [Run, QueryRecord, Claim, Verdict, Action, BenchmarkCase])
def test_contracts_export_json_schemas_with_no_unknown_properties(model):
    schema = model.model_json_schema()
    assert schema["additionalProperties"] is False
    json.dumps(schema, allow_nan=False)
