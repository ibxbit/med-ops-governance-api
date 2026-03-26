import os

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("JWT_SECRET", "test-only-secret")

import app.models  # noqa: F401
from app.core.audit import append_audit_log
from app.core.config import settings
from app.core.encryption import EncryptedString
from app.db.base import Base
from app.middleware.https import EnforceHTTPSMiddleware


def _create_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return session_local()


def test_https_middleware_blocks_http_and_allows_forwarded_https(monkeypatch):
    monkeypatch.setattr(settings, "enforce_https", True)
    monkeypatch.setattr(settings, "allow_insecure_localhost", False)

    app = FastAPI()
    app.add_middleware(EnforceHTTPSMiddleware)

    @app.get("/probe")
    def probe():
        return {"ok": True}

    client = TestClient(app)

    blocked = client.get("/probe")
    assert blocked.status_code == 400
    assert blocked.json()["detail"]["code"] == "HTTPS_REQUIRED"

    passed = client.get("/probe", headers={"X-Forwarded-Proto": "https"})
    assert passed.status_code == 200
    assert passed.headers.get("Strict-Transport-Security") is not None


def test_encrypted_string_roundtrip_and_none_passthrough():
    enc = EncryptedString(512)

    encrypted = enc.process_bind_param("sensitive-value", None)
    assert isinstance(encrypted, str)
    assert encrypted != "sensitive-value"

    decrypted = enc.process_result_value(encrypted, None)
    assert decrypted == "sensitive-value"

    assert enc.process_bind_param(None, None) is None
    assert enc.process_result_value(None, None) is None


def test_append_audit_log_builds_hash_chain():
    db = _create_session()

    first = append_audit_log(
        db,
        event_type="http_request",
        action="POST",
        resource="/a",
        outcome="success",
        payload={"n": 1},
        organization_id=None,
        actor_user_id=None,
    )
    db.commit()

    second = append_audit_log(
        db,
        event_type="http_request",
        action="POST",
        resource="/b",
        outcome="success",
        payload={"n": 2},
        organization_id=None,
        actor_user_id=None,
    )
    db.commit()

    assert first.entry_hash is not None
    assert second.entry_hash is not None
    assert second.previous_hash == first.entry_hash
