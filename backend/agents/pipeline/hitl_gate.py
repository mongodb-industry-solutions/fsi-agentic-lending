"""HITL gate — pauses execution for officer review via LangGraph interrupt()."""
import logging
from langgraph.types import interrupt

from agents.state import LendFlowState
from agents.pipeline.tools import get_application_summary, log_agent_activity, update_application_status
from services.officer_service import get_officer_display

logger = logging.getLogger(__name__)


def hitl_gate(state: LendFlowState, **kwargs) -> dict:
    """HITL gate — pauses execution for officer review via LangGraph interrupt()."""
    app_id = state["application_id"]

    review_package = {
        "application_id": app_id,
        "risk_score": state.get("risk_score"),
        "risk_tier": state.get("risk_tier"),
        "gds_ratio": state.get("gds_ratio"),
        "tds_ratio": state.get("tds_ratio"),
        "decision_reasoning": state.get("decision_reasoning", ""),
        "policy_citations": state.get("policy_citations", []),
    }

    log_agent_activity(app_id, "hitl_gate", "interrupt", f"Execution paused — awaiting officer decision. Risk: {state.get('risk_score')}/100 ({state.get('risk_tier')})")

    decision = interrupt(review_package)

    if not isinstance(decision, dict):
        decision = {}
    action = decision.get("action")
    if action not in ("approve", "decline", "modify_and_continue"):
        log_agent_activity(app_id, "hitl_gate", "invalid_action", f"Received: {action}")
        decision = interrupt({**review_package, "error": f"Invalid action: {action}"})
        action = decision.get("action", "decline")

    notes = decision.get("notes", "")
    overrides = decision.get("overrides", {})

    state_updates = {
        "decision": action if action != "modify_and_continue" else None,
        "officer_notes": notes,
        "officer_final_decision": action if action in ("approve", "decline") else None,
    }

    pending = state.get("pending_node")
    if pending:
        approved = list(state.get("hitl_approved_nodes", []))
        approved.append(pending)
        state_updates["hitl_approved_nodes"] = approved
        state_updates["pending_node"] = None

    if action == "modify_and_continue":
        state_updates.update({
            "gds_ratio": None,
            "tds_ratio": None,
            "risk_score": None,
            "risk_tier": None,
            "policy_citations": [],
            "structured_analysis": None,
            "decision": None,
            "decision_reasoning": "",
            "stress_gds": None,
            "stress_tds": None,
            "stress_rate": None,
            "officer_final_decision": None,
            # Always reset gather flags so supervisor re-gathers fresh data.
            "documents_verified": False,
            "credit_pulled": False,
            "gather_attempts": 0,
        })
        # Preserve hitl_approved_nodes to avoid re-gating already-approved nodes.

    if overrides.get("risk_tier"):
        if overrides["risk_tier"] in ("A", "B+", "B", "C", "D"):
            state_updates["risk_tier"] = overrides["risk_tier"]
        else:
            log_agent_activity(app_id, "hitl_gate", "invalid_override", f"Invalid risk_tier override: {overrides['risk_tier']}")

    if action == "modify_and_continue":
        _persist = {}
        loan_override = overrides.get("loan_amount")
        rate_override = overrides.get("rate")

        if loan_override is not None:
            valid_amount = (
                isinstance(loan_override, (int, float))
                and not isinstance(loan_override, bool)
                and loan_override > 0
            )
            purchase_price = None
            if valid_amount:
                purchase_price = get_application_summary(app_id).get("purchase_price")
            if (valid_amount and isinstance(purchase_price, (int, float))
                    and not isinstance(purchase_price, bool)
                    and loan_override <= purchase_price):
                _persist["loan_amount"] = loan_override
                _persist["down_payment"] = purchase_price - loan_override
            else:
                log_agent_activity(
                    app_id, "hitl_gate", "invalid_override",
                    f"Invalid loan_amount override: {loan_override}; purchase_price={purchase_price}",
                )
                raise ValueError("loan_amount must be greater than zero and no more than purchase_price")

        if (isinstance(rate_override, (int, float))
                and not isinstance(rate_override, bool) and rate_override > 0):
            # The API accepts percent; graph state and application storage use decimal.
            _persist["interest_rate"] = rate_override / 100
        elif rate_override is not None:
            log_agent_activity(app_id, "hitl_gate", "invalid_override", f"Invalid rate override: {rate_override}")

        _adjustments = []
        from db.mdb import coll
        from db.storage_mapping import storage_key
        update = {"$unset": {
            "assessment": "",
            "recommendedAction": "",
            "recommendationReason": "",
            "recommendationConfidence": "",
            "recommendedConditions": "",
        }}
        if _persist:
            update["$set"] = {
                storage_key("applications", field): value
                for field, value in _persist.items()
            }
        result = coll("applications").update_one(
            {storage_key("applications", "application_id"): app_id},
            update,
        )
        if result.matched_count != 1:
            log_agent_activity(
                app_id, "hitl_gate", "persistence_error",
                "Application not found; officer overrides were not applied.",
            )
            raise ValueError(f"Cannot re-underwrite {app_id}: application update matched no record")

        if "loan_amount" in _persist:
            _adjustments.append(f"loan to ${loan_override:,.0f}")
        if "interest_rate" in _persist:
            state_updates["interest_rate"] = _persist["interest_rate"]
            _adjustments.append(f"rate to {rate_override:.3f}%")
            log_agent_activity(
                app_id, "hitl_gate", "rate_override",
                f"Officer set the quoted rate to {rate_override:.3f}%.",
            )

        if _adjustments:
            state_updates["decision_reasoning"] = (
                f"Re-underwriting: officer adjusted {' and '.join(_adjustments)}"
            )

    officer_id = decision.get("officer_id", "unknown")
    officer_display = get_officer_display(officer_id)
    new_status = "approved" if action == "approve" else ("processing" if action == "modify_and_continue" else "declined")
    log_agent_activity(app_id, "hitl_gate", "resume", f"{officer_display}: {action}. {notes}")
    _status_detail = {
        "approve": f"Approved by {officer_display}.",
        "decline": f"Declined by {officer_display}.",
        "modify_and_continue": f"{officer_display} requested changes; application returned to processing.",
    }.get(action, f"Officer action ({officer_display}): {action}.")
    update_application_status(app_id, new_status, f"{_status_detail} {notes}".strip())

    return state_updates
