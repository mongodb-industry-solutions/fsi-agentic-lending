from unittest.mock import MagicMock


def test_create_application(client, mock_db):
    mock_db["applications"].insert_one.return_value = MagicMock(inserted_id="test_id")
    mock_db["applications"].count_documents.return_value = 0
    mock_db["borrowers"].insert_one.return_value = MagicMock(inserted_id="borrower_id")

    response = client.post("/api/applications", json={
        "primary_name": "Test User",
        "loan_amount": 500000,
        "purchase_price": 600000,
        "down_payment": 100000,
        "property_address": "123 Test St",
        "combined_income": 150000,
        "primary_income": 150000,
    })
    assert response.status_code == 200
    assert "application_id" in response.json()


def test_create_application_rejects_unresettable_demo_session_id(client):
    response = client.post("/api/applications", json={
        "primary_name": "Test User",
        "loan_amount": 500000,
        "purchase_price": 600000,
        "down_payment": 100000,
        "property_address": "123 Test St",
        "combined_income": 150000,
        "primary_income": 150000,
        "profile_id": "marcus-delgado",
        "demo_session_id": "bad session",
    })
    assert response.status_code == 422


def test_demo_session_is_server_minted_with_http_only_credential(client, mock_db):
    response = client.post("/api/demo/session")
    assert response.status_code == 200
    session_id = response.json()["demo_session_id"]
    assert len(session_id) == 32
    assert "lendflow_demo_reset" in response.cookies
    assert "HttpOnly" in response.headers["set-cookie"]
    stored = mock_db["demo_sessions"].insert_one.call_args.args[0]
    assert stored["demoSessionId"] == session_id
    assert stored["tokenHash"]


def test_demo_submit_requires_server_session_credential(client):
    response = client.post("/api/applications", json=DEMO_SUBMIT_BODY)
    assert response.status_code == 403


def test_get_application_invalid_id(client):
    response = client.get("/api/applications/invalid-id")
    assert response.status_code == 400


def test_get_application_not_found(client, mock_db):
    mock_db["applications"].find_one.return_value = None
    response = client.get("/api/applications/APP-2026-00001")
    assert response.status_code == 404


def test_get_application_uses_operational_status_source(client, mock_db):
    mock_db["applications"].find_one.return_value = {
        "loansId": "APP-2026-00001",
        "status": "UNDER_REVIEW",
        "statusSource": "review",
        "borrowerIds": [],
    }
    response = client.get("/api/applications/APP-2026-00001")
    assert response.status_code == 200
    assert response.json()["status"] == "review"


def test_list_applications(client, mock_db):
    mock_cursor = MagicMock()
    mock_cursor.sort.return_value = mock_cursor
    mock_cursor.__iter__ = MagicMock(return_value=iter([]))
    mock_db["applications"].find.return_value = mock_cursor
    response = client.get("/api/applications")
    assert response.status_code == 200


def test_queue_change_message_includes_delete_identity():
    from routes.applications import _queue_change_message

    message = _queue_change_message({
        "operationType": "delete",
        "documentKey": {"_id": "mongo-object-id"},
    })
    assert message == {
        "type": "change",
        "operation": "delete",
        "application": {"_id": "mongo-object-id"},
    }


async def test_queue_ws_opens_change_stream_before_snapshot(monkeypatch):
    """A status write racing connection setup must be covered by the stream."""
    from fastapi import WebSocketDisconnect
    import routes.applications as routes_mod

    events = []

    class FakeStream:
        def try_next(self):
            return None

        def close(self):
            pass

    class FakeCollection:
        def watch(self, *args, **kwargs):
            events.append("watch")
            return FakeStream()

    class FakeWebSocket:
        async def accept(self):
            pass

        async def send_json(self, message):
            events.append(f"send:{message['type']}")

        async def receive_text(self):
            raise WebSocketDisconnect()

        async def close(self, *args, **kwargs):
            pass

    def list_applications(*args, **kwargs):
        events.append("snapshot-read")
        return []

    monkeypatch.setattr(routes_mod, "get_db", lambda: MagicMock())
    monkeypatch.setattr(routes_mod, "coll", lambda name: FakeCollection())
    monkeypatch.setattr(routes_mod.application_service, "list_applications", list_applications)

    await routes_mod.applications_ws(FakeWebSocket())

    assert events[:3] == ["watch", "snapshot-read", "send:snapshot"]


def test_list_applications_supports_uncapped_queue_reconciliation(client, mock_db):
    mock_cursor = MagicMock()
    mock_cursor.sort.return_value = mock_cursor
    mock_cursor.skip.return_value = mock_cursor
    mock_cursor.__iter__ = MagicMock(return_value=iter([]))
    mock_db["applications"].find.return_value = mock_cursor
    response = client.get("/api/applications?limit=0")
    assert response.status_code == 200
    mock_cursor.limit.assert_not_called()


def test_attach_borrower_employment_uses_loan_order():
    """Employment is assigned by the loan's borrower_ids order, never by the
    customer fetch order (a `$in` lookup does not preserve input order)."""
    from services.application_service import _attach_borrower_employment

    app = {"borrower_ids": ["CUST-PRIMARY", "CUST-CO"]}
    # Deliberately out-of-order dict to prove lookup is keyed, not positional.
    by_id = {
        "CUST-CO": {"customer_id": "CUST-CO", "employment": {
            "job_title": "Registered Nurse",
            "employer": {"name": "Hospital"},
            "income": {"amount": 50000},
        }},
        "CUST-PRIMARY": {"customer_id": "CUST-PRIMARY", "employment": {
            "job_title": "Software Engineer",
            "employer": {"name": "TechNova"},
            "income": {"amount": 100000},
        }},
    }
    _attach_borrower_employment(app, by_id)
    assert app["income_summary"]["primary_employment"] == "Software Engineer · TechNova"
    assert app["income_summary"]["co_applicant_employment"] == "Registered Nurse"
    assert app["income_summary"]["co_applicant_gross"] == 50000


def test_attach_borrower_employment_solo_and_missing():
    """Solo applications get primary only; unresolvable customers are skipped."""
    from services.application_service import _attach_borrower_employment

    solo = {"borrower_ids": ["CUST-ONLY"], "income_summary": {"primary": 100000}}
    _attach_borrower_employment(solo, {"CUST-ONLY": {"customer_id": "CUST-ONLY", "employment": {
        "job_title": "Analyst", "income": {"amount": 100000}, "employer": {"name": None},
    }}})
    assert solo["income_summary"]["primary_employment"] == "Analyst"
    assert "co_applicant_gross" not in solo["income_summary"]

    empty = {"borrower_ids": ["CUST-NOPE"], "income_summary": {}}
    _attach_borrower_employment(empty, {})  # unresolvable -> untouched
    assert "primary_employment" not in empty["income_summary"]


# ---------------------------------------------------------------------------
# Demo submit must not silently ship an application with zero attached documents
# ---------------------------------------------------------------------------

DEMO_SUBMIT_BODY = {
    "primary_name": "Marcus Delgado",
    "loan_amount": 500000.0,
    "purchase_price": 600000.0,
    "down_payment": 100000.0,
    "property_address": "123 Test St",
    "combined_income": 150000.0,
    "primary_income": 100000.0,
    "profile_id": "marcus-delgado",
    "demo_session_id": "test-session",
}


def test_demo_submit_fails_loudly_when_zero_documents_attached(client, monkeypatch):
    """A demo submit that cannot attach the seed documents must return a 500 with
    a clear reason, not a successful response that leaves every read empty."""
    import routes.applications as routes_mod
    monkeypatch.setattr(
        routes_mod.application_service,
        "upsert_demo_application",
        lambda **kwargs: {"application_id": "APP-ABCD1234", "status": "submitted",
                          "reset": False, "documents_attached": 0},
    )
    client.cookies.set("lendflow_demo_reset", "valid-demo-credential")
    resp = client.post("/api/applications", json=DEMO_SUBMIT_BODY)
    assert resp.status_code == 500
    assert "0 documents" in resp.json()["detail"]


def test_demo_submit_succeeds_with_document_count(client, monkeypatch):
    import routes.applications as routes_mod
    monkeypatch.setattr(
        routes_mod.application_service,
        "upsert_demo_application",
        lambda **kwargs: {"application_id": "APP-ABCD1234", "status": "submitted",
                          "reset": False, "documents_attached": 14, "credit_reports_attached": 2},
    )
    client.cookies.set("lendflow_demo_reset", "valid-demo-credential")
    resp = client.post("/api/applications", json=DEMO_SUBMIT_BODY)
    assert resp.status_code == 200
    assert resp.json()["application_id"] == "APP-ABCD1234"
    assert resp.json()["documents_attached"] == 14
    assert "lendflow_demo_reset" in resp.cookies
    assert "HttpOnly" in resp.headers["set-cookie"]


def test_upsert_demo_application_reports_clone_counts(monkeypatch):
    """The service reports how many documents/credit reports the clone attached,
    so the route can fail loudly on a zero-document clone."""
    from services import application_service as svc

    class FakeColl:
        def find_one(self, *args, **kwargs):
            return None

    monkeypatch.setattr(svc, "coll", lambda logical: FakeColl())
    monkeypatch.setattr(
        svc, "create_application",
        lambda data, profile_id=None, demo_session_id=None: {"application_id": "APP-TEST0001"},
    )
    monkeypatch.setattr(svc, "clone_demo_documents", lambda src, tgt: 13)
    monkeypatch.setattr(svc, "clone_demo_credit_reports", lambda src, tgt: 2)

    result = svc.upsert_demo_application("sarah-williams", "some-session", {})
    assert result["application_id"] == "APP-TEST0001"
    assert result["documents_attached"] == 13
    assert result["credit_reports_attached"] == 2
