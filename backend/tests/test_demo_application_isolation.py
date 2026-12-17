from unittest.mock import MagicMock, patch

from services import application_service as svc


SUBMISSION = {
    "primary_name": "Marcus Delgado",
    "co_applicant_name": "Sofia Delgado",
    "loan_amount": 700000,
    "purchase_price": 875000,
    "down_payment": 175000,
    "product": "5yr Fixed (25yr Amort)",
    "property_address": "4718 Coronation Drive SW",
    "property_type": "Detached Home",
    "combined_income": 222700,
    "primary_income": 128500,
    "co_applicant_income": 94200,
    "annual_property_tax": 6815,
    "existing_monthly_debt": 1771,
}


def test_existing_application_reset_restores_terms_and_scopes_credit_cleanup():
    applications = MagicMock()
    applications.find_one.return_value = {
        "borrowerIds": [{"customerId": "CUST-A", "role": "PRIMARY"}],
    }
    collections = {
        "applications": applications,
        "documents": MagicMock(),
        "conversations": MagicMock(),
        "interventions": MagicMock(),
        "pipeline_locks": MagicMock(),
        "agent_activity": MagicMock(),
    }
    db = {"checkpoints": MagicMock(), "checkpoint_writes": MagicMock()}

    with patch.object(svc, "coll", side_effect=lambda name: collections[name]), \
         patch.object(svc, "_get_db", return_value=db), \
         patch.object(svc, "_delete_session_credit_reports") as delete_reports:
        svc._reset_application_state("APP-A", SUBMISSION)

    delete_reports.assert_called_once_with(["APP-A"], ["CUST-A"])
    _query, update = applications.update_one.call_args.args
    assert update["$set"]["loanAmount"] == 700000
    assert update["$set"]["downPayment"] == 175000
    assert update["$set"]["purchasePrice"] == 875000
    assert update["$set"]["existingMonthlyDebt"] == 1771
    assert update["$unset"]["interestRate"] == ""
    assert update["$unset"]["recommendedAction"] == ""


class _Cursor:
    def __init__(self, records):
        self.records = records

    def sort(self, *_args):
        return iter(self.records)


class _CreditReports:
    def __init__(self, seed, own, other):
        self.seed = seed
        self.own = own
        self.other = other

    def find(self, query):
        if query.get("applicationId") == "APP-A":
            return _Cursor([self.own])
        # Legacy fallback contains shared seed and this app's own record; the
        # other session is correctly excluded by the query in real Mongo.
        return _Cursor([self.seed, self.own])


def test_credit_read_prefers_application_owned_clone_and_dedupes_borrower():
    seed = {"_id": "1", "borrowerId": "CUST-A", "score": 784}
    own = {"_id": "2", "borrowerId": "CUST-A", "applicationId": "APP-A", "score": 700}
    other = {"_id": "3", "borrowerId": "CUST-A", "applicationId": "APP-B", "score": 650}
    reports = _CreditReports(seed, own, other)

    with patch.object(svc, "coll", return_value=reports):
        result = svc.get_credit_reports_for_application("APP-A", ["CUST-A"])

    assert len(result) == 1
    assert result[0]["application_id"] == "APP-A"
    assert result[0]["score"] == 700


def test_clone_source_excludes_other_application_clones():
    applications = MagicMock()
    applications.find_one.side_effect = [
        {"borrowerIds": [{"customerId": "CUST-A", "role": "PRIMARY"}]},
        {"borrowerIds": [{"customerId": "CUST-A", "role": "PRIMARY"}]},
    ]
    credit_reports = MagicMock()
    credit_reports.find.return_value.sort.return_value = iter([])
    collections = {"applications": applications, "credit_reports": credit_reports}

    with patch.object(svc, "coll", side_effect=lambda name: collections[name]):
        assert svc.clone_demo_credit_reports("APP-2026-00001", "APP-B") == 0

    query = credit_reports.find.call_args.args[0]
    assert query["$or"] == [
        {"applicationId": {"$exists": False}},
        {"applicationId": "APP-2026-00001"},
    ]


def test_aggregation_dedupes_reports_and_restores_borrower_order():
    from agents.pipeline import tools

    applications = MagicMock()
    applications.aggregate.return_value = iter([])
    with patch.object(tools, "coll", return_value=applications), \
         patch.object(tools, "log_agent_activity"):
        tools.run_risk_aggregation("APP-A")

    pipeline = applications.aggregate.call_args.args[0]
    credit_stages = pipeline[1]["$lookup"]["pipeline"]
    assert {"$group": {"_id": "$borrowerId", "report": {"$first": "$$ROOT"}}} in credit_stages
    assert {"$addFields": {
        "borrower_order": {"$indexOfArray": ["$$borrower_ids", "$_id"]},
    }} in credit_stages
    assert {"$sort": {"borrower_order": 1}} in credit_stages
    assert credit_stages[-1] == {"$replaceRoot": {"newRoot": "$report"}}
