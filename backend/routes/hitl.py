"""Human-in-the-Loop decision routes."""
import asyncio
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException
from langgraph.types import Command
from models.schemas import HITLDecisionRequest
from services import application_service
from db.mdb import get_db as _get_db
from db.mdb import coll
from db.storage_mapping import storage_filter, storage_key
from agents.graph import get_graph
from agents.pipeline.tools import log_agent_activity
from services.pipeline_lock import acquire_pipeline_lock as _acquire_pipeline_lock, release_pipeline_lock as _release_pipeline_lock

logger = logging.getLogger(__name__)
router = APIRouter(tags=["hitl"])


@router.get("/hitl/{app_id}/context")
async def get_hitl_context(app_id: str):
    """Get the HITL review package for an application."""
    app = application_service.get_application(app_id)
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")

    db = _get_db()

    # Get recent agent activity
    activity = await asyncio.to_thread(
        lambda: list(
            coll("agent_activity")
            .find(
                storage_filter("agent_activity", {"application_id": app_id}),
                {"_id": 0, "agent": 1, "action": 1, "detail": 1,
                 storage_key("agent_activity", "timestamp"): 1},
            )
            .sort("timestamp", -1)
            .limit(20)
        )
    )

    # Serialize timestamps
    for a in activity:
        if hasattr(a.get("timestamp"), "isoformat"):
            a["timestamp"] = a["timestamp"].isoformat()

    # Enrich with graph state if available (has risk metrics from underwriter)
    try:
        graph = get_graph()
        graph_state = await asyncio.to_thread(
            graph.get_state,
            {"configurable": {"thread_id": app_id}},
        )
        if graph_state and graph_state.values:
            vals = graph_state.values
            for key in ("risk_score", "risk_tier", "gds_ratio", "tds_ratio",
                         "stress_gds", "stress_tds", "decision_reasoning", "primary_credit_score",
                         "interest_rate"):
                if vals.get(key) is not None and not app.get(key):
                    app[key] = vals[key]
    except Exception as e:
        logger.debug(f"Graph state not available for {app_id}: {e}")

    return {
        "application": app,
        "activity_trail": activity,
    }


def _has_pending_interrupt(graph_state) -> bool:
    """Return whether a graph snapshot is paused at a HITL interrupt."""
    return any(
        getattr(task, "interrupts", ())
        for task in getattr(graph_state, "tasks", ())
    )


def _decision_response(app_id: str, app: dict, graph_state, detail: str) -> dict:
    """Build a response from the resumed outcome, not the requested action."""
    values = getattr(graph_state, "values", {}) or {}
    hitl_pending = _has_pending_interrupt(graph_state)
    status = "review" if hitl_pending else (app.get("status") or "processing")
    decision = values.get("decision")
    if not decision:
        decision = {
            "approved": "approve",
            "declined": "decline",
            "review": "escalate",
        }.get(status)
    return {
        "application_id": app_id,
        "status": status,
        "decision": decision,
        "hitl_pending": hitl_pending,
        "status_detail": app.get("status_detail") or values.get("decision_reasoning") or detail,
        "loan_amount": app.get("loan_amount"),
        "down_payment": app.get("down_payment"),
        "interest_rate": app.get("interest_rate") if app.get("interest_rate") is not None else values.get("interest_rate"),
        # Compatibility for existing consumers of the original response.
        "detail": detail,
    }


async def _record_applied_decision(app_id: str, req: HITLDecisionRequest, outcome: dict):
    """Append an audit record only after a decision was actually applied."""
    await asyncio.to_thread(
        coll("hitl_audit").insert_one,
        {
            "application_id": app_id,
            "officer_id": req.officer_id,
            "action": req.action,
            "notes": req.officer_notes,
            "conditions": req.conditions,
            "overrides": req.overrides.model_dump(exclude_none=True),
            "applied": True,
            "result_status": outcome.get("status"),
            "result_decision": outcome.get("decision"),
            "timestamp": datetime.now(timezone.utc),
        },
    )


@router.post("/hitl/{app_id}/decision")
async def submit_hitl_decision(app_id: str, req: HITLDecisionRequest):
    """Resume HITL and return the actual underwriting/review outcome."""
    detail = f"Officer decision: {req.action}"
    if req.officer_notes:
        detail += f" — {req.officer_notes}"

    app = application_service.get_application(app_id)
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")

    overrides = req.overrides.model_dump(exclude_none=True)
    if req.action != "modify_and_continue" and overrides:
        raise HTTPException(
            status_code=422,
            detail="Loan or rate overrides require modify_and_continue",
        )
    if req.action == "modify_and_continue" and overrides.get("loan_amount") is not None:
        purchase_price = app.get("purchase_price") or 0
        loan_amount = overrides["loan_amount"]
        if purchase_price <= 0 or loan_amount > purchase_price:
            raise HTTPException(
                status_code=422,
                detail="loan_amount must be greater than zero and no more than purchase_price",
            )

    graph = get_graph()
    if not _acquire_pipeline_lock(app_id):
        raise HTTPException(status_code=409, detail="Pipeline already running for this application")

    try:
        # Validation, resume, and outcome reads are one critical section. A
        # second request cannot resume a stale interrupt or change the outcome
        # between our final graph read and audit attribution.
        graph_state = await asyncio.to_thread(
            graph.get_state,
            {"configurable": {"thread_id": app_id}},
        )
        if not _has_pending_interrupt(graph_state):
            # Only fixed seed applications may use the direct approve/decline
            # demo fallback. Dynamic stale/completed applications are rejected.
            is_seed_app = bool(app.get("seed_complete")) or app_id in application_service.SEED_APPLICATION_IDS.values()
            if not is_seed_app or req.action == "modify_and_continue" or overrides:
                raise HTTPException(
                    status_code=409,
                    detail="No pending HITL checkpoint is available for this decision",
                )

            new_status = "approved" if req.action == "approve" else "declined"
            logger.warning(f"No pending interrupt for {app_id} — applying decision directly")
            updated = application_service.update_application_status(app_id, new_status, detail)
            if not updated:
                raise HTTPException(status_code=409, detail="Decision could not be persisted")
            log_agent_activity(
                app_id,
                "hitl_gate",
                "direct_decision",
                f"No graph checkpoint — officer decision applied directly: {req.action}. {req.officer_notes or ''}",
            )
            refreshed = application_service.get_application(app_id)
            if not refreshed:
                raise HTTPException(status_code=410, detail="Application no longer exists after decision")
            outcome = _decision_response(app_id, refreshed, graph_state, detail)
            outcome["decision"] = req.action
        else:
            await asyncio.to_thread(
                graph.invoke,
                Command(resume={
                    "action": req.action,
                    "notes": req.officer_notes,
                    "conditions": req.conditions,
                    "overrides": overrides,
                    "officer_id": req.officer_id,
                }),
                {"configurable": {"thread_id": app_id}},
            )
            graph_state = await asyncio.to_thread(
                graph.get_state,
                {"configurable": {"thread_id": app_id}},
            )
            refreshed = application_service.get_application(app_id)
            if not refreshed:
                raise HTTPException(status_code=410, detail="Application no longer exists after HITL resume")
            outcome = _decision_response(app_id, refreshed, graph_state, detail)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"LangGraph resume failed for {app_id}: {e}")
        application_service.update_application_status(app_id, "hitl_error", f"Graph resume failed: {str(e)[:200]}")
        log_agent_activity(app_id, "hitl_gate", "resume_failed", f"Graph resume error: {str(e)[:200]}")
        raise HTTPException(status_code=500, detail=f"HITL resume failed: {str(e)[:200]}")
    finally:
        _release_pipeline_lock(app_id)

    await _record_applied_decision(app_id, req, outcome)
    return outcome
