from unittest.mock import MagicMock, patch

import pytest

from services import flood_service


def _raw_event(event_id=109309, distance=0.0, year=2016):
    return {
        "ID": event_id,
        "year": year,
        "COORD": {"type": "Point", "coordinates": [-73.9016, 42.8306]},
        "distance_m": distance,
        "STATE": "NEW YORK",
        "LOCATION": "SCHENECTADY",
        "DAMAGE": 0,
        "CAUSE": "heavy rain",
        "SOURCE": "NWS Employee",
        "SOURCE_DB": "NOAA Storm report",
        "SOURCE_ID": "645735",
    }


def test_geo_near_pipeline_and_summary_cover_all_matches():
    collection = MagicMock()
    collection.aggregate.return_value = iter([
        {
            "summary": [{
                "count": 250,
                "within_5km": 100,
                "nearest_distance_m": 12.345,
                "earliest_year": 2016,
                "most_recent_year": 2020,
            }],
            "events": [_raw_event()],
        }
    ])

    with patch("services.flood_service.coll", return_value=collection):
        context = flood_service.get_flood_context(42.8306, -73.9016)

    pipeline = collection.aggregate.call_args.args[0]
    geo_near = pipeline[0]["$geoNear"]
    assert geo_near["near"]["coordinates"] == [-73.9016, 42.8306]
    assert geo_near["maxDistance"] == 10_000
    assert geo_near["spherical"] is True
    assert geo_near["query"] == {"year": {"$gte": 2016}}
    assert pipeline[2]["$facet"]["events"][1]["$limit"] == 200

    assert context["summary"] == {
        "count": 250,
        "within_5km": 100,
        "between_5_and_10km": 150,
        "nearest_distance_m": 12.3,
        "earliest_year": 2016,
        "most_recent_year": 2020,
    }
    assert context["events"][0]["id"] == 109309
    assert context["events"][0]["distance_m"] == 0.0
    assert context["truncated"] is True


def test_zero_matches_is_success_not_unavailable():
    collection = MagicMock()
    collection.aggregate.return_value = iter([])
    with patch("services.flood_service.coll", return_value=collection):
        context = flood_service.get_flood_context(0, 0)

    assert context["status"] == "ok"
    assert context["summary"]["count"] == 0
    assert context["summary"]["nearest_distance_m"] is None
    assert context["events"] == []
    assert context["truncated"] is False


def test_query_failure_is_explicitly_unavailable():
    collection = MagicMock()
    collection.aggregate.side_effect = RuntimeError("MongoDB unavailable")
    with patch("services.flood_service.coll", return_value=collection):
        with pytest.raises(flood_service.FloodDataUnavailable):
            flood_service.get_flood_context(42.8, -73.9)
        evidence = flood_service.get_assessment_evidence(42.8, -73.9)

    assert evidence["status"] == "unavailable"
    assert evidence["summary"] is None
    assert evidence["nearest_events"] == []


def test_assessment_evidence_is_limited_to_five_events():
    collection = MagicMock()
    collection.aggregate.return_value = iter([
        {
            "summary": [{
                "count": 8,
                "within_5km": 8,
                "nearest_distance_m": 0,
                "earliest_year": 2016,
                "most_recent_year": 2020,
            }],
            "events": [_raw_event(event_id=100 + i, distance=i) for i in range(8)],
        }
    ])
    with patch("services.flood_service.coll", return_value=collection):
        evidence = flood_service.get_assessment_evidence(42.8, -73.9)

    assert evidence["status"] == "ok"
    assert evidence["summary"]["count"] == 8
    assert len(evidence["nearest_events"]) == 5
