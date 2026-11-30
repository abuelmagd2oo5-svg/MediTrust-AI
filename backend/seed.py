"""Provision safe local demonstration data and an environment-configured admin."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.crypto import hash_password, wrap_epoch_key
from app.database import SessionLocal, init_db
from app.models.clinical import (
    FhirResource,
    Patient,
    VerificationState,
)
from app.models.device import KeyEpoch
from app.models.identity import (
    DependentLink,
    IdCheck,
    PhysicianProfile,
    User,
    UserRole,
)
from app.models.scheduling import (
    Hospital,
    Room,
    Schedule,
    Slot,
    SlotStatus,
)

SEED_ADMIN_REQUIRED = (
    "Set MEDTRUST_ADMIN_EMAIL and a MEDTRUST_ADMIN_PASSWORD of at least "
    "12 characters before running the seed."
)

def _provision_admin(session: Session) -> User:
    email = settings.admin_email.strip().lower() if settings.admin_email else ""
    password = (
        settings.admin_password.get_secret_value()
        if settings.admin_password is not None
        else ""
    )
    if not email or len(password) < 12:
        raise ValueError(SEED_ADMIN_REQUIRED)
    existing = session.scalar(select(User).where(User.email == email))
    if existing is not None:
        if existing.role is not UserRole.ADMIN:
            raise ValueError("Configured admin email belongs to a non-admin account")
        return existing
    admin = User(
        email=email,
        full_name=settings.admin_name.strip(),
        role=UserRole.ADMIN,
        hashed_password=hash_password(password),
        is_active=True,
    )
    session.add(admin)
    session.flush()
    return admin


def _seed_user(
    session: Session,
    *,
    email: str,
    full_name: str,
    role: UserRole,
    password: str | None = None,
) -> User:
    user = session.scalar(select(User).where(User.email == email))
    if user is not None:
        if user.role is not role:
            raise ValueError(f"Seed email {email} belongs to a different role")
        user.is_active = True
        return user
    if password is None:
        password = secrets.token_urlsafe(32)
    user = User(
        email=email,
        full_name=full_name,
        role=role,
        hashed_password=hash_password(password),
        is_active=True,
    )
    session.add(user)
    session.flush()
    return user


def _seed_patient_profile(session: Session, user: User) -> Patient:
    patient = session.scalar(select(Patient).where(Patient.user_id == user.id))
    if patient is not None:
        return patient
    patient = Patient(user_id=user.id, preferred_language="en")
    session.add(patient)
    session.flush()
    return patient


def _seed_hospital(session: Session) -> tuple[Hospital, list[Room]]:
    hospital = session.scalar(
        select(Hospital).where(Hospital.name == "MediTrust Central Hospital")
    )
    if hospital is None:
        hospital = Hospital(
            name="MediTrust Central Hospital",
            timezone_name="Africa/Cairo",
        )
        session.add(hospital)
        session.flush()
    rooms: list[Room] = []
    for code, name in (("CARD-01", "Cardiology Clinic"), ("GEN-01", "General Clinic")):
        room = session.scalar(
            select(Room).where(
                Room.hospital_id == hospital.id,
                Room.room_code == code,
            )
        )
        if room is None:
            room = Room(hospital_id=hospital.id, room_code=code, name=name)
            session.add(room)
            session.flush()
        rooms.append(room)
    return hospital, rooms


def _seed_slots(
    session: Session,
    physician: PhysicianProfile,
    hospital: Hospital,
    room: Room,
) -> None:
    starts = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(days=1)
    starts = starts.replace(minute=(starts.minute // 30) * 30)
    ends = starts + timedelta(hours=2)
    schedule = session.scalar(
        select(Schedule).where(
            Schedule.physician_id == physician.id,
            Schedule.starts_at == starts,
        )
    )
    if schedule is None:
        schedule = Schedule(
            physician_id=physician.id,
            hospital_id=hospital.id,
            room_id=room.id,
            starts_at=starts,
            ends_at=ends,
        )
        session.add(schedule)
        session.flush()
    for slot_number in range(4):
        start_time = starts + timedelta(minutes=30 * slot_number)
        existing = session.scalar(
            select(Slot).where(
                Slot.physician_id == physician.id,
                Slot.start_time == start_time,
            )
        )
        if existing is None:
            session.add(
                Slot(
                    schedule_id=schedule.id,
                    physician_id=physician.id,
                    start_time=start_time,
                    end_time=start_time + timedelta(minutes=30),
                    status=SlotStatus.AVAILABLE,
                )
            )


def _seed_verified_patient_facts(
    session: Session,
    *,
    patient: Patient,
    patient_user: User,
    admin: User,
) -> None:
    existing_check = session.scalar(
        select(IdCheck).where(
            IdCheck.user_id == patient_user.id,
            IdCheck.verification_state == VerificationState.S_VER,
        )
    )
    if existing_check is None:
        digest_key = settings.jwt_secret_key.get_secret_value().encode("utf-8")
        national_id_hash = hmac.new(
            digest_key,
            b"meditrust:seed:verified-patient",
            hashlib.sha256,
        ).hexdigest()
        session.add(
            IdCheck(
                user_id=patient_user.id,
                submitted_by_user_id=admin.id,
                national_id_hash=national_id_hash,
                document_ref="seed://synthetic-verified-id",
                confidence_score=1.0,
                verification_state=VerificationState.S_VER,
                reviewed_by_user_id=admin.id,
                reviewed_at=datetime.now(timezone.utc),
            )
        )
    seeded_facts = {
        "blood_group": ("Observation", "O+", False),
        "allergy": ("AllergyIntolerance", "Penicillin", True),
    }
    for attribute_key, (resource_type, value, critical) in seeded_facts.items():
        existing = session.scalars(
            select(FhirResource).where(
                FhirResource.patient_id == patient.id,
                FhirResource.resource_type == resource_type,
                FhirResource.is_current.is_(True),
                FhirResource.verification_state == VerificationState.S_VER,
            )
        ).all()
        if any(item.resource.get("attribute_key") == attribute_key for item in existing):
            continue
        session.add(
            FhirResource(
                patient_id=patient.id,
                resource_type=resource_type,
                resource={
                    "identity_key": attribute_key,
                    "attribute_key": attribute_key,
                    "value": value,
                    "severe": attribute_key == "allergy",
                },
                verification_state=VerificationState.S_VER,
                is_current=True,
                critical_attribute=critical,
                verified_by_user_id=admin.id,
                verified_at=datetime.now(timezone.utc),
            )
        )


def _seed_epoch(session: Session) -> None:
    if session.scalar(select(KeyEpoch.id).where(KeyEpoch.is_active.is_(True))) is not None:
        return
    master_secret = settings.band_master_key_hex
    if master_secret is None or not master_secret.get_secret_value():
        raise ValueError(
            "Set BAND_MASTER_KEY_HEX to a 32-byte key before creating the active KeyEpoch"
        )
    epoch_key = secrets.token_bytes(32)
    session.add(
        KeyEpoch(
            epoch_number=1,
            wrapped_epoch_key=wrap_epoch_key(
                epoch_key,
                bytes.fromhex(master_secret.get_secret_value()),
                1,
            ),
            starts_at=datetime.now(timezone.utc),
            is_active=True,
        )
    )


def seed(session: Session) -> None:
    admin = _provision_admin(session)
    hospital, rooms = _seed_hospital(session)
    physician_user = _seed_user(
        session,
        email="seed.physician@meditrust.example",
        full_name="MediTrust Cardiology Physician",
        role=UserRole.PHYSICIAN,
    )
    physician = session.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == physician_user.id)
    )
    if physician is None:
        physician = PhysicianProfile(
            user_id=physician_user.id,
            license_number="SEED-CARD-001",
            specialty="Cardiology",
            approved=True,
            hospital_id=hospital.id,
        )
        session.add(physician)
        session.flush()
    else:
        physician.approved = True
        physician.hospital_id = hospital.id

    patient_user = _seed_user(
        session,
        email="seed.patient@meditrust.example",
        full_name="MediTrust Demo Patient",
        role=UserRole.PATIENT,
    )
    patient = _seed_patient_profile(session, patient_user)
    _seed_verified_patient_facts(
        session,
        patient=patient,
        patient_user=patient_user,
        admin=admin,
    )

    dependent_user = _seed_user(
        session,
        email="seed.dependent@meditrust.example",
        full_name="MediTrust Demo Dependent",
        role=UserRole.PATIENT,
    )
    _seed_patient_profile(session, dependent_user)
    link = session.scalar(
        select(DependentLink).where(
            DependentLink.guardian_user_id == patient_user.id,
            DependentLink.dependent_user_id == dependent_user.id,
        )
    )
    if link is None:
        session.add(
            DependentLink(
                guardian_user_id=patient_user.id,
                dependent_user_id=dependent_user.id,
                relationship_label="child",
            )
        )

    _seed_slots(session, physician, hospital, rooms[0])
    _seed_epoch(session)


def main() -> None:
    init_db()
    with SessionLocal() as session:
        try:
            seed(session)
            session.commit()
        except (ValueError, SQLAlchemyError):
            session.rollback()
            raise


if __name__ == "__main__":
    main()
