from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from fastapi import HTTPException

from agents.pipeline.hitl_gate import hitl_gate
from agents.pipeline.supervisor import supervisor_node
from agents.pipeline.underwriter import (
    _calculate_mortgage_payment,
    calculate_gds_tds,
    underwriter_node,
)
from agents.state import make_initial_state
from models.schemas import HITLDecisionRequest, HITLOverrides
from routes.hitl import _decision_response, submit_hitl_decision


def _modify_decision():
    return {
        "action": "modify_and_continue",
        "notes": "Lower the amount",
        "conditions": [],
        "officer_id": "officer-001",
        "overrides": {"loan_amount": 250000, "rate": 5.75},
    }


def test_modify_persists_coherent_terms_and_clears_assessment():
    state = make_initial_state("APP-MARCUS")
    state.update({
        "risk_score": 25,
        "risk_tier": "A",
        "gds_ratio": 0.3,
        "tds_ratio": 0.4,
        "stress_gds": 0.31,
        "stress_tds": 0.41,
        "structured_analysis": {"recommended_action": "approve"},
        "documents_verified": True,
        "credit_pulled": True,
        "gather_attempts": 1,
    })
    update_result = MagicMock(matched_count=1)
    applications = MagicMock()
    applications.update_one.return_value = update_result

    with patch("agents.pipeline.hitl_gate.interrupt", return_value=_modify_decision()), \
         patch("agents.pipeline.hitl_gate.get_application_summary", return_value={"purchase_price": 875000}), \
         patch("agents.pipeline.hitl_gate.get_officer_display", return_value="Curtis Dean"), \
         patch("agents.pipeline.hitl_gate.log_agent_activity"), \
         patch("agents.pipeline.hitl_gate.update_application_status"), \
         patch("db.mdb.coll", return_value=applications):
        updates = hitl_gate(state)

    assert updates["interest_rate"] == 0.0575
    assert updates["risk_score"] is None
    assert updates["risk_tier"] is None
    assert updates["gds_ratio"] is None
    assert updates["tds_ratio"] is None
    assert updates["stress_gds"] is None
    assert updates["structured_analysis"] is None
    assert updates["documents_verified"] is False
    assert updates["credit_pulled"] is False
    assert updates["gather_attempts"] == 0
    assert updates["officer_final_decision"] is None

    query, update = applications.update_one.call_args.args
    assert query == {"loansId": "APP-MARCUS"}
    assert update["$unset"] == {
        "assessment": "",
        "recommendedAction": "",
        "recommendationReason": "",
        "recommendationConfidence": "",
        "recommendedConditions": "",
    }
    assert update["$set"] == {
        "loanAmount": 250000,
        "downPayment": 625000,
        "interestRate": 0.0575,
    }


def test_modify_fails_when_application_update_matches_no_record():
    applications = MagicMock()
    applications.update_one.return_value = MagicMock(matched_count=0)
    with patch("agents.pipeline.hitl_gate.interrupt", return_value=_modify_decision()), \
         patch("agents.pipeline.hitl_gate.get_application_summary", return_value={"purchase_price": 875000}), \
         patch("agents.pipeline.hitl_gate.log_agent_activity"), \
         patch("db.mdb.coll", return_value=applications), \
         pytest.raises(ValueError, match="matched no record"):
        hitl_gate(make_initial_state("APP-MISSING"))


def test_underwriter_uses_application_rate_and_self_reported_debt():
    rate = 0.0575
    agg = {
        "loan_amount": 250000,
        "purchase_price": 875000,
        "ltv": 250000 / 875000 * 100,
        "risk_score": 50,
        "primary_credit_score": 784,
        "co_credit_score": 761,
        "doc_count": 3,
    }
    app = {
        "loan_amount": 250000,
        "purchase_price": 875000,
        "interest_rate": rate,
        "income_summary": {"combined_gross": 222700},
        "property": {"annual_tax": 6815},
        "existing_monthly_debt": 1771,
    }

    class OfflineLLM:
        def converse_with_tools(self, **kwargs):
            raise RuntimeError("LLM disabled for deterministic test")

    with patch("agents.pipeline.underwriter.run_risk_aggregation", return_value=agg), \
         patch("agents.pipeline.underwriter.get_application_summary", return_value=app), \
         patch("agents.pipeline.underwriter.get_credit_reports", return_value=[]), \
         patch("agents.pipeline.underwriter.search_policies", return_value=[]), \
         patch("agents.pipeline.underwriter.get_llm", return_value=OfflineLLM()), \
         patch("agents.pipeline.underwriter.log_agent_activity"), \
         patch("agents.pipeline.underwriter.create_intervention", return_value=True), \
         patch("agents.pipeline.underwriter.update_application_status"), \
         patch("agents.pipeline.underwriter.coll", return_value=MagicMock()):
        result = underwriter_node(make_initial_state("APP-MARCUS"))

    payment = _calculate_mortgage_payment(250000, rate)
    expected_gds, expected_tds = calculate_gds_tds(
        payment, round(6815 / 12), 250, 1771, 222700 / 12,
    )
    assert result["interest_rate"] == rate
    assert result["gds_ratio"] == round(expected_gds, 4)
    assert result["tds_ratio"] == round(expected_tds, 4)
    assert result["decision"] == "escalate"
    assert "property value $875,000 exceeds $500,000" in result["decision_reasoning"]


def test_invalid_graph_rate_falls_back_to_valid_application_rate():
    agg = {
        "loan_amount": 250000, "purchase_price": 875000, "ltv": 28.57,
        "risk_score": 50, "primary_credit_score": 784, "co_credit_score": 761,
    }
    app = {
        "loan_amount": 250000, "purchase_price": 875000, "interest_rate": 0.0575,
        "income_summary": {"combined_gross": 222700}, "property": {"annual_tax": 6815},
        "existing_monthly_debt": 1771,
    }

    class OfflineLLM:
        def converse_with_tools(self, **kwargs):
            raise RuntimeError("offline")

    state = make_initial_state("APP-MARCUS")
    state["interest_rate"] = 5.75  # Legacy percent-shaped invalid decimal value.
    with patch("agents.pipeline.underwriter.run_risk_aggregation", return_value=agg), \
         patch("agents.pipeline.underwriter.get_application_summary", return_value=app), \
         patch("agents.pipeline.underwriter.get_credit_reports", return_value=[]), \
         patch("agents.pipeline.underwriter.search_policies", return_value=[]), \
         patch("agents.pipeline.underwriter.get_llm", return_value=OfflineLLM()), \
         patch("agents.pipeline.underwriter.log_agent_activity"), \
         patch("agents.pipeline.underwriter.create_intervention", return_value=True), \
         patch("agents.pipeline.underwriter.update_application_status"), \
         patch("agents.pipeline.underwriter.coll", return_value=MagicMock()):
        result = underwriter_node(state)
    assert result["interest_rate"] == 0.0575


def test_suggest_mode_does_not_regate_final_officer_approval():
    state = make_initial_state("APP-SUGGEST", "suggest")
    state.update({
        "documents_verified": True,
        "credit_pulled": True,
        "risk_score": 25,
        "decision": "approve",
        "officer_final_decision": "approve",
    })
    with patch("agents.pipeline.supervisor.log_agent_activity"):
        result = supervisor_node(state)
    assert result["current_agent"] == "complete"


def test_suggest_mode_auto_approve_recommendation_persists_review():
    agg = {
        "loan_amount": 250000, "purchase_price": 400000, "ltv": 62.5,
        "risk_score": 50, "primary_credit_score": 784, "co_credit_score": 761,
    }
    app = {
        "loan_amount": 250000, "purchase_price": 400000,
        "income_summary": {"combined_gross": 222700}, "property": {"annual_tax": 6815},
        "existing_monthly_debt": 1771,
    }

    class OfflineLLM:
        def converse_with_tools(self, **kwargs):
            raise RuntimeError("offline")

    state = make_initial_state("APP-SUGGEST", "suggest")
    with patch("agents.pipeline.underwriter.run_risk_aggregation", return_value=agg), \
         patch("agents.pipeline.underwriter.get_application_summary", return_value=app), \
         patch("agents.pipeline.underwriter.get_credit_reports", return_value=[]), \
         patch("agents.pipeline.underwriter.search_policies", return_value=[]), \
         patch("agents.pipeline.underwriter.get_llm", return_value=OfflineLLM()), \
         patch("agents.pipeline.underwriter.log_agent_activity"), \
         patch("agents.pipeline.underwriter.create_intervention", return_value=True), \
         patch("agents.pipeline.underwriter.update_application_status") as update_status, \
         patch("agents.pipeline.underwriter.coll", return_value=MagicMock()):
        result = underwriter_node(state)
    assert result["decision"] == "approve"
    assert update_status.call_args.args[:2] == ("APP-SUGGEST", "review")


class _Graph:
    def __init__(self, pending=True):
        self.pending = pending
        self.invoke = MagicMock()

    def get_state(self, _config):
        tasks = (SimpleNamespace(interrupts=(object(),)),) if self.pending else ()
        return SimpleNamespace(
            tasks=tasks,
            values={"decision": "escalate", "interest_rate": 0.0575},
        )


def test_pending_interrupt_forces_review_even_if_stored_status_is_approved():
    graph_state = SimpleNamespace(
        tasks=(SimpleNamespace(interrupts=(object(),)),),
        values={"decision": "approve"},
    )
    result = _decision_response(
        "APP-SUGGEST",
        {"status": "approved", "status_detail": "Awaiting confirmation"},
        graph_state,
        "detail",
    )
    assert result["status"] == "review"
    assert result["hitl_pending"] is True


def _request():
    return HITLDecisionRequest(
        action="modify_and_continue",
        officer_id="officer-001",
        officer_notes="Lower amount",
        conditions=[],
        overrides=HITLOverrides(loan_amount=250000, rate=5.75),
    )


@pytest.mark.asyncio
async def test_resume_returns_actual_second_hitl_outcome():
    initial = {"application_id": "APP-MARCUS", "purchase_price": 875000, "status": "review"}
    refreshed = {
        **initial,
        "status": "review",
        "status_detail": "Purchase price still requires review",
        "loan_amount": 250000,
        "down_payment": 625000,
        "interest_rate": 0.0575,
    }
    graph = _Graph(pending=True)
    audit = AsyncMock()
    get_app = MagicMock(side_effect=[initial, refreshed])
    release = MagicMock()
    ordered = MagicMock()
    ordered.attach_mock(get_app, "get_app")
    ordered.attach_mock(release, "release")
    with patch("routes.hitl.application_service.get_application", new=get_app), \
         patch("routes.hitl.get_graph", return_value=graph), \
         patch("routes.hitl._acquire_pipeline_lock", return_value=True), \
         patch("routes.hitl._release_pipeline_lock", new=release), \
         patch("routes.hitl._record_applied_decision", new=audit):
        result = await submit_hitl_decision("APP-MARCUS", _request())

    assert graph.invoke.called
    assert result["status"] == "review"
    assert result["decision"] == "escalate"
    assert result["hitl_pending"] is True
    assert result["status_detail"] == "Purchase price still requires review"
    assert result["loan_amount"] == 250000
    assert result["down_payment"] == 625000
    assert result["interest_rate"] == 0.0575
    assert ordered.mock_calls[-2:] == [
        call.get_app("APP-MARCUS"),
        call.release("APP-MARCUS"),
    ]
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_approve_rejects_silent_term_overrides():
    request = HITLDecisionRequest(
        action="approve",
        officer_id="officer-001",
        overrides=HITLOverrides(rate=5.75),
    )
    with patch(
        "routes.hitl.application_service.get_application",
        return_value={"application_id": "APP-MARCUS", "purchase_price": 875000},
    ), pytest.raises(HTTPException) as exc:
        await submit_hitl_decision("APP-MARCUS", request)
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_modify_rejects_amount_above_purchase_price_before_graph_resume():
    request = _request()
    request.overrides.loan_amount = 900000
    with patch(
        "routes.hitl.application_service.get_application",
        return_value={"application_id": "APP-MARCUS", "purchase_price": 875000},
    ), pytest.raises(HTTPException) as exc:
        await submit_hitl_decision("APP-MARCUS", request)
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_modify_without_checkpoint_is_rejected_without_audit():
    graph = _Graph(pending=False)
    audit = AsyncMock()
    with patch(
        "routes.hitl.application_service.get_application",
        return_value={"application_id": "APP-MARCUS", "purchase_price": 875000, "status": "approved"},
    ), patch("routes.hitl.get_graph", return_value=graph), \
         patch("routes.hitl._record_applied_decision", new=audit), \
         pytest.raises(HTTPException) as exc:
        await submit_hitl_decision("APP-MARCUS", _request())

    assert exc.value.status_code == 409
    assert not graph.invoke.called
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_dynamic_approve_without_checkpoint_is_rejected():
    graph = _Graph(pending=False)
    request = HITLDecisionRequest(action="approve", officer_id="officer-001")
    with patch(
        "routes.hitl.application_service.get_application",
        return_value={"application_id": "APP-DYNAMIC", "status": "approved"},
    ), patch("routes.hitl.get_graph", return_value=graph), \
         patch("routes.hitl.application_service.update_application_status") as update_status, \
         pytest.raises(HTTPException) as exc:
        await submit_hitl_decision("APP-DYNAMIC", request)

    assert exc.value.status_code == 409
    update_status.assert_not_called()
