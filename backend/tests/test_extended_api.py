"""Focused tests for expanded endpoints, OTP ownership, FHIR, and band lifecycle."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import extended_api
from app.auth_and_audit import current_user
from app.core.redis_client import get_redis_client, otp_key
from app.core.crypto import unwrap_epoch_key, wrap_epoch_key
from app.database import get_db
from app.models.clinical import FhirResource, VerificationState
from app.models.device import Band, BandBlocklist
from app.models.identity import DependentLink, UserRole
from app.models.scheduling import AppointmentStatus, SlotStatus
from app.models.social import Report, ReportState
from app.services.ai_adapters import (
    AssistantService,
    DocumentVlmResult,
    ExtractedDocumentField,
    GeminiDocumentVlmAdapter,
    URGENT_CARE_DISCLAIMER,
)
from main import app


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def setex(self, key: str, _ttl: int, value: str) -> None:
        self.values[key] = value

    def set(self, key: str, value: str, *, ex: int, nx: bool) -> bool | None:
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def exists(self, key: str) -> int:
        return int(key in self.values)

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            removed += int(self.values.pop(key, None) is not None)
        return removed

    def eval(self, _script: str, _count: int, key: str, code: str) -> int:
        if self.values.get(key) != code:
            return 0
        del self.values[key]
        return 1


class FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.deleted: list[object] = []
        self.scalar_results: list[object | None] = []
        self.rows: list[object] = []
        self.objects: dict[tuple[type, object], object] = {}
        self.scalar_callback: Any = None
        self.executed_statement: object | None = None
        self.commit_count = 0
        self.rollback_count = 0

    def add(self, item: object) -> None:
        self.added.append(item)

    def flush(self) -> None:
        for item in self.added:
            if getattr(item, "id", None) is None:
                item.id = uuid.uuid4()  # type: ignore[attr-defined]
            if hasattr(item, "created_at") and getattr(item, "created_at") is None:
                item.created_at = datetime.now(timezone.utc)  # type: ignore[attr-defined]
            if hasattr(item, "updated_at") and getattr(item, "updated_at") is None:
                item.updated_at = datetime.now(timezone.utc)  # type: ignore[attr-defined]
            if isinstance(item, Report) and item.state is None:
                item.state = ReportState.OPEN

    def commit(self) -> None:
        self.commit_count += 1

    def rollback(self) -> None:
        self.rollback_count += 1

    def refresh(self, _item: object) -> None:
        self.flush()

    def scalar(self, _statement: object) -> object | None:
        if self.scalar_callback is not None:
            return self.scalar_callback()
        if not self.scalar_results:
            return None
        return self.scalar_results.pop(0)

    def scalars(self, _statement: object) -> SimpleNamespace:
        return SimpleNamespace(all=lambda: self.rows)

    def execute(self, statement: object) -> SimpleNamespace:
        self.executed_statement = statement
        return SimpleNamespace(all=lambda: [])

    def get(self, model: type, key: object) -> object | None:
        return self.objects.get((model, key))

    def delete(self, item: object) -> None:
        self.deleted.append(item)


@pytest.fixture
def api_dependencies() -> Any:
    db = FakeSession()
    cache = FakeRedis()
    current: dict[str, object] = {}

    def actor_dependency() -> object:
        return current["actor"]

    def db_dependency() -> Any:
        yield db

    app.dependency_overrides[current_user] = actor_dependency
    app.dependency_overrides[get_db] = db_dependency
    app.dependency_overrides[get_redis_client] = lambda: cache
    yield db, cache, current, TestClient(app)
    app.dependency_overrides.clear()


def _actor(user_id: uuid.UUID, role: UserRole) -> SimpleNamespace:
    return SimpleNamespace(id=user_id, role=role, is_active=True)


def test_offline_ai_adapters_are_deterministic_and_assistant_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.ai_adapters._api_key", lambda: "")
    assert GeminiDocumentVlmAdapter().extract(b"document", "application/pdf") == (
        DocumentVlmResult(fields=[])
    )
    response = AssistantService().respond("Please diagnose my symptoms")
    assert URGENT_CARE_DISCLAIMER in response
    assistant_text = response.split(URGENT_CARE_DISCLAIMER, maxsplit=1)[0]
    assert "diagnos" not in assistant_text.casefold()
    assert "medical records" in AssistantService().respond("Open my records").casefold()
    assert URGENT_CARE_DISCLAIMER in AssistantService().respond("Cardiology")


def test_gemini_document_adapter_uses_structured_json_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    class FakeModels:
        def generate_content(self, **kwargs: object) -> SimpleNamespace:
            calls.append(kwargs)
            return SimpleNamespace(
                text=(
                    '{"fields":[{"attribute_key":"allergy",'
                    '"resource_type":"AllergyIntolerance","identity_key":"drug",'
                    '"value":"Penicillin","confidence":0.999}]}'
                )
            )

    class FakeClient:
        def __init__(self, *, api_key: str) -> None:
            assert api_key == "configured"
            self.models = FakeModels()

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        "app.services.ai_adapters.settings.gemini_api_key",
        type("Secret", (), {"get_secret_value": lambda self: "configured"})(),
    )
    monkeypatch.setattr("app.services.ai_adapters.genai.Client", FakeClient)
    result = GeminiDocumentVlmAdapter().extract(b"%PDF-1.4", "application/pdf")
    assert result.fields[0].attribute_key == "allergy"
    assert calls[0]["model"] == "gemini-2.5-flash"
    assert calls[0]["config"]["response_mime_type"] == "application/json"  # type: ignore[index]
    assert calls[0]["config"]["response_schema"] is DocumentVlmResult  # type: ignore[index]


def test_document_multipart_upload_routes_critical_fact_to_review(
    api_dependencies: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _cache, current, client = api_dependencies
    actor_id, patient_id = uuid.uuid4(), uuid.uuid4()
    current["actor"] = _actor(actor_id, UserRole.PATIENT)
    db.objects[(extended_api.Patient, patient_id)] = SimpleNamespace(
        id=patient_id,
        user_id=actor_id,
    )
    monkeypatch.setattr(
        extended_api.GeminiDocumentVlmAdapter,
        "extract",
        lambda *_args: DocumentVlmResult(
            fields=[
                ExtractedDocumentField(
                    attribute_key="blood_group",
                    resource_type="Observation",
                    identity_key="blood-group",
                    value="O+",
                    confidence=1.0,
                )
            ]
        ),
    )
    monkeypatch.setattr(extended_api, "append_audit_entry", lambda *_args: None)

    response = client.post(
        "/api/documents",
        data={"patient_id": str(patient_id)},
        files={"file": ("lab.pdf", b"%PDF-1.4 sample", "application/pdf")},
    )

    assert response.status_code == 201
    result = response.json()
    assert result["verification_state"] == "S_PEND"
    assert result["extracted_data"]["fields"][0]["value"] == "O+"
    resources = [item for item in db.added if isinstance(item, FhirResource)]
    assert len(resources) == 1
    assert resources[0].critical_attribute is True
    assert resources[0].verification_state is VerificationState.S_PEND
    assert any(getattr(item, "reason", "") == "critical_attribute_requires_specialist_review" for item in db.added)


def test_document_upload_rejects_bad_media_and_patient_idor(
    api_dependencies: Any,
) -> None:
    db, _cache, current, client = api_dependencies
    actor_id, owner_id, other_patient_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    current["actor"] = _actor(actor_id, UserRole.PATIENT)
    patient = SimpleNamespace(
        id=other_patient_id,
        user_id=actor_id,
    )
    db.objects[(extended_api.Patient, other_patient_id)] = patient
    bad_media = client.post(
        "/api/documents",
        data={"patient_id": str(other_patient_id)},
        files={"file": ("note.txt", b"not a medical image", "text/plain")},
    )
    assert bad_media.status_code == 415
    assert bad_media.json() == {"error": {"code": "unsupported_document_type"}}

    patient.user_id = owner_id
    valid_upload_for_other_patient = client.post(
        "/api/documents",
        data={"patient_id": str(other_patient_id)},
        files={"file": ("note.pdf", b"%PDF-1.4 sample", "application/pdf")},
    )
    assert valid_upload_for_other_patient.status_code == 403
    assert valid_upload_for_other_patient.json() == {
        "error": {"code": "patient_access_denied"}
    }


def test_fhir_export_is_patient_owned_and_emits_validated_bundle(
    api_dependencies: Any,
) -> None:
    db, _cache, current, client = api_dependencies
    user_id, patient_id = uuid.uuid4(), uuid.uuid4()
    current["actor"] = _actor(user_id, UserRole.PATIENT)
    patient = SimpleNamespace(id=patient_id, user_id=user_id)
    db.objects[(extended_api.Patient, patient_id)] = patient
    resource_id = uuid.uuid4()
    db.rows = [
        SimpleNamespace(
            id=resource_id,
            resource={"attribute_key": "blood_group", "value": "O+"},
            verification_state=VerificationState.S_VER,
            created_at=datetime.now(timezone.utc),
        )
    ]

    response = client.get(f"/api/fhir/Patient/{patient_id}/$export")
    assert response.status_code == 200
    bundle = response.json()
    assert bundle["resourceType"] == "Bundle"
    assert bundle["type"] == "collection"
    assert bundle["entry"][0]["resource"]["resourceType"] == "Patient"
    assert bundle["entry"][1]["resource"]["resourceType"] == "Basic"
    assert bundle["entry"][1]["resource"]["extension"][0]["valueString"] == "O+"

    db.objects[(extended_api.Patient, patient_id)] = SimpleNamespace(
        id=patient_id,
        user_id=uuid.uuid4(),
    )
    denied = client.get(f"/api/fhir/Patient/{patient_id}/$export")
    assert denied.status_code == 403
    assert denied.json() == {"error": {"code": "patient_access_denied"}}


def test_dependent_otp_lifecycle_requires_dependent_confirmation(
    api_dependencies: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, cache, current, client = api_dependencies
    guardian_id, dependent_id = uuid.uuid4(), uuid.uuid4()
    guardian = _actor(guardian_id, UserRole.PATIENT)
    dependent = _actor(dependent_id, UserRole.PATIENT)
    current["actor"] = guardian
    dependent_user = SimpleNamespace(id=dependent_id, role=UserRole.PATIENT, full_name="Child")
    db.objects[(extended_api.User, dependent_id)] = dependent_user
    link: DependentLink | None = None

    db.scalar_callback = lambda: link
    db.rows = []

    def issue_test_otp(
        link_id: uuid.UUID,
        channel: str,
        *,
        ttl_seconds: int,
        redis_client: FakeRedis,
    ) -> str:
        redis_client.setex(otp_key(link_id, channel), ttl_seconds, "123456")
        return "123456"

    monkeypatch.setattr(extended_api, "issue_otp", issue_test_otp)
    monkeypatch.setattr(extended_api, "append_audit_entry", lambda *_args: None)
    created = client.post(
        "/api/dependents",
        json={
            "dependent_user_id": str(dependent_id),
            "relationship_label": "child",
        },
    )
    assert created.status_code == 201
    link_id = uuid.UUID(created.json()["id"])
    link = next(item for item in db.added if isinstance(item, DependentLink))

    db.scalar_callback = lambda: None
    guardian_confirm = client.post(
        f"/api/dependents/{link_id}/confirm",
        json={"code": "123456"},
    )
    assert guardian_confirm.status_code == 404
    current["actor"] = dependent
    db.scalar_callback = lambda: link
    confirmed = client.post(
        f"/api/dependents/{link_id}/confirm",
        json={"code": "123456"},
    )
    assert confirmed.status_code == 200
    assert client.post(
        f"/api/dependents/{link_id}/confirm",
        json={"code": "123456"},
    ).status_code == 400

    current["actor"] = guardian
    db.scalar_callback = lambda: link
    db.rows = [link]
    assert len(client.get("/api/dependents").json()) == 1
    removal = client.delete(f"/api/dependents/{link_id}")
    assert removal.status_code == 202
    current["actor"] = dependent
    db.scalar_callback = lambda: link
    removed = client.post(
        f"/api/dependents/{link_id}/confirm-removal",
        json={"code": "123456"},
    )
    assert removed.status_code == 200
    assert db.deleted == [link]
    assert cache.exists(f"dependent:confirmed:{link_id}") == 0


def test_band_pair_payload_and_lost_blocklist_lifecycle(
    api_dependencies: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _cache, current, client = api_dependencies
    user_id, patient_id = uuid.uuid4(), uuid.uuid4()
    actor = _actor(user_id, UserRole.PATIENT)
    current["actor"] = actor
    patient = SimpleNamespace(id=patient_id, user_id=user_id)
    db.scalar_results = [patient]
    monkeypatch.setattr(extended_api, "append_audit_entry", lambda *_args: None)

    paired = client.post("/api/band/pair", json={"tag_uid": "01020304050607"})
    assert paired.status_code == 201
    band = next(item for item in db.added if isinstance(item, Band))
    band.patient_id = patient_id
    band.tag_uid = bytes.fromhex("01020304050607")
    db.objects[(Band, band.id)] = band

    epoch = SimpleNamespace(epoch_number=1)
    db.scalar_results = [patient, None, epoch]
    db.rows = []
    monkeypatch.setattr(extended_api, "_unwrap_epoch_key", lambda _epoch: b"K" * 32)
    monkeypatch.setattr(
        extended_api,
        "_private_signing_key",
        lambda: b"unused-test-key",
    )
    monkeypatch.setattr(
        extended_api,
        "compile_and_sign_emergency_payload",
        lambda *_args, **_kwargs: b"C" * 128,
    )
    payload = client.get(f"/api/band/payload?band_id={band.id}")
    assert payload.status_code == 200
    assert payload.headers["content-type"] == "application/cbor"
    assert len(payload.content) <= 504

    db.scalar_results = [patient, band, None]
    lost = client.post(f"/api/band/{band.id}/lost")
    assert lost.status_code == 200
    assert band.is_active is False
    assert any(isinstance(item, BandBlocklist) for item in db.added)


def test_band_pair_rejects_invalid_uid_and_openapi_has_all_requested_operations(
    api_dependencies: Any,
) -> None:
    _db, _cache, current, client = api_dependencies
    current["actor"] = _actor(uuid.uuid4(), UserRole.PATIENT)
    invalid = client.post("/api/band/pair", json={"tag_uid": "not-a-uid"})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "request_validation_failed"

    paths = app.openapi()["paths"]
    expected = {
        "/api/admin/id-checks",
        "/api/admin/id-checks/{id_check_id}/decide",
        "/api/admin/physician-verifications",
        "/api/admin/physician-verifications/{physician_id}/decide",
        "/api/dependents",
        "/api/dependents/{dependent_id}/confirm",
        "/api/dependents/{dependent_id}",
        "/api/dependents/{dependent_id}/confirm-removal",
        "/api/documents",
        "/api/documents/{document_id}",
        "/api/correction-requests",
        "/api/fhir/Patient/{patient_id}/$export",
        "/api/admin/hospitals",
        "/api/admin/hospitals/{hospital_id}/rooms",
        "/api/physician/schedules",
        "/api/physicians/search",
        "/api/appointments/{appointment_id}/decide",
        "/api/appointments/{appointment_id}/cancel",
        "/api/appointments/{appointment_id}/reschedule",
        "/api/appointments/{appointment_id}/complete",
        "/api/appointments/{appointment_id}/rating",
        "/api/reports",
        "/api/assistant/message",
        "/api/emergency-contacts",
        "/api/band/pair",
        "/api/band/payload",
        "/api/band/{band_id}",
        "/api/band/{band_id}/lost",
        "/api/band/responder-keys",
        "/api/band/sync",
        "/api/band/sos",
        "/api/documents/{document_id}/file",
        "/api/review-tasks/{task_id}/decide",
        "/api/conflicts",
        "/api/conflicts/{conflict_id}/resolve",
    }
    assert expected <= paths.keys()
    assert sum(len(operations) for operations in paths.values()) >= 34


def test_search_uses_bound_parameters_and_report_keeps_html_as_text(
    api_dependencies: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _cache, current, client = api_dependencies
    current["actor"] = _actor(uuid.uuid4(), UserRole.PATIENT)
    injection = "cardiology%' OR 1=1 --"
    response = client.get("/api/physicians/search", params={"specialty": injection})
    assert response.status_code == 200
    statement = db.executed_statement
    assert statement is not None
    assert injection.casefold() not in str(statement).casefold()
    bound_values = statement.compile().params.values()  # type: ignore[attr-defined]
    assert any(injection.casefold() in str(value).casefold() for value in bound_values)

    monkeypatch.setattr(extended_api, "append_audit_entry", lambda *_args: None)
    script_text = "<script>alert(1)</script>"
    report_response = client.post(
        "/api/reports",
        json={"reason": "unsafe content", "details": script_text},
    )
    assert report_response.status_code == 201
    report = next(item for item in db.added if isinstance(item, Report))
    assert report.details == script_text
    assert script_text not in report_response.text


def test_band_sos_event_id_is_idempotent(
    api_dependencies: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _cache, current, client = api_dependencies
    user_id, patient_id, band_id, event_id = (
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
    )
    current["actor"] = _actor(user_id, UserRole.PATIENT)
    patient = SimpleNamespace(id=patient_id, user_id=user_id)
    band = SimpleNamespace(id=band_id, patient_id=patient_id)
    db.objects[(Band, band_id)] = band
    monkeypatch.setattr(extended_api, "append_audit_entry", lambda *_args: None)
    request = {
        "band_id": str(band_id),
        "event_id": str(event_id),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }

    db.scalar_results = [patient]
    received = client.post("/api/band/sos", json=request)
    assert received.status_code == 202
    db.scalar_results = [patient]
    replayed = client.post("/api/band/sos", json=request)
    assert replayed.status_code == 409
    assert replayed.json() == {"error": {"code": "sos_event_replayed"}}


def test_epoch_keys_are_wrapped_and_authenticated() -> None:
    epoch_key = b"E" * 32
    master_key = b"M" * 32
    wrapped = wrap_epoch_key(epoch_key, master_key, 7)
    assert len(wrapped) == 60
    assert unwrap_epoch_key(wrapped, master_key, 7) == epoch_key
    with pytest.raises(ValueError, match="authentication"):
        unwrap_epoch_key(wrapped, b"N" * 32, 7)


def test_appointment_completion_revokes_temporary_consent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    physician_id = uuid.uuid4()
    appointment = SimpleNamespace(
        id=uuid.uuid4(),
        patient_id=uuid.uuid4(),
        physician_id=physician_id,
        slot_id=uuid.uuid4(),
        status=AppointmentStatus.ACCEPTED,
    )
    slot = SimpleNamespace(id=appointment.slot_id, status=SlotStatus.BOOKED)
    physician = SimpleNamespace(id=physician_id, approved=True)
    consent = SimpleNamespace(id=uuid.uuid4(), revoked_at=None)
    db = FakeSession()
    db.scalar_results = [appointment, slot, physician, consent]
    actor = _actor(uuid.uuid4(), UserRole.PHYSICIAN)
    monkeypatch.setattr(extended_api.scheduling_api, "append_audit_entry", lambda *_args: None)

    response = extended_api.complete_appointment(appointment.id, db, actor)  # type: ignore[arg-type]

    assert response["status"] == "Completed"
    assert appointment.status is AppointmentStatus.COMPLETED
    assert consent.revoked_at is not None
    assert db.commit_count == 1
