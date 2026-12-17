"""Focused regressions for session-scoped reset and missing application reads."""
import copy
import hashlib
import json
import logging
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from db.storage_mapping import from_storage, to_storage


# ---------------------------------------------------------------------------
# HTTP behavior
# ---------------------------------------------------------------------------


def test_demo_reset_requires_session_and_confirmation(client, monkeypatch):
    import routes.applications as applications_route

    reset = MagicMock(return_value={"deleted_applications": 0})
    monkeypatch.setattr(applications_route.application_service, "reset_all_demo_data", reset)
    validate = MagicMock(side_effect=lambda _session_id, token: token == "server-issued-token")
    revoke = MagicMock()
    monkeypatch.setattr(applications_route.demo_session_service, "validate_reset_credential", validate)
    monkeypatch.setattr(applications_route.demo_session_service, "revoke_reset_credential", revoke)

    missing_session = client.post("/api/demo/reset", json={}, headers={"X-Demo-Reset": "confirm"})
    assert missing_session.status_code == 422

    invalid_session = client.post(
        "/api/demo/reset",
        json={"demo_session_id": "../all-sessions"},
        headers={"X-Demo-Reset": "confirm"},
    )
    assert invalid_session.status_code == 422

    missing_confirmation = client.post(
        "/api/demo/reset", json={"demo_session_id": "session-alpha-0001"}
    )
    assert missing_confirmation.status_code == 400
    reset.assert_not_called()

    unauthorized = client.post(
        "/api/demo/reset",
        json={"demo_session_id": "session-alpha-0001"},
        headers={"X-Demo-Reset": "confirm"},
    )
    assert unauthorized.status_code == 403
    reset.assert_not_called()

    client.cookies.set("lendflow_demo_reset", "server-issued-token")
    response = client.post(
        "/api/demo/reset",
        json={"demo_session_id": "session-alpha-0001"},
        headers={"X-Demo-Reset": "confirm"},
    )
    assert response.status_code == 200
    validate.assert_called_with("session-alpha-0001", "server-issued-token")
    revoke.assert_called_once_with("session-alpha-0001", "server-issued-token")
    reset.assert_called_once_with("session-alpha-0001")


def test_documents_missing_parent_is_404(client, mock_db):
    mock_db["applications"].find_one.return_value = None

    response = client.get("/api/applications/APP-MISSING1/documents")

    assert response.status_code == 404
    mock_db["documents"].find.assert_not_called()


def test_documents_existing_empty_parent_is_200_empty_list(client, mock_db):
    mock_db["applications"].find_one.return_value = {"_id": "existing"}
    cursor = MagicMock()
    cursor.sort.return_value = iter([])
    mock_db["documents"].find.return_value = cursor

    response = client.get("/api/applications/APP-EMPTY1/documents")

    assert response.status_code == 200
    assert response.json() == []


def test_status_missing_application_is_404_upfront(client, mock_db):
    mock_db["applications"].find_one.return_value = None

    response = client.get("/api/applications/APP-MISSING1/status")

    assert response.status_code == 404
    mock_db["applications"].watch.assert_not_called()


async def test_status_stream_closes_when_application_is_deleted(monkeypatch):
    """Polling fallback must terminate rather than poll a deleted parent forever."""
    import routes.applications as applications_route

    stored = to_storage("applications", {
        "application_id": "APP-DELETE1",
        "status": "submitted",
        "status_detail": "Application received",
    })
    applications = MagicMock()
    applications.find_one.side_effect = [stored, None]
    applications.watch.side_effect = RuntimeError("change streams unavailable")
    monkeypatch.setattr(
        applications_route, "coll", lambda logical: applications
    )

    response = await applications_route.stream_status("APP-DELETE1")
    chunks = [chunk async for chunk in response.body_iterator]

    assert len(chunks) == 1
    event = json.loads(chunks[0].removeprefix("data: ").strip())
    assert event["type"] == "status"
    assert event["status"] == "submitted"


async def test_change_stream_status_closes_after_parent_delete(monkeypatch):
    """Deletes do not match the update pipeline, so heartbeat checks must close it."""
    import routes.applications as applications_route

    stored = to_storage("applications", {
        "application_id": "APP-DELETE2", "status": "processing",
    })
    stream = MagicMock()
    stream.try_next.return_value = None
    applications = MagicMock()
    applications.find_one.side_effect = [stored, None]
    applications.watch.return_value = stream
    monkeypatch.setattr(applications_route, "coll", lambda logical: applications)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(applications_route.asyncio, "sleep", no_sleep)
    response = await applications_route.stream_status("APP-DELETE2")
    chunks = [chunk async for chunk in response.body_iterator]

    assert len(chunks) == 1
    assert '"status": "processing"' in chunks[0]
    stream.close.assert_called_once_with()


# ---------------------------------------------------------------------------
# Small in-memory Mongo double for reset behavior. It implements only the query
# operators used by reset_all_demo_data, including dotted storage paths.
# ---------------------------------------------------------------------------


_MISSING = object()


def _path_value(doc, path):
    value = doc
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def _matches(doc, query):
    for key, condition in query.items():
        if key == "$and":
            if not all(_matches(doc, clause) for clause in condition):
                return False
            continue
        if key == "$or":
            if not any(_matches(doc, clause) for clause in condition):
                return False
            continue

        actual = _path_value(doc, key)
        if not isinstance(condition, dict):
            if actual is _MISSING or actual != condition:
                return False
            continue

        for operator, expected in condition.items():
            if operator == "$ne":
                if actual is not _MISSING and actual == expected:
                    return False
            elif operator == "$in":
                if actual is _MISSING:
                    return False
                if isinstance(actual, list):
                    if not any(item in expected for item in actual):
                        return False
                elif actual not in expected:
                    return False
            elif operator == "$nin":
                if actual is not _MISSING and actual in expected:
                    return False
            elif operator == "$regex":
                if actual is _MISSING or not re.search(expected, str(actual)):
                    return False
            elif operator == "$exists":
                if (actual is not _MISSING) != expected:
                    return False
            else:
                raise AssertionError(f"Unsupported test query operator: {operator}")
    return True


class FakeCollection:
    def __init__(self, docs=()):
        self.docs = [copy.deepcopy(doc) for doc in docs]
        self.delete_calls = []

    def find(self, query, projection=None):
        return [copy.deepcopy(doc) for doc in self.docs if _matches(doc, query)]

    def delete_many(self, query):
        self.delete_calls.append(copy.deepcopy(query))
        kept = [doc for doc in self.docs if not _matches(doc, query)]
        deleted_count = len(self.docs) - len(kept)
        self.docs = kept
        return SimpleNamespace(deleted_count=deleted_count)


class FakeDB:
    def __init__(self, collections):
        self.collections = collections

    def __getitem__(self, name):
        return self.collections[name]


def _stored_app(app_id, session_id, borrower_ids, seed_complete=None):
    app = {
        "application_id": app_id,
        "borrower_ids": borrower_ids,
        "status": "submitted",
    }
    if session_id is not None:
        app["demo_session_id"] = session_id
    if seed_complete is not None:
        app["seed_complete"] = seed_complete
    return to_storage("applications", app)


def _related(logical, app_id, **extra):
    return to_storage(logical, {"application_id": app_id, **extra})


def _ids(logical, docs, field="application_id"):
    return {from_storage(logical, doc)[field] for doc in docs}


def test_reset_is_session_scoped_and_preserves_seeds_customers_and_renewals(
    monkeypatch, caplog
):
    from scripts import seed_renewals as seed_renewals_module
    from services import application_service as svc

    session_a = "session-alpha-0001"
    session_b = "session-beta-0002"
    target = "APP-TARGET001"
    other = "APP-OTHER0001"
    seed = "APP-2026-00001"
    known_seed_without_flag = "APP-2026-00002"
    unscoped = "APP-UNSCOPED1"

    collections = {
        name: FakeCollection()
        for name in (
            "applications", "documents", "conversations", "interventions",
            "credit_reports", "agent_activity", "pipeline_locks", "checkpoints",
            "checkpoint_writes", "customers", "renewals",
        )
    }
    collections["applications"] = FakeCollection([
        _stored_app(target, session_a, ["CUST-SHARED", "CUST-A-ONLY"]),
        _stored_app(other, session_b, ["CUST-SHARED", "CUST-B-ONLY"]),
        _stored_app(seed, session_a, ["CUST-SHARED", "CUST-SEED"], seed_complete=True),
        # The explicit seed-id guard protects legacy seeds lacking seed_complete.
        _stored_app(known_seed_without_flag, session_a, ["CUST-SEED-2"]),
        _stored_app(unscoped, None, ["CUST-UNSCOPED"]),
    ])
    for logical in ("documents", "conversations", "interventions"):
        collections[logical] = FakeCollection([
            _related(logical, target), _related(logical, other), _related(logical, seed),
        ])
    for logical in ("checkpoints", "checkpoint_writes"):
        collections[logical] = FakeCollection([
            {"thread_id": target}, {"thread_id": other}, {"thread_id": seed},
        ])
    collections["pipeline_locks"] = FakeCollection([
        {"_id": target}, {"_id": other}, {"_id": seed},
    ])
    collections["agent_activity"] = FakeCollection([
        _related("agent_activity", target, agent="underwriter"),
        _related("agent_activity", other, agent="underwriter"),
        _related("agent_activity", seed, agent="underwriter"),
        _related("agent_activity", target, agent="renewal_agent"),
        _related("agent_activity", "RNW-2026-0001", agent="renewal_agent"),
    ])
    collections["credit_reports"] = FakeCollection([
        # New clones have explicit application provenance and can be deleted even
        # though both sessions and the seed share CUST-SHARED.
        _related("credit_reports", target, borrower_id="CUST-SHARED", id="CR-CUST-A-NEW"),
        _related("credit_reports", other, borrower_id="CUST-SHARED", id="CR-CUST-B-NEW"),
        # A legacy clone is safe to delete only for a borrower unique to target.
        to_storage("credit_reports", {
            "borrower_id": "CUST-A-ONLY", "id": "CR-CUST-A-LEGACY",
        }),
        to_storage("credit_reports", {
            "borrower_id": "CUST-B-ONLY", "id": "CR-CUST-B-LEGACY",
        }),
        # Shared legacy provenance is ambiguous and must be retained.
        to_storage("credit_reports", {
            "borrower_id": "CUST-SHARED", "id": "CR-CUST-SHARED-LEGACY",
        }),
        to_storage("credit_reports", {
            "borrower_id": "CUST-SEED", "id": "CR-SEED-REPORT",
        }),
    ])
    collections["customers"] = FakeCollection([
        {"customerId": "CUST-SHARED"}, {"customerId": "CUST-A-ONLY"},
    ])
    collections["renewals"] = FakeCollection([{"renewalId": "RNW-2026-0001", "status": "due"}])

    db = FakeDB(collections)
    monkeypatch.setattr(svc, "_get_db", lambda: db)
    monkeypatch.setattr(svc, "coll", lambda logical: collections[logical])
    seed_renewals = MagicMock()
    monkeypatch.setattr(seed_renewals_module, "seed_renewals", seed_renewals)

    with caplog.at_level(logging.INFO, logger="services.application_service"):
        result = svc.reset_all_demo_data(session_a)

    assert result == {
        "deleted_applications": 1,
        "deleted_documents": 1,
        "deleted_conversations": 1,
        "deleted_interventions": 1,
        "deleted_credit_reports": 2,
        "deleted_borrowers": 0,
    }
    assert _ids("applications", collections["applications"].docs) == {
        other, seed, known_seed_without_flag, unscoped,
    }
    for logical in ("documents", "conversations", "interventions"):
        assert _ids(logical, collections[logical].docs) == {other, seed}
    for logical in ("checkpoints", "checkpoint_writes"):
        assert {doc["thread_id"] for doc in collections[logical].docs} == {other, seed}
    assert {doc["_id"] for doc in collections["pipeline_locks"].docs} == {other, seed}

    remaining_activity = collections["agent_activity"].docs
    assert not any(
        from_storage("agent_activity", doc).get("application_id") == target
        and from_storage("agent_activity", doc).get("agent") != "renewal_agent"
        for doc in remaining_activity
    )
    assert any(
        from_storage("agent_activity", doc).get("application_id") == target
        and from_storage("agent_activity", doc).get("agent") == "renewal_agent"
        for doc in remaining_activity
    )
    assert any(
        from_storage("agent_activity", doc).get("application_id") == "RNW-2026-0001"
        for doc in remaining_activity
    )

    remaining_report_ids = {doc["id"] for doc in collections["credit_reports"].docs}
    assert remaining_report_ids == {
        "CR-CUST-B-NEW", "CR-CUST-B-LEGACY", "CR-CUST-SHARED-LEGACY", "CR-SEED-REPORT",
    }
    assert len(collections["customers"].docs) == 2
    assert collections["customers"].delete_calls == []
    assert collections["renewals"].docs == [{"renewalId": "RNW-2026-0001", "status": "due"}]
    assert collections["renewals"].delete_calls == []
    seed_renewals.assert_not_called()

    # The log identifies exactly what was deleted without disclosing the full id.
    assert target in caplog.text
    assert session_a[:8] in caplog.text
    assert hashlib.sha256(session_a.encode()).hexdigest()[:12] in caplog.text
    assert session_a not in caplog.text


def test_reset_rejects_missing_or_invalid_session_before_any_delete(monkeypatch):
    from services import application_service as svc

    applications = FakeCollection([_stored_app("APP-KEEP0001", None, ["CUST-KEEP"])])
    db = FakeDB({"applications": applications})
    monkeypatch.setattr(svc, "_get_db", lambda: db)
    monkeypatch.setattr(svc, "coll", lambda logical: applications)

    for invalid in (None, "", " ", "../all", "a" * 129):
        with pytest.raises(ValueError, match="demo_session_id"):
            svc.reset_all_demo_data(invalid)

    assert applications.delete_calls == []
    assert len(applications.docs) == 1
