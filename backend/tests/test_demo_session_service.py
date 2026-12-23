from unittest.mock import MagicMock, patch

from services import demo_session_service as svc


def test_reset_credential_is_random_hashed_expiring_and_scoped():
    sessions = MagicMock()
    with patch.object(svc, "coll", return_value=sessions):
        token = svc.issue_reset_credential("session-a")
        assert len(token) >= 32

        sessions.delete_many.assert_called_once_with({"demoSessionId": "session-a"})
        stored = sessions.insert_one.call_args.args[0]
        assert stored["demoSessionId"] == "session-a"
        assert stored["tokenHash"] == svc._hash_token(token)
        assert token not in str(stored)
        assert stored["expiresAt"] > stored["createdAt"]

        sessions.find_one.return_value = {"_id": "matching"}
        assert svc.validate_reset_credential("session-a", token) is True
        query = sessions.find_one.call_args.args[0]
        assert query["demoSessionId"] == "session-a"
        assert query["tokenHash"] == svc._hash_token(token)
        assert "$gt" in query["expiresAt"]

        sessions.find_one.return_value = None
        assert svc.validate_reset_credential("session-b", token) is False
        assert svc.validate_reset_credential("session-a", None) is False

        svc.revoke_reset_credential("session-a", token)
        revoke_query = sessions.delete_many.call_args.args[0]
        assert revoke_query == {
            "tokenHash": svc._hash_token(token),
            "demoSessionId": "session-a",
        }
