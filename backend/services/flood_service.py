"""Historical flood evidence for the Business Loan Risk Assessor.

MongoDB owns the radius search. The summary covers every matching report while
the map receives a bounded set of nearest markers, keeping responses small
without understating the number of matches.
"""
import logging
from typing import Any, Optional

from db.mdb import coll

logger = logging.getLogger(__name__)

FLOOD_RADIUS_KM = 10
FLOOD_SINCE_YEAR = 2016
FLOOD_DATA_THROUGH_YEAR = 2020
MAP_EVENT_LIMIT = 200
ASSESSMENT_EVENT_LIMIT = 5


class FloodDataUnavailable(Exception):
    """Raised when the historical flood collection cannot be queried."""


def _optional_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _event(document: dict) -> Optional[dict]:
    coordinates = (document.get("COORD") or {}).get("coordinates") or []
    if len(coordinates) != 2:
        return None
    try:
        longitude = float(coordinates[0])
        latitude = float(coordinates[1])
        distance = float(document["distance_m"])
        event_id = int(document["ID"])
        year = int(document["year"])
    except (KeyError, TypeError, ValueError):
        return None

    damage = document.get("DAMAGE")
    return {
        "id": event_id,
        "year": year,
        "latitude": latitude,
        "longitude": longitude,
        "distance_m": round(distance, 1),
        "state": _optional_text(document.get("STATE")),
        "location": _optional_text(document.get("LOCATION")),
        "damage": float(damage) if damage is not None else None,
        "cause": _optional_text(document.get("CAUSE")),
        "source": _optional_text(document.get("SOURCE")),
        "source_db": _optional_text(document.get("SOURCE_DB")),
        "source_id": _optional_text(document.get("SOURCE_ID")),
    }


def get_flood_context(latitude: float, longitude: float) -> dict:
    """Return a 10 km flood summary and up to 200 nearest historical reports.

    ``$facet`` calculates summary metrics before the marker limit is applied.
    The year predicate lives in ``$geoNear.query`` so older records are excluded
    from the geospatial search itself.
    """
    pipeline = [
        {
            "$geoNear": {
                "near": {
                    "type": "Point",
                    "coordinates": [longitude, latitude],
                },
                "distanceField": "distance_m",
                "spherical": True,
                "maxDistance": FLOOD_RADIUS_KM * 1000,
                "query": {"year": {"$gte": FLOOD_SINCE_YEAR}},
            }
        },
        {
            "$project": {
                "_id": 0,
                "ID": 1,
                "year": 1,
                "COORD": 1,
                "distance_m": 1,
                "STATE": 1,
                "LOCATION": 1,
                "DAMAGE": 1,
                "CAUSE": 1,
                "SOURCE": 1,
                "SOURCE_DB": 1,
                "SOURCE_ID": 1,
            }
        },
        {
            "$facet": {
                "summary": [
                    {
                        "$group": {
                            "_id": None,
                            "count": {"$sum": 1},
                            "within_5km": {
                                "$sum": {
                                    "$cond": [
                                        {"$lte": ["$distance_m", 5000]},
                                        1,
                                        0,
                                    ]
                                }
                            },
                            "nearest_distance_m": {"$min": "$distance_m"},
                            "earliest_year": {"$min": "$year"},
                            "most_recent_year": {"$max": "$year"},
                        }
                    }
                ],
                "events": [
                    {"$sort": {"distance_m": 1, "year": -1, "ID": 1}},
                    {"$limit": MAP_EVENT_LIMIT},
                ],
            }
        },
    ]

    try:
        result = list(coll("flood_events").aggregate(pipeline))
    except Exception as exc:
        logger.error("Historical flood geospatial query failed: %s", exc)
        raise FloodDataUnavailable("Historical flood data is unavailable") from exc

    facets = result[0] if result else {}
    raw_summary = facets.get("summary") or []
    raw_summary = raw_summary[0] if raw_summary else {}
    count = int(raw_summary.get("count", 0))
    within_5km = int(raw_summary.get("within_5km", 0))
    nearest = raw_summary.get("nearest_distance_m")
    summary = {
        "count": count,
        "within_5km": within_5km,
        "between_5_and_10km": count - within_5km,
        "nearest_distance_m": round(float(nearest), 1) if nearest is not None else None,
        "earliest_year": raw_summary.get("earliest_year"),
        "most_recent_year": raw_summary.get("most_recent_year"),
    }
    events = [
        event
        for event in (_event(document) for document in facets.get("events") or [])
        if event is not None
    ]
    return {
        "status": "ok",
        "center": {"latitude": latitude, "longitude": longitude},
        "radius_km": FLOOD_RADIUS_KM,
        "since_year": FLOOD_SINCE_YEAR,
        "data_through_year": FLOOD_DATA_THROUGH_YEAR,
        "summary": summary,
        "events": events,
        "truncated": count > len(events),
    }


def get_assessment_evidence(latitude: float, longitude: float) -> dict:
    """Return compact flood evidence suitable for prompts and follow-up Q&A."""
    try:
        context = get_flood_context(latitude, longitude)
    except FloodDataUnavailable:
        return {
            "status": "unavailable",
            "radius_km": FLOOD_RADIUS_KM,
            "since_year": FLOOD_SINCE_YEAR,
            "data_through_year": FLOOD_DATA_THROUGH_YEAR,
            "summary": None,
            "nearest_events": [],
        }

    return {
        "status": "ok",
        "radius_km": context["radius_km"],
        "since_year": context["since_year"],
        "data_through_year": context["data_through_year"],
        "summary": context["summary"],
        "nearest_events": context["events"][:ASSESSMENT_EVENT_LIMIT],
    }
