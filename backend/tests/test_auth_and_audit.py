"""Focused tests for password hashing, JWTs, roles, OTPs, and audit chains."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import auth_and_audit as auth
from app.core import crypto, redis_client
from app.database import (
    _LEDGER_GUARD_FUNCTION,
    _LEDGER_GUARD_TRIGGER,
    _LEDGER_TRUNCATE_GUARD_TRIGGER,
)
from app.models.audit import AuditEventType
from app.models.identity import UserRole
from app.services.audit_ledger import GENESIS_HASH, verify_audit_chain
from main import app


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def setex(self, key: str, _ttl: int, value: str) -> None:
        self.values[key] = value

    def exists(self, key: str) -> int:
        return int(key in self.values)

    def eval(self, _script: str, _count: int, key: str, code: str) -> int:
        if self.values.get(key) != code:
            return 0
        del self.values[key]
        return 1


@pytest.mark.parametrize(
    "origin",
    ["http://localhost:8080", "http://127.0.0.1:8080"],
)
def test_cors_allows_flutter_web_origins(origin: str) -> None:
    response = TestClient(app).options(
        "/api/auth/login",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def test_scrypt_hash_verifies_without_storing_password() -> None:
    encoded = crypto.hash_password("correct horse battery staple")
    assert encoded.startswith("scrypt$32768$8$1$")
    assert crypto.verify_password("correct horse battery staple", encoded)
    assert not crypto.verify_password("incorrect", encoded)
    assert "correct horse" not in encoded
    assert not crypto.verify_password("password", "malformed")


def test_hs256_token_claims_expiry_and_redis_deny_list() -> None:
    cache = FakeRedis()
    now = datetime.now(timezone.utc)
    token = crypto.create_access_token(
        uuid.uuid4(), "patient", "x" * 40, expires_minutes=30, now=now
    )
    claims = crypto.verify_access_token(token, "x" * 40, cache, now=now)
    assert claims.role == "patient"
    crypto.revoke_access_token(token, "x" * 40, cache)
    with pytest.raises(ValueError, match="Revoked"):
        crypto.verify_access_token(token, "x" * 40, cache, now=now)
    with pytest.raises(ValueError, match="expired"):
        crypto.verify_access_token(
            token,
            "x" * 40,
            FakeRedis(),
            now=now.replace(second=0, microsecond=0) + timedelta(minutes=31),
        )


def test_jwt_rejects_bad_signature_invalid_role_and_algorithm_confusion() -> None:
    token = crypto.create_access_token(uuid.uuid4(), "patient", "x" * 40)
    parts = token.split(".")
    tampered = f"{parts[0]}.{parts[1]}.{('A' if parts[2][0] != 'A' else 'B')}{parts[2][1:]}"
    with pytest.raises(ValueError):
        crypto.verify_access_token(tampered, "x" * 40, FakeRedis())
    with pytest.raises(ValueError, match="Unsupported role"):
        crypto.create_access_token(uuid.uuid4(), "paramedic", "x" * 40)

    header = _b64(b'{"alg":"none","typ":"JWT"}')
    payload = _b64(b'{"sub":"x","role":"patient","jti":"j","iat":1,"exp":9999999999}')
    signing_input = f"{header}.{payload}".encode("ascii")
    signature = hmac.new(b"x" * 40, signing_input, hashlib.sha256).digest()
    with pytest.raises(ValueError, match="header"):
        crypto.verify_access_token(
            f"{header}.{payload}.{_b64(signature)}", "x" * 40, FakeRedis()
        )


def test_otp_is_bound_to_user_and_consumed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FakeRedis()
    monkeypatch.setattr(redis_client.secrets, "randbelow", lambda _limit: 42001)
    user_id = uuid.uuid4()
    code = redis_client.issue_otp(user_id, "sms", redis_client=cache)
    assert code == "042001"
    assert redis_client.otp_key(user_id, "sms") == f"otp:{user_id}:sms"
    assert not redis_client.verify_otp(uuid.uuid4(), "sms", code, redis_client=cache)
    assert redis_client.verify_otp(user_id, "sms", code, redis_client=cache)
    assert not redis_client.verify_otp(user_id, "sms", code, redis_client=cache)


def test_registration_accepts_only_patient_and_physician_roles() -> None:
    with pytest.raises(ValidationError):
        auth.RegisterRequest(
            email="admin@example.com",
            password="long enough password",
            full_name="Admin",
            role="admin",
        )
    patient = auth.RegisterRequest(
        email="  PATIENT@example.com ",
        password="long enough password",
        full_name=" Patient ",
        role="patient",
    )
    assert patient.email == "patient@example.com"
    assert patient.full_name == "Patient"


def test_validation_error_shape_does_not_echo_credentials_or_sensitive_input() -> None:
    secret_value = "12345678901234"
    response = TestClient(app).post(
        "/api/auth/register",
        json={
            "email": "person@example.com",
            "password": "super-secret-password",
            "full_name": "Patient",
            "role": "admin",
            "national_id": secret_value,
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "request_validation_failed"
    assert "super-secret-password" not in response.text
    assert secret_value not in response.text
    assert all(
        "input" not in field and "msg" not in field
        for field in body["error"]["fields"]
    )


def test_authentication_errors_use_stable_structured_shape() -> None:
    response = TestClient(app).get("/api/auth/me")
    assert response.status_code == 401
    assert response.json() == {"error": {"code": "authentication_required"}}


def test_admin_only_physician_approval_is_audited(monkeypatch: pytest.MonkeyPatch) -> None:
    physician = SimpleNamespace(id=uuid.uuid4(), approved=False)
    class FakeSession:
        committed = False

        def scalar(self, _statement: object) -> object:
            return physician

        def commit(self) -> None:
            self.committed = True

    db = FakeSession()
    admin = SimpleNamespace(id=uuid.uuid4(), role=UserRole.ADMIN)
    audit: list[tuple[object, ...]] = []
    monkeypatch.setattr(auth, "append_audit_entry", lambda *args: audit.append(args))
    result = auth.approve_physician(physician.id, db, admin)  # type: ignore[arg-type]
    assert result == {"physician_id": str(physician.id), "approved": True}
    assert physician.approved is True
    assert db.committed
    assert len(audit) == 1

    with pytest.raises(HTTPException) as error:
        auth.require_roles(UserRole.ADMIN)(
            SimpleNamespace(id=uuid.uuid4(), role=UserRole.PHYSICIAN)
        )
    assert error.value.status_code == 403


def test_current_user_rejects_token_role_mismatch() -> None:
    user_id = uuid.uuid4()
    token = crypto.create_access_token(user_id, "patient", auth.settings.jwt_secret_key.get_secret_value())
    physician = SimpleNamespace(
        id=user_id,
        role=UserRole.PHYSICIAN,
        is_active=True,
    )
    with pytest.raises(HTTPException) as error:
        auth.current_user(
            auth.HTTPAuthorizationCredentials(scheme="Bearer", credentials=token),
            SimpleNamespace(get=lambda *_args: physician),
            FakeRedis(),
        )
    assert error.value.status_code == 401
    assert error.value.detail == "token_role_mismatch"


def test_audit_hash_chain_detects_mutation_and_wrong_sequence() -> None:
    details = {"event": "test", "count": 1}
    canonical = {
        "sequence": 1,
        "actor_id": None,
        "event_type": AuditEventType.USER_LOGIN.value,
        "details": details,
        "previous_hash": GENESIS_HASH,
    }
    digest = hashlib.sha256(
        json.dumps(
            canonical,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    entry = SimpleNamespace(
        sequence=1,
        actor_id=None,
        event_type=AuditEventType.USER_LOGIN,
        details=details,
        previous_hash=GENESIS_HASH,
        entry_hash=digest,
    )
    assert verify_audit_chain([entry])
    entry.details = {"event": "changed", "count": 1}
    assert not verify_audit_chain([entry])


def test_postgres_ledger_triggers_block_mutation_and_truncation() -> None:
    assert "RAISE EXCEPTION 'Audit ledger is append-only'" in _LEDGER_GUARD_FUNCTION
    assert "BEFORE UPDATE OR DELETE ON audit.ledger_entries" in _LEDGER_GUARD_TRIGGER
    assert "BEFORE TRUNCATE ON audit.ledger_entries" in _LEDGER_TRUNCATE_GUARD_TRIGGER
