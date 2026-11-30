"""Tests for appointment/consent atomicity, transitions, and device crypto."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import cbor2
import pytest
from fastapi import HTTPException
from sqlalchemy import UniqueConstraint
from sqlalchemy.exc import IntegrityError

from app import scheduling_api
from app.core.crypto import (
    VerifiedEmergencyRecord,
    compile_and_sign_emergency_payload,
    derive_band_key_hkdf,
    generate_ecdsa_keypair,
    verify_and_decrypt_emergency_payload,
)
from app.models.audit import Consent, ConsentType
from app.models.clinical import VerificationState
from app.models.identity import PhysicianProfile, UserRole
from app.models.scheduling import (
    Appointment,
    AppointmentStatus,
    Slot,
    SlotStatus,
)


class FakeSession:
    def __init__(
        self,
        scalar_results: list[object],
        *,
        physician: object | None = None,
        fail_flush_number: int | None = None,
    ) -> None:
        self.scalar_results = scalar_results
        self.physician = physician
        self.fail_flush_number = fail_flush_number
        self.flush_count = 0
        self.added: list[object] = []
        self.commit_count = 0
        self.rollback_count = 0

    def scalar(self, _statement: object) -> object:
        if not self.scalar_results:
            raise AssertionError("Unexpected database query")
        return self.scalar_results.pop(0)

    def get(self, model: type, _identity: object) -> object | None:
        if model is PhysicianProfile:
            return self.physician
        return None

    def add(self, instance: object) -> None:
        self.added.append(instance)

    def flush(self) -> None:
        self.flush_count += 1
        if self.fail_flush_number == self.flush_count:
            raise IntegrityError("insert", {}, RuntimeError("unique constraint"))
        for instance in self.added:
            if getattr(instance, "id", None) is None:
                instance.id = uuid.uuid4()

    def commit(self) -> None:
        self.commit_count += 1

    def rollback(self) -> None:
        self.rollback_count += 1

    def refresh(self, _instance: object) -> None:
        return None


def _slot(physician_id: uuid.UUID, status: SlotStatus = SlotStatus.AVAILABLE) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=uuid.uuid4(),
        physician_id=physician_id,
        start_time=now + timedelta(days=1),
        end_time=now + timedelta(days=1, minutes=30),
        status=status,
    )


def test_appointment_and_temporary_consent_commit_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patient_id = uuid.uuid4()
    physician_id = uuid.uuid4()
    actor = SimpleNamespace(id=uuid.uuid4(), role=UserRole.PATIENT)
    patient = SimpleNamespace(id=patient_id)
    physician = SimpleNamespace(id=physician_id, approved=True)
    slot = _slot(physician_id)
    db = FakeSession([patient, slot], physician=physician)
    ledger: list[tuple[object, ...]] = []
    monkeypatch.setattr(scheduling_api, "append_audit_entry", lambda *args: ledger.append(args))

    response = scheduling_api.book_appointment(
        scheduling_api.BookingRequest(slot_id=slot.id),
        db,  # type: ignore[arg-type]
        actor,  # type: ignore[arg-type]
    )

    appointment = next(item for item in db.added if isinstance(item, Appointment))
    consent = next(item for item in db.added if isinstance(item, Consent))
    assert response["status"] == "Requested"
    assert appointment.status is AppointmentStatus.REQUESTED
    assert consent.consent_type is ConsentType.APPOINTMENT_TEMP
    assert consent.appointment_id == appointment.id
    assert consent.patient_id == appointment.patient_id
    assert consent.physician_id == appointment.physician_id
    assert slot.status is SlotStatus.BOOKED
    assert db.commit_count == 1
    assert db.rollback_count == 0
    assert len(ledger) == 1


def test_failed_consent_insert_rolls_back_appointment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    physician_id = uuid.uuid4()
    actor = SimpleNamespace(id=uuid.uuid4(), role=UserRole.PATIENT)
    slot = _slot(physician_id)
    db = FakeSession(
        [SimpleNamespace(id=uuid.uuid4()), slot],
        physician=SimpleNamespace(id=physician_id, approved=True),
        fail_flush_number=2,
    )
    monkeypatch.setattr(scheduling_api, "append_audit_entry", lambda *_args: None)
    with pytest.raises(HTTPException) as error:
        scheduling_api.book_appointment(
            scheduling_api.BookingRequest(slot_id=slot.id),
            db,  # type: ignore[arg-type]
            actor,  # type: ignore[arg-type]
        )
    assert error.value.status_code == 409
    assert error.value.detail == "appointment_booking_conflict"
    assert db.commit_count == 0
    assert db.rollback_count == 1
    assert slot.status is SlotStatus.AVAILABLE


@pytest.mark.parametrize(
    ("initial", "target", "expected_slot"),
    [
        (AppointmentStatus.REQUESTED, "Rejected", SlotStatus.UNAVAILABLE),
        (AppointmentStatus.ACCEPTED, "Completed", SlotStatus.BOOKED),
    ],
)
def test_terminal_physician_transition_revokes_temporary_consent(
    monkeypatch: pytest.MonkeyPatch,
    initial: AppointmentStatus,
    target: str,
    expected_slot: SlotStatus,
) -> None:
    physician_id = uuid.uuid4()
    appointment = SimpleNamespace(
        id=uuid.uuid4(),
        patient_id=uuid.uuid4(),
        physician_id=physician_id,
        slot_id=uuid.uuid4(),
        status=initial,
    )
    slot = SimpleNamespace(id=appointment.slot_id, status=SlotStatus.BOOKED)
    consent = SimpleNamespace(id=uuid.uuid4(), revoked_at=None)
    physician = SimpleNamespace(id=physician_id, approved=True)
    db = FakeSession([appointment, slot, physician, consent])
    actor = SimpleNamespace(id=uuid.uuid4(), role=UserRole.PHYSICIAN)
    audit_events: list[object] = []
    monkeypatch.setattr(
        scheduling_api,
        "append_audit_entry",
        lambda _db, _actor, event, _details: audit_events.append(event),
    )

    response = scheduling_api.update_appointment_status(
        appointment.id,
        scheduling_api.AppointmentStatusRequest(status=target),  # type: ignore[arg-type]
        db,  # type: ignore[arg-type]
        actor,  # type: ignore[arg-type]
    )

    assert response["status"] == target
    assert appointment.status.value == target
    assert consent.revoked_at is not None
    assert slot.status is expected_slot
    assert db.commit_count == 1
    assert len(audit_events) == 2


def test_patient_cannot_cancel_another_patients_appointment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    appointment = SimpleNamespace(
        id=uuid.uuid4(),
        patient_id=uuid.uuid4(),
        physician_id=uuid.uuid4(),
        slot_id=uuid.uuid4(),
        status=AppointmentStatus.REQUESTED,
    )
    slot = SimpleNamespace(id=appointment.slot_id, status=SlotStatus.BOOKED)
    db = FakeSession([appointment, slot, SimpleNamespace(id=uuid.uuid4())])
    actor = SimpleNamespace(id=uuid.uuid4(), role=UserRole.PATIENT)
    monkeypatch.setattr(scheduling_api, "append_audit_entry", lambda *_args: None)
    with pytest.raises(HTTPException) as error:
        scheduling_api.update_appointment_status(
            appointment.id,
            scheduling_api.AppointmentStatusRequest(status="Cancelled"),
            db,  # type: ignore[arg-type]
            actor,  # type: ignore[arg-type]
        )
    assert error.value.status_code == 403
    assert db.commit_count == 0


def test_database_constraints_enforce_unique_slots_and_appointments() -> None:
    slot_constraints = {
        constraint.name
        for constraint in Slot.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    appointment_constraints = {
        constraint.name
        for constraint in Appointment.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert "uq_slot_physician_start" in slot_constraints
    assert "uq_appointment_physician_slot" in appointment_constraints
    assert Appointment.__table__.c.status.type.enums == [
        "Requested",
        "Accepted",
        "Rejected",
        "Cancelled",
        "Completed",
    ]
    assert Consent.__table__.c.consent_type.type.enums == ["Appointment_Temp", "Explicit"]


def test_smart_band_payload_round_trip_filters_unverified_and_non_emergency_facts() -> None:
    private_key, public_key = generate_ecdsa_keypair()
    epoch_key = b"K" * 32
    key_id = b"I" * 16
    tag_uid = b"U" * 7
    records = [
        VerifiedEmergencyRecord("blood_group", "O+", VerificationState.S_VER),
        VerifiedEmergencyRecord("allergy", "penicillin", VerificationState.S_VER, severe=True),
        VerifiedEmergencyRecord("allergy", "pollen", VerificationState.S_VER, severe=False),
        VerifiedEmergencyRecord("condition", "diabetes", VerificationState.S_VER, chronic=True),
        VerifiedEmergencyRecord("condition", "cold", VerificationState.S_VER, chronic=False),
        VerifiedEmergencyRecord("allergy", "unverified", VerificationState.S_PEND, severe=True),
        VerifiedEmergencyRecord(
            "emergency_contact",
            {"name": "Maya", "phone": "+201000000000", "relationship": "sister"},
            VerificationState.S_VER,
        ),
        VerifiedEmergencyRecord(
            "emergency_contact",
            {"name": "Hidden", "phone": "+201111111111"},
            VerificationState.S_PEND,
        ),
    ]
    now = datetime(2026, 2, 1, tzinfo=timezone.utc)
    payload = compile_and_sign_emergency_payload(
        records,
        epoch_key,
        key_id,
        tag_uid,
        private_key,
        now=now,
    )
    result = verify_and_decrypt_emergency_payload(
        payload,
        epoch_key,
        public_key,
        expected_key_id=key_id,
        expected_tag_uid=tag_uid,
        now=now + timedelta(hours=1),
    )
    assert result == {
        "blood_group": "O+",
        "allergies": ["penicillin"],
        "conditions": ["diabetes"],
        "emergency_contacts": [
            {"name": "Maya", "phone": "+201000000000", "relationship": "sister"}
        ],
    }
    assert len(payload) <= 504


def test_smart_band_signature_uid_expiry_and_oversize_are_rejected() -> None:
    private_key, public_key = generate_ecdsa_keypair()
    epoch_key = b"E" * 32
    key_id = b"K" * 16
    tag_uid = b"T" * 7
    now = datetime(2026, 3, 1, tzinfo=timezone.utc)
    payload = compile_and_sign_emergency_payload(
        [], epoch_key, key_id, tag_uid, private_key, validity_hours=1, now=now
    )
    envelope = cbor2.loads(payload)
    envelope[3] = bytes([envelope[3][0] ^ 1]) + envelope[3][1:]
    tampered = cbor2.dumps(envelope, canonical=True)
    with pytest.raises(ValueError, match="signature"):
        verify_and_decrypt_emergency_payload(
            tampered,
            epoch_key,
            public_key,
            expected_key_id=key_id,
            expected_tag_uid=tag_uid,
            now=now,
        )
    with pytest.raises(ValueError, match="tag UID mismatch"):
        verify_and_decrypt_emergency_payload(
            payload,
            epoch_key,
            public_key,
            expected_key_id=key_id,
            expected_tag_uid=b"X" * 7,
            now=now,
        )
    with pytest.raises(ValueError, match="expired"):
        verify_and_decrypt_emergency_payload(
            payload,
            epoch_key,
            public_key,
            expected_key_id=key_id,
            expected_tag_uid=tag_uid,
            now=now + timedelta(hours=2),
        )
    with pytest.raises(ValueError, match="504"):
        compile_and_sign_emergency_payload(
            [
                VerifiedEmergencyRecord(
                    "allergy",
                    f"{index}:" + "x" * 120,
                    VerificationState.S_VER,
                    severe=True,
                )
                for index in range(10)
            ],
            epoch_key,
            key_id,
            tag_uid,
            private_key,
            now=now,
        )


def test_smart_band_rejects_multiple_verified_blood_groups() -> None:
    private_key, _public_key = generate_ecdsa_keypair()
    records = [
        VerifiedEmergencyRecord("blood_group", "A+", VerificationState.S_VER),
        VerifiedEmergencyRecord("blood_group", "O+", VerificationState.S_VER),
    ]
    with pytest.raises(ValueError, match="Multiple distinct"):
        compile_and_sign_emergency_payload(
            records,
            b"E" * 32,
            b"K" * 16,
            b"T" * 7,
            private_key,
        )


def test_band_hkdf_requires_exact_identifiers_and_epoch_key() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        derive_band_key_hkdf(b"short", b"K" * 16, b"T" * 7)
    with pytest.raises(ValueError, match="16 bytes"):
        derive_band_key_hkdf(b"E" * 32, b"short", b"T" * 7)
    with pytest.raises(ValueError, match="7 bytes"):
        derive_band_key_hkdf(b"E" * 32, b"K" * 16, b"short")
