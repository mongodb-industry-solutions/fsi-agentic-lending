import json
from unittest.mock import MagicMock, patch

from routes import risk_assessment


def _evidence(status="ok", count=2):
    summary = None
    events = []
    if status == "ok":
        summary = {
            "count": count,
            "within_5km": count,
            "between_5_and_10km": 0,
            "nearest_distance_m": 100.0 if count else None,
            "earliest_year": 2016 if count else None,
            "most_recent_year": 2020 if count else None,
        }
    return {
        "status": status,
        "radius_km": 10,
        "since_year": 2016,
        "data_through_year": 2020,
        "summary": summary,
        "nearest_events": events,
    }


def _request(**overrides):
    values = {
        "address": "Schenectady, NY",
        "latitude": 42.8306,
        "longitude": -73.9016,
        "business_description": "A bakery seeking an expansion loan.",
    }
    values.update(overrides)
    return risk_assessment.RiskAssessmentRequest(**values)


def _model_report():
    return {
        "summary": "Summary",
        "business_overview": "Overview",
        "local_market": "Market",
        "environmental_flood": "Flood",
        "market_risk": "Moderate",
        "environmental_risk": "Elevated",
        "business_plan_risk": "Low",
        "overall_rating": "Moderate",
        "rating_rationale": "Rationale",
        "considerations": ["Verify insurance"],
        "closing_note": "Closing",
    }


def test_prompt_contains_authoritative_flood_evidence():
    prompt = risk_assessment._build_user_prompt(_request(), _evidence())

    assert "MongoDB $geoNear" in prompt
    assert '"count": 2' in prompt
    assert '"data_through_year": 2020' in prompt


def test_address_only_request_does_not_query_flood_collection():
    request = _request(address="New York, NY", latitude=None, longitude=None)
    with patch("routes.risk_assessment.flood_service.get_assessment_evidence") as query:
        assert risk_assessment._get_flood_evidence(request) is None
    query.assert_not_called()


def test_validated_and_fallback_reports_retain_flood_evidence():
    evidence = _evidence()
    report = risk_assessment._validate_report(_model_report(), evidence)
    assert report.flood_evidence.summary.count == 2

    fallback = risk_assessment._json_fallback_report("raw model text", evidence)
    assert fallback.flood_evidence.summary.count == 2


def test_unavailable_flood_data_does_not_block_assessment():
    llm = MagicMock()
    llm.predict_with_system.return_value = json.dumps(_model_report())
    with patch("routes.risk_assessment.get_llm", return_value=llm), patch(
        "routes.risk_assessment.flood_service.get_assessment_evidence",
        return_value=_evidence(status="unavailable"),
    ):
        report = risk_assessment._run_assessment(_request())

    assert report.overall_rating == "Moderate"
    assert report.flood_evidence.status == "unavailable"
    assert '"status": "unavailable"' in llm.predict_with_system.call_args.args[0]


def test_stream_includes_flood_step_and_compact_evidence():
    llm = MagicMock()
    llm.stream_messages.return_value = iter([json.dumps(_model_report())])
    with patch("routes.risk_assessment.get_llm", return_value=llm), patch(
        "routes.risk_assessment.flood_service.get_assessment_evidence",
        return_value=_evidence(),
    ):
        raw_events = list(risk_assessment._stream_assessment_events(_request()))

    events = [json.loads(line.removeprefix("data: ").strip()) for line in raw_events]
    steps = [event["key"] for event in events if event["type"] == "step"]
    assert steps == ["flood", "plan", "llm", "validate"]
    done = next(event for event in events if event["type"] == "done")
    assert done["report"]["flood_evidence"]["summary"]["count"] == 2


def test_flood_context_endpoint(client):
    context = {
        "status": "ok",
        "center": {"latitude": 42.8306, "longitude": -73.9016},
        "radius_km": 10,
        "since_year": 2016,
        "data_through_year": 2020,
        "summary": _evidence()["summary"],
        "events": [],
        "truncated": False,
    }
    with patch(
        "routes.risk_assessment.flood_service.get_flood_context",
        return_value=context,
    ):
        response = client.get(
            "/api/risk-assessment/flood-context?latitude=42.8306&longitude=-73.9016"
        )

    assert response.status_code == 200
    assert response.json()["summary"]["count"] == 2


def test_flood_context_endpoint_validates_coordinates(client):
    response = client.get(
        "/api/risk-assessment/flood-context?latitude=91&longitude=-73.9016"
    )
    assert response.status_code == 422


def test_flood_context_endpoint_returns_503_on_query_failure(client):
    with patch(
        "routes.risk_assessment.flood_service.get_flood_context",
        side_effect=risk_assessment.flood_service.FloodDataUnavailable(),
    ):
        response = client.get(
            "/api/risk-assessment/flood-context?latitude=42.8306&longitude=-73.9016"
        )
    assert response.status_code == 503
