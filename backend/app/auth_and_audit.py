"""Authentication, three-role RBAC, explicit consent, and audit endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator
from redis import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.crypto import (
    create_access_token,
    hash_password,
    revoke_access_token,
    verify_access_token,
    verify_password,
)
from app.core.redis_client import get_redis_client
from app.database import get_db
from app.models.audit import (
    AuditEventType,
    AuditLedgerEntry,
    Consent,
    ConsentType,
)
from app.models.clinical import FhirResource, Patient
from app.models.identity import PhysicianProfile, User, UserRole
from app.models.scheduling import Appointment
from app.services.audit_ledger import append_audit_entry, verify_audit_chain

router = APIRouter(prefix="/api", tags=["auth", "audit"])
bearer = HTTPBearer(auto_error=False)


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=128)
    full_name: str = Field(min_length=1, max_length=200)
    role: Literal["patient", "physician"]
    license_number: str | None = Field(default=None, min_length=1, max_length=64)
    specialty: str | None = Field(default=None, min_length=1, max_length=120)
    hospital_id: uuid.UUID | None = None

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized.count("@") != 1:
            raise ValueError("email must be a valid address")
        local, domain = normalized.rsplit("@", 1)
        if (
            not local
            or not domain
            or "." not in domain
            or domain.startswith(".")
            or domain.endswith(".")
            or any(character.isspace() for character in normalized)
        ):
            raise ValueError("email must be a valid address")
        return normalized

    @field_validator("full_name", "license_number", "specialty")
    @classmethod
    def trim_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized.count("@") != 1:
            raise ValueError("email must be a valid address")
        local, domain = normalized.rsplit("@", 1)
        if (
            not local
            or not domain
            or "." not in domain
            or domain.startswith(".")
            or domain.endswith(".")
            or any(character.isspace() for character in normalized)
        ):
            raise ValueError("email must be a valid address")
        return normalized


class ExplicitConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: uuid.UUID
    physician_id: uuid.UUID
    purpose: str = Field(min_length=1, max_length=200)

    @field_validator("purpose")
    @classmethod
    def trim_purpose(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("purpose must not be blank")
        return normalized


class RecordViewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: uuid.UUID


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
    redis_client: Redis = Depends(get_redis_client),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="authentication_required")
    try:
        claims = verify_access_token(
            credentials.credentials,
            settings.jwt_secret_key.get_secret_value(),
            redis_client,
        )
        user_id = uuid.UUID(claims.subject)
    except ValueError as error:
        raise HTTPException(status_code=401, detail="invalid_or_expired_token") from error
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="inactive_or_unknown_user")
    if claims.role != user.role.value:
        raise HTTPException(status_code=401, detail="token_role_mismatch")
    return user


def require_roles(*roles: UserRole) -> Callable[..., User]:
    def dependency(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail="forbidden_role")
        return user

    return dependency


def _patient_for_actor(db: Session, actor: User, patient_id: uuid.UUID) -> Patient:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    if actor.role is not UserRole.PATIENT or patient.user_id != actor.id:
        raise HTTPException(status_code=403, detail="patient_access_denied")
    return patient


def physician_has_patient_access(
    db: Session,
    physician_id: uuid.UUID,
    patient_id: uuid.UUID,
) -> bool:
    explicit = db.scalar(
        select(Consent.id).where(
            Consent.patient_id == patient_id,
            Consent.physician_id == physician_id,
            Consent.consent_type == ConsentType.EXPLICIT,
            Consent.revoked_at.is_(None),
        )
    )
    if explicit is not None:
        return True
    appointment_consent = db.scalar(
        select(Consent.id)
        .join(Appointment, Consent.appointment_id == Appointment.id)
        .where(
            Consent.patient_id == patient_id,
            Consent.physician_id == physician_id,
            Consent.consent_type == ConsentType.APPOINTMENT_TEMP,
            Consent.revoked_at.is_(None),
            Appointment.status.in_(("Requested", "Accepted")),
            Appointment.slot_id.is_not(None),
        )
    )
    return appointment_consent is not None


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)) -> dict[str, object]:
    if payload.role == "physician" and (
        payload.license_number is None or payload.specialty is None
    ):
        raise HTTPException(status_code=422, detail="physician_profile_fields_required")
    if db.scalar(select(User.id).where(User.email == payload.email)) is not None:
        raise HTTPException(status_code=409, detail="email_already_registered")

    user = User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
        role=UserRole(payload.role),
        is_active=True,
    )
    db.add(user)
    try:
        db.flush()
        if user.role is UserRole.PATIENT:
            profile: Patient | PhysicianProfile = Patient(user_id=user.id)
        else:
            profile = PhysicianProfile(
                user_id=user.id,
                license_number=payload.license_number or "",
                specialty=payload.specialty or "",
                hospital_id=payload.hospital_id,
                approved=False,
            )
        db.add(profile)
        db.flush()
        append_audit_entry(
            db,
            user.id,
            AuditEventType.USER_REGISTERED,
            {"role": user.role.value, "profile_id": str(profile.id)},
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="registration_conflict") from error

    token = create_access_token(
        user.id,
        user.role.value,
        settings.jwt_secret_key.get_secret_value(),
        expires_minutes=settings.access_token_expire_minutes,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "role": user.role.value,
        "profile_id": str(profile.id),
        "physician_approved": profile.approved if isinstance(profile, PhysicianProfile) else None,
    }


@router.post("/auth/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> dict[str, object]:
    user = db.scalar(select(User).where(User.email == payload.email))
    if user is None or not user.is_active or not verify_password(
        payload.password, user.hashed_password
    ):
        raise HTTPException(status_code=401, detail="invalid_credentials")

    append_audit_entry(db, user.id, AuditEventType.USER_LOGIN, {})
    db.commit()
    token = create_access_token(
        user.id,
        user.role.value,
        settings.jwt_secret_key.get_secret_value(),
        expires_minutes=settings.access_token_expire_minutes,
    )
    response: dict[str, object] = {
        "access_token": token,
        "token_type": "bearer",
        "role": user.role.value,
        "profile_id": None,
        "physician_approved": None,
    }
    if user.role is UserRole.PATIENT:
        profile = db.scalar(select(Patient).where(Patient.user_id == user.id))
        response["profile_id"] = str(profile.id) if profile is not None else None
    elif user.role is UserRole.PHYSICIAN:
        profile = db.scalar(select(PhysicianProfile).where(PhysicianProfile.user_id == user.id))
        response["profile_id"] = str(profile.id) if profile is not None else None
        response["physician_approved"] = profile.approved if profile is not None else False
    return response


@router.get("/auth/me")
def get_current_session(actor: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    profile_id: uuid.UUID | None = None
    physician_approved: bool | None = None
    if actor.role is UserRole.PATIENT:
        profile = db.scalar(select(Patient).where(Patient.user_id == actor.id))
        profile_id = profile.id if profile is not None else None
    elif actor.role is UserRole.PHYSICIAN:
        profile = db.scalar(select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id))
        profile_id = profile.id if profile is not None else None
        physician_approved = profile.approved if profile is not None else False
    return {
        "user_id": str(actor.id),
        "role": actor.role.value,
        "profile_id": str(profile_id) if profile_id else None,
        "physician_approved": physician_approved,
    }


@router.post("/admin/physicians/{physician_id}/approve")
def approve_physician(
    physician_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[str, object]:
    physician = db.scalar(
        select(PhysicianProfile)
        .where(PhysicianProfile.id == physician_id)
        .with_for_update()
    )
    if physician is None:
        raise HTTPException(status_code=404, detail="physician_profile_not_found")
    if physician.approved:
        raise HTTPException(status_code=409, detail="physician_already_approved")
    physician.approved = True
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.PHYSICIAN_APPROVED,
        {"physician_id": str(physician.id)},
    )
    db.commit()
    return {"physician_id": str(physician.id), "approved": True}


@router.post("/auth/logout")
def logout(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    _actor: User = Depends(current_user),
    redis_client: Redis = Depends(get_redis_client),
) -> dict[str, bool]:
    if credentials is None:
        raise HTTPException(status_code=401, detail="authentication_required")
    try:
        revoke_access_token(
            credentials.credentials,
            settings.jwt_secret_key.get_secret_value(),
            redis_client,
        )
    except ValueError as error:
        raise HTTPException(status_code=401, detail="invalid_or_expired_token") from error
    return {"revoked": True}


@router.post("/audit/consent", status_code=status.HTTP_201_CREATED)
def grant_explicit_consent(
    payload: ExplicitConsentRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    patient = _patient_for_actor(db, actor, payload.patient_id)
    physician = db.get(PhysicianProfile, payload.physician_id)
    if physician is None or not physician.approved:
        raise HTTPException(status_code=404, detail="approved_physician_not_found")
    existing = db.scalar(
        select(Consent).where(
            Consent.patient_id == patient.id,
            Consent.physician_id == physician.id,
            Consent.purpose == payload.purpose,
            Consent.consent_type == ConsentType.EXPLICIT,
            Consent.revoked_at.is_(None),
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="consent_already_active")
    consent = Consent(
        patient_id=patient.id,
        physician_id=physician.id,
        consent_type=ConsentType.EXPLICIT,
        purpose=payload.purpose,
        granted_by_user_id=actor.id,
    )
    db.add(consent)
    try:
        db.flush()
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.CONSENT_GRANTED,
            {"consent_id": str(consent.id), "patient_id": str(patient.id), "physician_id": str(physician.id)},
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="consent_transaction_conflict") from error
    return {"consent_id": str(consent.id), "consent_type": ConsentType.EXPLICIT.value}


@router.post("/audit/consent/{consent_id}/revoke")
def revoke_consent(
    consent_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    consent = db.get(Consent, consent_id)
    if consent is None:
        raise HTTPException(status_code=404, detail="consent_not_found")
    patient = db.get(Patient, consent.patient_id)
    if patient is None or patient.user_id != actor.id:
        raise HTTPException(status_code=403, detail="consent_access_denied")
    if consent.revoked_at is not None:
        raise HTTPException(status_code=409, detail="consent_already_revoked")
    consent.revoked_at = datetime.now(timezone.utc)
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.CONSENT_REVOKED,
        {"consent_id": str(consent.id), "patient_id": str(patient.id)},
    )
    db.commit()
    return {"consent_id": str(consent.id), "revoked_at": consent.revoked_at.isoformat()}


@router.get("/audit/ledger")
def ledger(
    db: Session = Depends(get_db),
    _actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[dict[str, object]]:
    entries = db.scalars(select(AuditLedgerEntry).order_by(AuditLedgerEntry.sequence)).all()
    return [
        {
            "id": str(entry.id),
            "sequence": entry.sequence,
            "actor_id": str(entry.actor_id) if entry.actor_id else None,
            "event_type": entry.event_type.value,
            "details": entry.details,
            "previous_hash": entry.previous_hash,
            "entry_hash": entry.entry_hash,
            "created_at": entry.created_at.isoformat(),
        }
        for entry in entries
    ]


@router.get("/audit/ledger/verify")
def verify_ledger(
    db: Session = Depends(get_db),
    _actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[str, bool]:
    entries = db.scalars(select(AuditLedgerEntry).order_by(AuditLedgerEntry.sequence)).all()
    return {"valid": verify_audit_chain(entries)}


@router.post("/audit/clinical-records")
def view_clinical_records(
    payload: RecordViewRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, object]:
    patient = db.get(Patient, payload.patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    if actor.role is UserRole.PATIENT:
        if patient.user_id != actor.id:
            raise HTTPException(status_code=403, detail="patient_access_denied")
    elif actor.role is UserRole.PHYSICIAN:
        physician = db.scalar(select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id))
        if physician is None or not physician.approved:
            raise HTTPException(status_code=403, detail="approved_physician_required")
        if not physician_has_patient_access(db, physician.id, patient.id):
            raise HTTPException(status_code=403, detail="patient_consent_required")
    else:
        raise HTTPException(status_code=403, detail="forbidden_role")

    resources = db.scalars(
        select(FhirResource)
        .where(FhirResource.patient_id == patient.id)
        .order_by(FhirResource.created_at.desc())
    ).all()
    if actor.role is UserRole.PHYSICIAN:
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.DOCUMENT_REVIEWED,
            {"patient_id": str(patient.id), "resource_count": len(resources)},
        )
        db.commit()
    return {
        "patient_id": str(patient.id),
        "resources": [
            {
                "id": str(resource.id),
                "resource_type": resource.resource_type,
                "resource": resource.resource,
                "verification_state": resource.verification_state.value,
                "is_current": resource.is_current,
            }
            for resource in resources
        ],
    }
