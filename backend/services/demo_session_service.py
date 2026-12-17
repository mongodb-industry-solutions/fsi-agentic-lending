"""Server-issued credentials for destructive demo-session operations."""
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from db.mdb import coll
from db.storage_mapping import storage_filter, to_storage

RESET_COOKIE_NAME = "lendflow_demo_reset"
RESET_TOKEN_TTL = timedelta(hours=24)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_reset_credential(demo_session_id: str) -> str:
    """Rotate a session's reset credential and return its raw value once.

    Only the SHA-256 hash is persisted. The raw random value is delivered in an
    HttpOnly cookie by the API route and is never stored by this service.
    """
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    sessions = coll("demo_sessions")
    sessions.delete_many(storage_filter("demo_sessions", {
        "demo_session_id": demo_session_id,
    }))
    sessions.insert_one(to_storage("demo_sessions", {
        "token_hash": _hash_token(token),
        "demo_session_id": demo_session_id,
        "created_at": now,
        "expires_at": now + RESET_TOKEN_TTL,
    }))
    return token


def create_demo_session() -> tuple[str, str]:
    """Mint the session identity and its first reset credential server-side."""
    demo_session_id = uuid.uuid4().hex
    return demo_session_id, issue_reset_credential(demo_session_id)


def validate_reset_credential(demo_session_id: str, token: str | None) -> bool:
    """Check a cookie token against the requested session and expiry."""
    if not token:
        return False
    now = datetime.now(timezone.utc)
    return coll("demo_sessions").find_one(storage_filter("demo_sessions", {
        "token_hash": _hash_token(token),
        "demo_session_id": demo_session_id,
        "expires_at": {"$gt": now},
    }), {"_id": 1}) is not None


def revoke_reset_credential(demo_session_id: str, token: str | None) -> None:
    """Revoke the presented credential after a successful reset."""
    if not token:
        return
    coll("demo_sessions").delete_many(storage_filter("demo_sessions", {
        "token_hash": _hash_token(token),
        "demo_session_id": demo_session_id,
    }))
