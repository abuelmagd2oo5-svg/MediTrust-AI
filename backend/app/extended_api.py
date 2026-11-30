"""Administrative, dependent, document, scheduling, social, and band endpoints."""

from __future__ import annotations

import base64
import binascii
import asyncio
import hashlib
import hmac
import json
import logging
import uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from google.genai.errors import APIError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app import scheduling_api
from app.auth_and_audit import (
    current_user,
    physician_has_patient_access,
    require_roles,
)
from app.clinical_ocr import classify_extraction_state
from app.config import settings
from app.core.crypto import (
    VerifiedEmergencyRecord,
    compile_and_sign_emergency_payload,
    unwrap_epoch_key,
    verify_and_decrypt_emergency_payload,
)
from app.core.redis_client import get_redis_client, issue_otp, verify_otp
from app.database import get_db
from app.models.audit import AuditEventType
from app.models.clinical import (
    Conflict,
    CorrectionRequest,
    Document,
    DocumentKind,
    FhirResource,
    Patient,
    Provenance,
    ReviewTask,
    ReviewTaskState,
    VerificationState,
)
from app.models.device import Band, BandBlocklist, DeviceEventState, KeyEpoch, PayloadIssue, SosEvent
from app.models.identity import (
    DependentLink,
    EmergencyContact,
    IdCheck,
    PhysicianProfile,
    User,
    UserRole,
)
from app.models.scheduling import (
    Appointment,
    AppointmentStatus,
    Hospital,
    Rating,
    Room,
    Schedule,
    Slot,
    SlotStatus,
)
from app.models.social import Report
from app.services.ai_adapters import (
    AssistantService,
    DocumentVlmResult,
    GeminiDocumentVlmAdapter,
    GeminiIdOcrAdapter,
)
from app.services.audit_ledger import append_audit_entry

logger = logging.getLogger(__name__)
router = APIRouter(tags=["administration", "documents", "dependents", "devices"])
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
_OTP_TTL_SECONDS = 300
_CONFIRMED_TTL_SECONDS = 10 * 365 * 24 * 60 * 60
_ID_DIGEST_PREFIX = b"meditrust:national-id:"


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]


class ReviewTaskDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject", "edit"]
    corrected_value: str | None = Field(default=None, min_length=1, max_length=5000)


class ConflictResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: Literal["KEEP_VERIFIED", "REPLACE_WITH_NEW", "MANUAL_OVERRIDE"]
    corrected_value: str | None = Field(default=None, min_length=1, max_length=5000)


class DependentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dependent_user_id: uuid.UUID
    relationship_label: str = Field(min_length=1, max_length=80)

    @field_validator("relationship_label")
    @classmethod
    def trim_relationship(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("relationship_label must not be blank")
        return normalized


class OtpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(pattern=r"^[0-9]{6}$")


class IdCheckDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]


class CorrectionRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def trim_reason(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("reason must not be blank")
        return normalized


class HospitalCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    timezone_name: str = Field(default="UTC", min_length=1, max_length=64)

    @field_validator("name", "timezone_name")
    @classmethod
    def trim_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized


class RoomCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    room_code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)

    @field_validator("room_code", "name")
    @classmethod
    def trim_room_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized


class ScheduleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hospital_id: uuid.UUID
    room_id: uuid.UUID | None = None
    starts_at: datetime
    ends_at: datetime
    slot_minutes: int = Field(default=30, ge=10, le=240)

    @model_validator(mode="after")
    def validate_range(self) -> "ScheduleCreateRequest":
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("schedule times must include a timezone")
        duration = self.ends_at - self.starts_at
        if duration <= timedelta(0) or duration.total_seconds() % (
            self.slot_minutes * 60
        ):
            raise ValueError("schedule range must contain whole slots")
        return self


class PhysicianSearchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    specialty: str | None = Field(default=None, max_length=120)
    query: str | None = Field(default=None, max_length=120)


class AppointmentDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["accept", "reject"]


class AppointmentRescheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot_id: uuid.UUID


class RatingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)

    @field_validator("comment")
    @classmethod
    def trim_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class ReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_user_id: uuid.UUID | None = None
    reason: str = Field(min_length=1, max_length=120)
    details: str | None = Field(default=None, max_length=2000)

    @field_validator("reason", "details")
    @classmethod
    def trim_report_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized


class AssistantMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=2000)

    @field_validator("message")
    @classmethod
    def trim_message(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("message must not be blank")
        return normalized


class EmergencyContactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_name: str = Field(min_length=1, max_length=200)
    phone_number: str = Field(min_length=7, max_length=32, pattern=r"^\+?[0-9 ()-]+$")
    relationship_label: str = Field(min_length=1, max_length=80)
    is_primary: bool = False

    @field_validator("contact_name", "relationship_label")
    @classmethod
    def trim_contact_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized


class BandPairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag_uid: str = Field(pattern=r"^(?:[0-9a-fA-F]{2}){7}$")


class BandSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    band_id: uuid.UUID
    payload: str = Field(min_length=1, max_length=2048)


class BandSosRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    band_id: uuid.UUID
    event_id: uuid.UUID
    occurred_at: datetime

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("occurred_at must include a timezone")
        return value


class FhirBundleEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource: dict[str, object]


class FhirBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resourceType: Literal["Bundle"] = "Bundle"
    type: Literal["collection"] = "collection"
    entry: list[FhirBundleEntry] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_resources(self) -> "FhirBundle":
        for entry in self.entry:
            if not isinstance(entry.resource.get("resourceType"), str):
                raise ValueError("FHIR bundle entries require resourceType")
            if not isinstance(entry.resource.get("id"), str):
                raise ValueError("FHIR bundle resources require id")
        return self


def _redis_key(kind: str, link_id: uuid.UUID) -> str:
    return f"dependent:{kind}:{link_id}"


def _id_digest(value: str) -> str:
    secret = settings.jwt_secret_key.get_secret_value().encode("utf-8")
    return hmac.new(secret, _ID_DIGEST_PREFIX + value.encode("ascii"), hashlib.sha256).hexdigest()


def _patient_for_actor(db: Session, actor: User) -> Patient:
    patient = db.scalar(select(Patient).where(Patient.user_id == actor.id))
    if patient is None:
        raise HTTPException(status_code=409, detail="patient_profile_missing")
    return patient


def _can_access_patient(db: Session, actor: User, patient: Patient) -> bool:
    if actor.role is UserRole.PATIENT:
        return patient.user_id == actor.id
    if actor.role is UserRole.PHYSICIAN:
        physician = db.scalar(
            select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
        )
        if physician is None or not physician.approved:
            return False
        from app.auth_and_audit import physician_has_patient_access

        return physician_has_patient_access(db, physician.id, patient.id)
    return False


def _id_check_response(check: IdCheck) -> dict[str, object]:
    return {
        "id": str(check.id),
        "user_id": str(check.user_id),
        "confidence": check.confidence_score,
        "verification_state": check.verification_state.value,
        "created_at": check.created_at.isoformat(),
    }


def _document_response(document: Document) -> dict[str, object]:
    return {
        "id": str(document.id),
        "patient_id": str(document.patient_id),
        "kind": document.kind.value,
        "media_type": document.media_type,
        "content_sha256": document.content_sha256,
        "vlm_confidence": document.vlm_confidence,
        "verification_state": document.verification_state.value,
        "extracted_data": document.extracted_data,
        "created_at": document.created_at.isoformat(),
    }


async def _read_document(file: UploadFile) -> tuple[bytes, str]:
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=422, detail="empty_document")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="document_too_large")
    declared = (file.content_type or "").lower()
    signatures = (
        (b"%PDF-", "application/pdf"),
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"),
    )
    media_type: str | None = None
    for signature, candidate in signatures:
        if content.startswith(signature):
            media_type = candidate
            break
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        media_type = "image/webp"
    if media_type is None or declared not in {
        media_type,
        "application/octet-stream",
    }:
        raise HTTPException(status_code=415, detail="unsupported_document_type")
    return content, media_type


def _set_resource_from_vlm(
    db: Session,
    *,
    patient: Patient,
    actor: User,
    item: object,
    document_ref: str,
) -> tuple[VerificationState, FhirResource]:
    from app.services.ai_adapters import ExtractedDocumentField

    if not isinstance(item, ExtractedDocumentField):
        raise ValueError("VLM adapter returned an unsupported field value")
    identity_key = item.identity_key.strip().casefold()
    existing = db.scalars(
        select(FhirResource).where(
            FhirResource.patient_id == patient.id,
            FhirResource.resource_type == item.resource_type,
            FhirResource.verification_state == VerificationState.S_VER,
            FhirResource.is_current.is_(True),
        )
    ).all()
    matching = [
        resource
        for resource in existing
        if resource.resource.get("identity_key") == identity_key
    ]
    conflict_source = next(
        (
            resource
            for resource in matching
            if resource.resource.get("value") != item.value
        ),
        None,
    )
    critical = item.attribute_key in {"blood_group", "allergy", "medication_dose"}
    state = classify_extraction_state(
        item.confidence,
        critical_attribute=critical,
        has_conflict=conflict_source is not None,
    )
    resource = FhirResource(
        patient_id=patient.id,
        resource_type=item.resource_type,
        resource={
            "identity_key": identity_key,
            "attribute_key": item.attribute_key,
            "value": item.value,
        },
        verification_state=state,
        critical_attribute=critical,
        is_current=state is VerificationState.S_VER,
        verified_by_user_id=actor.id if state is VerificationState.S_VER else None,
        verified_at=datetime.now(timezone.utc)
        if state is VerificationState.S_VER
        else None,
    )
    db.add(resource)
    db.flush()
    db.add(
        Provenance(
            resource_id=resource.id,
            actor_id=actor.id,
            source_type="medical_document_vlm",
            document_ref=document_ref,
            confidence_score=item.confidence,
        )
    )
    if state is VerificationState.S_PEND:
        db.add(
            ReviewTask(
                resource_id=resource.id,
                patient_id=patient.id,
                reason=(
                    "critical_attribute_requires_specialist_review"
                    if critical
                    else "confidence_below_0.99"
                ),
            )
        )
    elif state is VerificationState.S_CONF and conflict_source is not None:
        db.add(
            Conflict(
                patient_id=patient.id,
                incoming_resource_id=resource.id,
                verified_resource_id=conflict_source.id,
                conflict_type="verified_fact_contradiction",
                details={"attribute_key": item.attribute_key},
            )
        )
        db.add(
            ReviewTask(
                resource_id=resource.id,
                patient_id=patient.id,
                reason="verified_fact_conflict_requires_review",
            )
        )
    if state is VerificationState.S_VER:
        for previous in matching:
            previous.is_current = False
    return state, resource


@router.get("/admin/id-checks")
def list_pending_id_checks(
    db: Session = Depends(get_db),
    _actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[dict[str, object]]:
    checks = db.scalars(
        select(IdCheck)
        .where(IdCheck.verification_state == VerificationState.S_PEND)
        .order_by(IdCheck.created_at)
    ).all()
    return [_id_check_response(check) for check in checks]


@router.post("/admin/id-checks/{id_check_id}/decide")
def decide_id_check(
    id_check_id: uuid.UUID,
    payload: IdCheckDecisionRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[str, str]:
    check = db.scalar(
        select(IdCheck).where(IdCheck.id == id_check_id).with_for_update()
    )
    if check is None:
        raise HTTPException(status_code=404, detail="id_check_not_found")
    if check.verification_state is not VerificationState.S_PEND:
        raise HTTPException(status_code=409, detail="id_check_already_decided")
    check.verification_state = (
        VerificationState.S_VER
        if payload.decision == "approve"
        else VerificationState.S_CONF
    )
    check.reviewed_by_user_id = actor.id
    check.reviewed_at = datetime.now(timezone.utc)
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.ADMIN_DECISION_RECORDED,
        {
            "id_check_id": str(check.id),
            "decision": payload.decision,
        },
    )
    db.commit()
    return {
        "id_check_id": str(check.id),
        "verification_state": check.verification_state.value,
    }


@router.get("/admin/physician-verifications")
def list_physician_verifications(
    db: Session = Depends(get_db),
    _actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[dict[str, object]]:
    profiles = db.scalars(
        select(PhysicianProfile)
        .where(PhysicianProfile.approved.is_(False))
        .order_by(PhysicianProfile.created_at)
    ).all()
    return [
        {
            "id": str(profile.id),
            "user_id": str(profile.user_id),
            "license_number": profile.license_number,
            "specialty": profile.specialty,
            "hospital_id": str(profile.hospital_id) if profile.hospital_id else None,
        }
        for profile in profiles
    ]


@router.post("/admin/physician-verifications/{physician_id}/decide")
def decide_physician_verification(
    physician_id: uuid.UUID,
    payload: DecisionRequest,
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
    physician.approved = payload.decision == "approve"
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.ADMIN_DECISION_RECORDED,
        {"physician_id": str(physician.id), "decision": payload.decision},
    )
    db.commit()
    return {"physician_id": str(physician.id), "approved": physician.approved}


@router.post("/dependents", status_code=status.HTTP_201_CREATED)
def create_dependent_link(
    payload: DependentCreateRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
    redis_client: Redis = Depends(get_redis_client),
) -> dict[str, object]:
    if payload.dependent_user_id == actor.id:
        raise HTTPException(status_code=422, detail="dependent_cannot_be_guardian")
    dependent = db.get(User, payload.dependent_user_id)
    if dependent is None or dependent.role is not UserRole.PATIENT:
        raise HTTPException(status_code=404, detail="dependent_patient_not_found")
    link = DependentLink(
        guardian_user_id=actor.id,
        dependent_user_id=dependent.id,
        relationship_label=payload.relationship_label,
    )
    db.add(link)
    try:
        db.flush()
        issue_otp(
            link.id,
            "email",
            ttl_seconds=_OTP_TTL_SECONDS,
            redis_client=redis_client,
        )
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.DEPENDENT_LINK_CHANGED,
            {"dependent_link_id": str(link.id), "action": "created"},
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="dependent_link_exists") from error
    except (RedisError, SQLAlchemyError):
        db.rollback()
        raise
    logger.info("Dependent-link OTP issued (link_id=%s)", link.id)
    return {"id": str(link.id), "otp_issued": True, "expires_in": _OTP_TTL_SECONDS}


@router.post("/dependents/{dependent_id}/confirm")
def confirm_dependent_link(
    dependent_id: uuid.UUID,
    payload: OtpRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
    redis_client: Redis = Depends(get_redis_client),
) -> dict[str, str]:
    link = db.scalar(
        select(DependentLink).where(
            DependentLink.id == dependent_id,
            DependentLink.dependent_user_id == actor.id,
        )
    )
    if link is None:
        raise HTTPException(status_code=404, detail="dependent_link_not_found")
    if not verify_otp(link.id, "email", payload.code, redis_client=redis_client):
        raise HTTPException(status_code=400, detail="invalid_or_expired_otp")
    redis_client.setex(
        _redis_key("confirmed", link.id),
        _CONFIRMED_TTL_SECONDS,
        "1",
    )
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.DEPENDENT_LINK_CHANGED,
        {"dependent_link_id": str(link.id), "action": "confirmed"},
    )
    db.commit()
    return {"id": str(link.id), "confirmed": "true"}


@router.delete("/dependents/{dependent_id}", status_code=status.HTTP_202_ACCEPTED)
def request_dependent_removal(
    dependent_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
    redis_client: Redis = Depends(get_redis_client),
) -> dict[str, object]:
    link = db.scalar(
        select(DependentLink).where(
            DependentLink.id == dependent_id,
            DependentLink.guardian_user_id == actor.id,
        )
    )
    if link is None:
        raise HTTPException(status_code=404, detail="dependent_link_not_found")
    if not redis_client.exists(_redis_key("confirmed", link.id)):
        raise HTTPException(status_code=409, detail="dependent_link_not_confirmed")
    issue_otp(
        link.id,
        "email",
        ttl_seconds=_OTP_TTL_SECONDS,
        redis_client=redis_client,
    )
    redis_client.setex(
        _redis_key("removal_pending", link.id),
        _OTP_TTL_SECONDS,
        "1",
    )
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.DEPENDENT_LINK_CHANGED,
        {"dependent_link_id": str(link.id), "action": "removal_requested"},
    )
    db.commit()
    return {"id": str(link.id), "removal_otp_issued": True}


@router.post("/dependents/{dependent_id}/confirm-removal")
def confirm_dependent_removal(
    dependent_id: uuid.UUID,
    payload: OtpRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
    redis_client: Redis = Depends(get_redis_client),
) -> dict[str, str]:
    link = db.scalar(
        select(DependentLink)
        .where(
            DependentLink.id == dependent_id,
            DependentLink.dependent_user_id == actor.id,
        )
        .with_for_update()
    )
    if link is None:
        raise HTTPException(status_code=404, detail="dependent_link_not_found")
    if not redis_client.exists(_redis_key("removal_pending", link.id)):
        raise HTTPException(status_code=409, detail="dependent_removal_not_requested")
    if not verify_otp(link.id, "email", payload.code, redis_client=redis_client):
        raise HTTPException(status_code=400, detail="invalid_or_expired_otp")
    db.delete(link)
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.DEPENDENT_LINK_CHANGED,
        {"dependent_link_id": str(link.id), "action": "removed"},
    )
    db.commit()
    redis_client.delete(
        _redis_key("confirmed", link.id),
        _redis_key("removal_pending", link.id),
    )
    return {"id": str(dependent_id), "removed": "true"}


@router.get("/dependents")
def list_dependents(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
    redis_client: Redis = Depends(get_redis_client),
) -> list[dict[str, str]]:
    links = db.scalars(
        select(DependentLink)
        .where(DependentLink.guardian_user_id == actor.id)
        .order_by(DependentLink.created_at)
    ).all()
    output: list[dict[str, str]] = []
    for link in links:
        if not redis_client.exists(_redis_key("confirmed", link.id)):
            continue
        dependent = db.get(User, link.dependent_user_id)
        if dependent is not None:
            output.append(
                {
                    "id": str(link.id),
                    "dependent_user_id": str(dependent.id),
                    "full_name": dependent.full_name,
                    "relationship_label": link.relationship_label,
                }
            )
    return output


@router.post("/clinical/id-checks", status_code=status.HTTP_201_CREATED)
async def submit_id_document(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, object]:
    image, media_type = await _read_document(file)
    if media_type == "application/pdf":
        raise HTTPException(status_code=415, detail="id_document_must_be_an_image")
    try:
        result = await asyncio.to_thread(
            GeminiIdOcrAdapter().extract,
            image,
            media_type,
        )
    except (APIError, OSError, TimeoutError, ValueError) as error:
        logger.error("Gemini ID OCR failed (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="ai_service_unavailable") from error
    patient = _patient_for_actor(db, actor)
    state = classify_extraction_state(result.confidence, critical_attribute=False)
    if result.national_id is None:
        state = VerificationState.S_PEND
    check = IdCheck(
        user_id=actor.id,
        submitted_by_user_id=actor.id,
        national_id_hash=_id_digest(
            result.national_id or hashlib.sha256(image).hexdigest()
        ),
        document_ref=f"sha256:{hashlib.sha256(image).hexdigest()}",
        confidence_score=result.confidence,
        verification_state=state,
    )
    db.add(check)
    try:
        db.flush()
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.ID_CHECK_SUBMITTED,
            {
                "id_check_id": str(check.id),
                "patient_id": str(patient.id),
                "verification_state": state.value,
            },
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="id_check_submission_conflict") from error
    return _id_check_response(check)


@router.post("/documents", status_code=status.HTTP_201_CREATED)
async def upload_medical_document(
    patient_id: uuid.UUID = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, object]:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    if patient.user_id != actor.id:
        raise HTTPException(status_code=403, detail="patient_access_denied")
    content, media_type = await _read_document(file)
    try:
        extraction: DocumentVlmResult = await asyncio.to_thread(
            GeminiDocumentVlmAdapter().extract,
            content,
            media_type,
        )
    except (APIError, OSError, TimeoutError, ValueError) as error:
        logger.error("Gemini document extraction failed (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="ai_service_unavailable") from error
    digest = hashlib.sha256(content).hexdigest()
    storage_dir = Path(__file__).resolve().parents[1] / "storage" / "documents"
    storage_dir.mkdir(parents=True, exist_ok=True)
    extension = ".pdf" if media_type == "application/pdf" else ".bin"
    if media_type.startswith("image/"):
        extension = "." + media_type.split("/", 1)[1].replace("jpeg", "jpg")
    (storage_dir / f"{digest}{extension}").write_bytes(content)
    confidence = (
        min(field.confidence for field in extraction.fields)
        if extraction.fields
        else 0.0
    )
    document = Document(
        patient_id=patient.id,
        uploaded_by_user_id=actor.id,
        kind=DocumentKind.MEDICAL,
        storage_ref=f"sha256:{digest}",
        media_type=media_type,
        content_sha256=digest,
        vlm_confidence=confidence,
        verification_state=VerificationState.S_PEND,
        extracted_data={"fields": [field.model_dump() for field in extraction.fields]},
    )
    db.add(document)
    try:
        db.flush()
        states: list[VerificationState] = []
        if extraction.fields:
            for field in extraction.fields:
                state, _resource = _set_resource_from_vlm(
                    db,
                    patient=patient,
                    actor=actor,
                    item=field,
                    document_ref=document.storage_ref,
                )
                states.append(state)
            document.verification_state = (
                VerificationState.S_CONF
                if VerificationState.S_CONF in states
                else VerificationState.S_PEND
                if VerificationState.S_PEND in states
                else VerificationState.S_VER
            )
        else:
            db.add(
                ReviewTask(
                    document_id=document.id,
                    patient_id=patient.id,
                    reason="document_requires_manual_review",
                )
            )
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.DOCUMENT_UPLOADED,
            {
                "document_id": str(document.id),
                "patient_id": str(patient.id),
                "verification_state": document.verification_state.value,
                "field_count": len(extraction.fields),
            },
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="document_submission_conflict") from error
    db.refresh(document)
    return _document_response(document)


@router.get("/documents/{document_id}")
def get_document(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, object]:
    document = db.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document_not_found")
    patient = db.get(Patient, document.patient_id)
    if patient is None or not _can_access_patient(db, actor, patient):
        raise HTTPException(status_code=403, detail="document_access_denied")
    return _document_response(document)


@router.get("/documents/{document_id}/file")
def get_document_file(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> Response:
    document = db.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document_not_found")
    patient = db.get(Patient, document.patient_id)
    if patient is None or not _can_access_patient(db, actor, patient):
        raise HTTPException(status_code=403, detail="document_access_denied")
    storage_dir = Path(__file__).resolve().parents[1] / "storage" / "documents"
    suffixes = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bin")
    stored_file = next(
        (storage_dir / f"{document.content_sha256}{suffix}" for suffix in suffixes
         if (storage_dir / f"{document.content_sha256}{suffix}").is_file()),
        None,
    )
    if stored_file is not None:
        return Response(
            content=stored_file.read_bytes(),
            media_type=document.media_type,
            headers={"Content-Disposition": f'inline; filename="{document.id}{stored_file.suffix}"'},
        )
    return JSONResponse(
        content={
            "preview_available": False,
            "media_type": document.media_type,
            "content_sha256": document.content_sha256,
            "extracted_data": document.extracted_data,
            "message": "Generated preview metadata",
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/review-tasks/{task_id}/decide")
def decide_review_task(
    task_id: uuid.UUID,
    payload: ReviewTaskDecisionRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PHYSICIAN)),
) -> dict[str, object]:
    physician = db.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
    )
    task = db.scalar(select(ReviewTask).where(ReviewTask.id == task_id).with_for_update())
    if physician is None or not physician.approved:
        raise HTTPException(status_code=403, detail="approved_physician_required")
    if task is None:
        raise HTTPException(status_code=404, detail="review_task_not_found")
    if task.state is not ReviewTaskState.OPEN:
        raise HTTPException(status_code=409, detail="review_task_already_decided")
    if not physician_has_patient_access(db, physician.id, task.patient_id):
        raise HTTPException(status_code=403, detail="patient_consent_required")
    now = datetime.now(timezone.utc)
    if payload.decision == "edit":
        if payload.corrected_value is None:
            raise HTTPException(status_code=422, detail="corrected_value_required")
        source = db.get(FhirResource, task.resource_id) if task.resource_id else None
        if source is None:
            raise HTTPException(status_code=404, detail="resource_not_found")
        corrected = dict(source.resource)
        corrected["value"] = payload.corrected_value
        resource = FhirResource(
            patient_id=source.patient_id,
            resource_type=source.resource_type,
            resource=corrected,
            verification_state=VerificationState.S_VER,
            critical_attribute=source.critical_attribute,
            is_current=True,
            verified_by_user_id=actor.id,
            verified_at=now,
        )
        db.add(resource)
        db.flush()
        db.add(
            Provenance(
                resource_id=resource.id,
                actor_id=actor.id,
                source_type="Physician_Corrected_Value",
                document_ref=None,
                confidence_score=1.0,
            )
        )
        source.is_current = False
        for conflict in db.scalars(
            select(Conflict).where(
                Conflict.incoming_resource_id == source.id,
                Conflict.resolved_at.is_(None),
            )
        ).all():
            conflict.resolved_by_user_id = actor.id
            conflict.resolved_at = now
        result: dict[str, object] = {"resource": _resource_payload(resource), "decision": "edit"}
    elif payload.decision == "approve":
        if task.resource_id:
            resource = db.get(FhirResource, task.resource_id)
            if resource is not None:
                resource.verification_state = VerificationState.S_VER
                resource.is_current = True
                resource.verified_by_user_id = actor.id
                resource.verified_at = now
                result = {"resource": _resource_payload(resource), "decision": "approve"}
            else:
                result = {"decision": "approve"}
        else:
            result = {"decision": "approve"}
    else:
        result = {"decision": "reject"}
    task.state = ReviewTaskState.COMPLETED
    task.completed_at = now
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.DOCUMENT_REVIEWED,
        {"review_task_id": str(task.id), "decision": payload.decision},
    )
    db.commit()
    return result


@router.get("/conflicts")
def list_conflicts(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PHYSICIAN)),
) -> list[dict[str, object]]:
    physician = db.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
    )
    if physician is None or not physician.approved:
        raise HTTPException(status_code=403, detail="approved_physician_required")
    conflicts = db.scalars(
        select(Conflict)
        .where(Conflict.resolved_at.is_(None))
        .order_by(Conflict.created_at)
    ).all()
    visible: list[dict[str, object]] = []
    for conflict in conflicts:
        if not physician_has_patient_access(db, physician.id, conflict.patient_id):
            continue
        incoming = db.get(FhirResource, conflict.incoming_resource_id)
        verified = db.get(FhirResource, conflict.verified_resource_id)
        visible.append({
            "id": str(conflict.id),
            "patient_id": str(conflict.patient_id),
            "conflict_type": conflict.conflict_type,
            "incoming_resource": _resource_payload(incoming) if incoming else None,
            "verified_resource": _resource_payload(verified) if verified else None,
            "details": conflict.details,
            "created_at": conflict.created_at.isoformat(),
        })
    return visible


@router.post("/conflicts/{conflict_id}/resolve")
def resolve_conflict(
    conflict_id: uuid.UUID,
    payload: ConflictResolutionRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PHYSICIAN)),
) -> dict[str, object]:
    physician = db.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
    )
    if physician is None or not physician.approved:
        raise HTTPException(status_code=403, detail="approved_physician_required")
    conflict = db.scalar(
        select(Conflict).where(Conflict.id == conflict_id).with_for_update()
    )
    if conflict is None:
        raise HTTPException(status_code=404, detail="conflict_not_found")
    if conflict.resolved_at is not None:
        raise HTTPException(status_code=409, detail="conflict_already_resolved")
    if not physician_has_patient_access(db, physician.id, conflict.patient_id):
        raise HTTPException(status_code=403, detail="patient_consent_required")
    incoming = db.get(FhirResource, conflict.incoming_resource_id)
    verified = db.get(FhirResource, conflict.verified_resource_id)
    if incoming is None or verified is None:
        raise HTTPException(status_code=404, detail="conflict_resource_not_found")
    now = datetime.now(timezone.utc)
    if payload.resolution == "KEEP_VERIFIED":
        incoming.is_current = False
        incoming.verification_state = VerificationState.S_PEND
        verified.is_current = True
        verified.verification_state = VerificationState.S_VER
        selected = verified
    elif payload.resolution == "REPLACE_WITH_NEW":
        verified.is_current = False
        incoming.is_current = True
        incoming.verification_state = VerificationState.S_VER
        incoming.verified_by_user_id = actor.id
        incoming.verified_at = now
        selected = incoming
    else:
        if payload.corrected_value is None:
            raise HTTPException(status_code=422, detail="corrected_value_required")
        corrected = dict(incoming.resource)
        corrected["value"] = payload.corrected_value
        selected = FhirResource(
            patient_id=conflict.patient_id,
            resource_type=incoming.resource_type,
            resource=corrected,
            verification_state=VerificationState.S_VER,
            critical_attribute=incoming.critical_attribute,
            is_current=True,
            verified_by_user_id=actor.id,
            verified_at=now,
        )
        db.add(selected)
        db.flush()
        db.add(
            Provenance(
                resource_id=selected.id,
                actor_id=actor.id,
                source_type="Physician_Corrected_Value",
                document_ref=None,
                confidence_score=1.0,
            )
        )
        incoming.is_current = False
        verified.is_current = False
    conflict.resolved_by_user_id = actor.id
    conflict.resolved_at = now
    conflict.verification_state = VerificationState.S_VER
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.CONFLICT_RESOLVED,
        {"conflict_id": str(conflict.id), "resolution": payload.resolution},
    )
    db.commit()
    db.refresh(selected)
    return {"conflict_id": str(conflict.id), "resolution": payload.resolution, "selected_resource": _resource_payload(selected)}


@router.post("/correction-requests", status_code=status.HTTP_201_CREATED)
def create_correction_request(
    payload: CorrectionRequestBody,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    patient = _patient_for_actor(db, actor)
    resource = db.get(FhirResource, payload.resource_id)
    if resource is None or resource.patient_id != patient.id:
        raise HTTPException(status_code=404, detail="resource_not_found")
    request = CorrectionRequest(
        patient_id=patient.id,
        resource_id=resource.id,
        submitted_by_user_id=actor.id,
        reason=payload.reason,
    )
    db.add(request)
    db.flush()
    db.add(
        ReviewTask(
            resource_id=resource.id,
            patient_id=patient.id,
            reason="patient_correction_requested",
        )
    )
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.CORRECTION_REQUESTED,
        {
            "correction_request_id": str(request.id),
            "resource_id": str(resource.id),
            "patient_id": str(patient.id),
        },
    )
    db.commit()
    return {"id": str(request.id), "state": request.state}


def _fhir_bundle(db: Session, patient: Patient) -> dict[str, object]:
    entries: list[dict[str, object]] = [
        {
            "resource": {
                "resourceType": "Patient",
                "id": str(patient.id),
                "active": True,
                "identifier": [
                    {
                        "system": "https://meditrust.example/patient-id",
                        "value": str(patient.id),
                    }
                ],
            }
        }
    ]
    for resource in db.scalars(
        select(FhirResource)
        .where(FhirResource.patient_id == patient.id)
        .order_by(FhirResource.created_at)
    ).all():
        attribute = str(resource.resource.get("attribute_key", "clinical-fact"))
        value = str(resource.resource.get("value", ""))
        entries.append(
            {
                "resource": {
                    "resourceType": "Basic",
                    "id": str(resource.id),
                    "code": {"text": attribute},
                    "subject": {"reference": f"Patient/{patient.id}"},
                    "extension": [
                        {
                            "url": "https://meditrust.example/fhir/StructureDefinition/clinical-value",
                            "valueString": value,
                        },
                        {
                            "url": "https://meditrust.example/fhir/StructureDefinition/verification-state",
                            "valueCode": resource.verification_state.value,
                        },
                    ],
                }
            }
        )
    return FhirBundle.model_validate(
        {"resourceType": "Bundle", "type": "collection", "entry": entries}
    ).model_dump(mode="json", exclude_none=True)


@router.get("/fhir/Patient/{patient_id}/$export")
def export_patient_fhir(
    patient_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, object]:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    if not _can_access_patient(db, actor, patient):
        raise HTTPException(status_code=403, detail="patient_access_denied")
    return _fhir_bundle(db, patient)


@router.post("/admin/hospitals", status_code=status.HTTP_201_CREATED)
def create_hospital(
    payload: HospitalCreateRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[str, str]:
    hospital = Hospital(name=payload.name, timezone_name=payload.timezone_name)
    db.add(hospital)
    try:
        db.flush()
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.HOSPITAL_CREATED,
            {"hospital_id": str(hospital.id), "action": "created"},
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="hospital_already_exists") from error
    return {"id": str(hospital.id), "name": hospital.name}


@router.post("/admin/hospitals/{hospital_id}/rooms", status_code=status.HTTP_201_CREATED)
def create_hospital_room(
    hospital_id: uuid.UUID,
    payload: RoomCreateRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[str, str]:
    if db.get(Hospital, hospital_id) is None:
        raise HTTPException(status_code=404, detail="hospital_not_found")
    room = Room(
        hospital_id=hospital_id,
        room_code=payload.room_code,
        name=payload.name,
    )
    db.add(room)
    try:
        db.flush()
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.ROOM_CREATED,
            {"room_id": str(room.id), "hospital_id": str(hospital_id), "action": "created"},
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="hospital_room_already_exists") from error
    return {"id": str(room.id), "room_code": room.room_code}


@router.post("/physician/schedules", status_code=status.HTTP_201_CREATED)
def create_physician_schedule(
    payload: ScheduleCreateRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PHYSICIAN)),
) -> dict[str, object]:
    physician = db.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
    )
    if physician is None or not physician.approved:
        raise HTTPException(status_code=403, detail="approved_physician_required")
    hospital = db.get(Hospital, payload.hospital_id)
    if hospital is None:
        raise HTTPException(status_code=404, detail="hospital_not_found")
    if payload.room_id is not None:
        room = db.get(Room, payload.room_id)
        if room is None or room.hospital_id != hospital.id or not room.is_active:
            raise HTTPException(status_code=422, detail="room_not_available_at_hospital")
    starts = payload.starts_at.astimezone(timezone.utc)
    ends = payload.ends_at.astimezone(timezone.utc)
    if starts <= datetime.now(timezone.utc):
        raise HTTPException(status_code=422, detail="schedule_must_be_in_future")
    schedule = Schedule(
        physician_id=physician.id,
        hospital_id=hospital.id,
        room_id=payload.room_id,
        starts_at=starts,
        ends_at=ends,
    )
    db.add(schedule)
    db.flush()
    slot_length = timedelta(minutes=payload.slot_minutes)
    cursor = starts
    slots: list[Slot] = []
    while cursor < ends:
        slot = Slot(
            schedule_id=schedule.id,
            physician_id=physician.id,
            start_time=cursor,
            end_time=cursor + slot_length,
            status=SlotStatus.AVAILABLE,
        )
        db.add(slot)
        slots.append(slot)
        cursor += slot_length
    try:
        db.flush()
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.SCHEDULE_CREATED,
            {"schedule_id": str(schedule.id), "slot_count": len(slots)},
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="schedule_slot_conflict") from error
    return {
        "schedule_id": str(schedule.id),
        "slot_ids": [str(slot.id) for slot in slots],
    }


@router.get("/physicians/search")
def search_physicians(
    specialty: str | None = None,
    query: str | None = None,
    db: Session = Depends(get_db),
    redis_client: Redis = Depends(get_redis_client),
    _actor: User = Depends(current_user),
) -> list[dict[str, str | None]]:
    if specialty is not None and len(specialty) > 120:
        raise HTTPException(status_code=422, detail="specialty_query_too_long")
    if query is not None and len(query) > 120:
        raise HTTPException(status_code=422, detail="physician_query_too_long")
    normalized_specialty = specialty.strip().casefold() if specialty else ""
    normalized_query = query.strip().casefold() if query else ""
    cache_key = "physicians:search:" + hashlib.sha256(
        f"{normalized_specialty}\0{normalized_query}".encode("utf-8")
    ).hexdigest()
    cached = redis_client.get(cache_key)
    if cached:
        try:
            value = json.loads(cached)
            if isinstance(value, list) and all(isinstance(item, dict) for item in value):
                return value
        except json.JSONDecodeError:
            logger.warning("Discarding malformed physician-search cache value")
            redis_client.delete(cache_key)
    statement = (
        select(PhysicianProfile, User)
        .join(User, User.id == PhysicianProfile.user_id)
        .where(PhysicianProfile.approved.is_(True), User.is_active.is_(True))
        .order_by(User.full_name)
    )
    if normalized_specialty:
        statement = statement.where(PhysicianProfile.specialty.ilike(f"%{normalized_specialty}%"))
    if normalized_query:
        statement = statement.where(User.full_name.ilike(f"%{normalized_query}%"))
    profiles = db.execute(statement).all()
    results: list[dict[str, str | None]] = [
        {
            "id": str(profile.id),
            "full_name": user.full_name,
            "specialty": profile.specialty,
            "hospital_id": str(profile.hospital_id) if profile.hospital_id else None,
        }
        for profile, user in profiles
    ]
    redis_client.setex(cache_key, 60, json.dumps(results, separators=(",", ":")))
    return results


@router.post("/appointments/{appointment_id}/decide")
def decide_appointment(
    appointment_id: uuid.UUID,
    payload: AppointmentDecisionRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, str]:
    return scheduling_api.update_appointment_status(
        appointment_id,
        scheduling_api.AppointmentStatusRequest(
            status="Accepted" if payload.decision == "accept" else "Rejected"
        ),
        db,
        actor,
    )


@router.post("/appointments/{appointment_id}/cancel")
def cancel_appointment(
    appointment_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, str]:
    return scheduling_api.update_appointment_status(
        appointment_id,
        scheduling_api.AppointmentStatusRequest(status="Cancelled"),
        db,
        actor,
    )


@router.post("/appointments/{appointment_id}/reschedule")
def reschedule_appointment(
    appointment_id: uuid.UUID,
    payload: AppointmentRescheduleRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    patient = _patient_for_actor(db, actor)
    appointment = db.scalar(
        select(Appointment)
        .where(Appointment.id == appointment_id)
        .with_for_update()
    )
    if appointment is None:
        raise HTTPException(status_code=404, detail="appointment_not_found")
    if (
        appointment.patient_id != patient.id
        or appointment.status
        not in {AppointmentStatus.REQUESTED, AppointmentStatus.ACCEPTED}
    ):
        raise HTTPException(status_code=403, detail="appointment_access_denied")
    old_slot = db.scalar(
        select(Slot).where(Slot.id == appointment.slot_id).with_for_update()
    )
    new_slot = db.scalar(
        select(Slot).where(Slot.id == payload.slot_id).with_for_update()
    )
    if (
        old_slot is None
        or new_slot is None
        or new_slot.status is not SlotStatus.AVAILABLE
        or new_slot.physician_id != appointment.physician_id
        or new_slot.start_time <= datetime.now(timezone.utc)
    ):
        raise HTTPException(status_code=409, detail="reschedule_slot_unavailable")
    old_slot.status = SlotStatus.AVAILABLE
    new_slot.status = SlotStatus.BOOKED
    appointment.slot_id = new_slot.id
    appointment.status = AppointmentStatus.REQUESTED
    appointment.decided_at = None
    try:
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.APPOINTMENT_RESCHEDULED,
            {
                "appointment_id": str(appointment.id),
                "previous_slot_id": str(old_slot.id),
                "slot_id": str(new_slot.id),
            },
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="appointment_reschedule_conflict") from error
    db.refresh(appointment)
    return scheduling_api._appointment_response(appointment)


@router.post("/appointments/{appointment_id}/complete")
def complete_appointment(
    appointment_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, str]:
    return scheduling_api.update_appointment_status(
        appointment_id,
        scheduling_api.AppointmentStatusRequest(status="Completed"),
        db,
        actor,
    )


@router.post("/appointments/{appointment_id}/rating", status_code=status.HTTP_201_CREATED)
def rate_appointment(
    appointment_id: uuid.UUID,
    payload: RatingRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    patient = _patient_for_actor(db, actor)
    appointment = db.get(Appointment, appointment_id)
    if appointment is None or appointment.patient_id != patient.id:
        raise HTTPException(status_code=404, detail="appointment_not_found")
    if appointment.status is not AppointmentStatus.COMPLETED:
        raise HTTPException(status_code=409, detail="appointment_not_completed")
    rating = Rating(
        appointment_id=appointment.id,
        patient_id=patient.id,
        score=payload.score,
        comment=payload.comment,
    )
    db.add(rating)
    try:
        db.flush()
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.RATING_SUBMITTED,
            {"rating_id": str(rating.id), "appointment_id": str(appointment.id)},
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="appointment_already_rated") from error
    return {"id": str(rating.id), "appointment_id": str(appointment.id)}


@router.post("/reports", status_code=status.HTTP_201_CREATED)
def create_report(
    payload: ReportRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, str]:
    if payload.target_user_id == actor.id:
        raise HTTPException(status_code=422, detail="cannot_report_self")
    if payload.target_user_id is not None and db.get(User, payload.target_user_id) is None:
        raise HTTPException(status_code=404, detail="report_target_not_found")
    report = Report(
        reporter_user_id=actor.id,
        target_user_id=payload.target_user_id,
        reason=payload.reason,
        details=payload.details,
    )
    db.add(report)
    db.flush()
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.REPORT_SUBMITTED,
        {"report_id": str(report.id), "target_user_id": str(payload.target_user_id or "")},
    )
    db.commit()
    return {"id": str(report.id), "state": report.state.value}


@router.post("/assistant/message")
def assistant_message(
    payload: AssistantMessageRequest,
    _actor: User = Depends(current_user),
) -> dict[str, str]:
    try:
        response = AssistantService().respond(payload.message)
    except (APIError, OSError, TimeoutError, ValueError) as error:
        logger.error("Assistant generation failed (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="ai_service_unavailable") from error
    return {"message": response}


def _emergency_records(db: Session, patient: Patient) -> list[VerifiedEmergencyRecord]:
    records: list[VerifiedEmergencyRecord] = []
    resources = db.scalars(
        select(FhirResource).where(
            FhirResource.patient_id == patient.id,
            FhirResource.verification_state == VerificationState.S_VER,
            FhirResource.is_current.is_(True),
        )
    ).all()
    for resource in resources:
        value = resource.resource.get("value")
        if not isinstance(value, str) or not value.strip():
            continue
        attribute = resource.resource.get("attribute_key")
        if attribute == "blood_group":
            records.append(VerifiedEmergencyRecord("blood_group", value, VerificationState.S_VER))
        elif attribute == "allergy":
            records.append(
                VerifiedEmergencyRecord(
                    "allergy",
                    value,
                    VerificationState.S_VER,
                    severe=bool(resource.resource.get("severe", True)),
                )
            )
        elif attribute == "condition":
            records.append(
                VerifiedEmergencyRecord(
                    "condition",
                    value,
                    VerificationState.S_VER,
                    chronic=bool(resource.resource.get("chronic", False)),
                )
            )
    contacts = db.scalars(
        select(EmergencyContact).where(
            EmergencyContact.patient_user_id == patient.user_id,
            EmergencyContact.verification_state == VerificationState.S_VER,
        )
    ).all()
    for contact in contacts:
        records.append(
            VerifiedEmergencyRecord(
                "emergency_contact",
                {
                    "name": contact.contact_name,
                    "phone": contact.phone_number,
                    "relationship": contact.relationship_label,
                },
                VerificationState.S_VER,
            )
        )
    return records


@router.post("/emergency-contacts", status_code=status.HTTP_201_CREATED)
def add_emergency_contact(
    payload: EmergencyContactRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    patient = _patient_for_actor(db, actor)
    if payload.is_primary:
        current = db.scalars(
            select(EmergencyContact).where(
                EmergencyContact.patient_user_id == actor.id,
                EmergencyContact.is_primary.is_(True),
            )
        ).all()
        for contact in current:
            contact.is_primary = False
    contact = EmergencyContact(
        patient_user_id=actor.id,
        contact_name=payload.contact_name,
        phone_number=payload.phone_number,
        relationship_label=payload.relationship_label,
        is_primary=payload.is_primary,
        verification_state=VerificationState.S_PEND,
    )
    db.add(contact)
    db.flush()
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.EMERGENCY_CONTACT_CREATED,
        {"contact_id": str(contact.id), "patient_id": str(patient.id)},
    )
    db.commit()
    return {"id": str(contact.id), "verification_state": contact.verification_state.value}


@router.get("/emergency-contacts")
def list_emergency_contacts(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> list[dict[str, object]]:
    contacts = db.scalars(
        select(EmergencyContact)
        .where(EmergencyContact.patient_user_id == actor.id)
        .order_by(EmergencyContact.is_primary.desc(), EmergencyContact.created_at)
    ).all()
    return [
        {
            "id": str(contact.id),
            "contact_name": contact.contact_name,
            "phone_number": contact.phone_number,
            "relationship_label": contact.relationship_label,
            "is_primary": contact.is_primary,
            "verification_state": contact.verification_state.value,
        }
        for contact in contacts
    ]


@router.post("/band/pair", status_code=status.HTTP_201_CREATED)
def pair_band(
    payload: BandPairRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    patient = _patient_for_actor(db, actor)
    band = Band(
        patient_id=patient.id,
        tag_uid=bytes.fromhex(payload.tag_uid),
        key_id=uuid.uuid4(),
        is_active=True,
    )
    db.add(band)
    try:
        db.flush()
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.BAND_ENROLLED,
            {"band_id": str(band.id), "patient_id": str(patient.id)},
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="band_uid_already_paired") from error
    return {"id": str(band.id), "key_id": str(band.key_id), "is_active": "true"}


def _active_epoch(db: Session) -> KeyEpoch:
    now = datetime.now(timezone.utc)
    epoch = db.scalar(
        select(KeyEpoch)
        .where(
            KeyEpoch.is_active.is_(True),
            KeyEpoch.starts_at <= now,
            (KeyEpoch.ends_at.is_(None) | (KeyEpoch.ends_at > now)),
        )
        .order_by(KeyEpoch.epoch_number.desc())
        .limit(1)
    )
    if epoch is None:
        raise HTTPException(status_code=503, detail="active_key_epoch_unavailable")
    return epoch


def _unwrap_epoch_key(epoch: KeyEpoch) -> bytes:
    master_secret = settings.band_master_key_hex
    if master_secret is None or not master_secret.get_secret_value():
        raise HTTPException(status_code=503, detail="band_keys_not_configured")
    wrapped = epoch.wrapped_epoch_key
    if len(wrapped) < 12 + 16:
        raise HTTPException(status_code=503, detail="key_epoch_material_invalid")
    try:
        return unwrap_epoch_key(
            wrapped,
            bytes.fromhex(master_secret.get_secret_value()),
            epoch.epoch_number,
        )
    except ValueError as error:
        logger.error("Unable to unwrap active band epoch (epoch=%s)", epoch.epoch_number)
        raise HTTPException(status_code=503, detail="key_epoch_unavailable") from error


def _private_signing_key() -> bytes:
    pem_secret = settings.band_signing_private_key_pem
    if pem_secret is None or not pem_secret.get_secret_value():
        raise HTTPException(status_code=503, detail="band_signing_key_not_configured")
    return pem_secret.get_secret_value().encode("utf-8")


@router.get("/band/payload")
def get_band_payload(
    band_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> Response:
    band = db.get(Band, band_id)
    patient = _patient_for_actor(db, actor)
    if band is None or band.patient_id != patient.id:
        raise HTTPException(status_code=404, detail="band_not_found")
    blocked = db.scalar(
        select(BandBlocklist.id).where(
            BandBlocklist.band_id == band.id,
            BandBlocklist.revoked_at.is_(None),
        )
    )
    if not band.is_active or blocked is not None:
        raise HTTPException(status_code=409, detail="band_inactive_or_blocklisted")
    epoch = _active_epoch(db)
    payload = compile_and_sign_emergency_payload(
        _emergency_records(db, patient),
        _unwrap_epoch_key(epoch),
        band.key_id.bytes,
        band.tag_uid,
        _private_signing_key(),
        validity_hours=settings.payload_validity_hours,
    )
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.BAND_PAYLOAD_ISSUED,
        {"band_id": str(band.id), "epoch_number": epoch.epoch_number, "size": len(payload)},
    )
    db.commit()
    return Response(
        content=payload,
        media_type="application/cbor",
        headers={
            "X-Band-Id": str(band.id),
            "X-Payload-Size": str(len(payload)),
        },
    )


@router.delete("/band/{band_id}")
def unpair_band(
    band_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    patient = _patient_for_actor(db, actor)
    band = db.scalar(select(Band).where(Band.id == band_id).with_for_update())
    if band is None or band.patient_id != patient.id:
        raise HTTPException(status_code=404, detail="band_not_found")
    if not band.is_active:
        raise HTTPException(status_code=409, detail="band_already_inactive")
    band.is_active = False
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.BAND_BLOCKLISTED,
        {"band_id": str(band.id), "reason": "unpaired"},
    )
    db.commit()
    return {"band_id": str(band.id), "is_active": "false"}


@router.post("/band/{band_id}/lost")
def mark_band_lost(
    band_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT, UserRole.ADMIN)),
) -> dict[str, str]:
    if actor.role is UserRole.PATIENT:
        patient = _patient_for_actor(db, actor)
    band = db.scalar(select(Band).where(Band.id == band_id).with_for_update())
    if band is None:
        raise HTTPException(status_code=404, detail="band_not_found")
    if actor.role is UserRole.PATIENT:
        if band.patient_id != patient.id:
            raise HTTPException(status_code=404, detail="band_not_found")
    existing = db.scalar(
        select(BandBlocklist).where(
            BandBlocklist.band_id == band.id,
            BandBlocklist.revoked_at.is_(None),
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="band_already_blocklisted")
    band.is_active = False
    db.add(BandBlocklist(band_id=band.id, reason="reported_lost"))
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.BAND_BLOCKLISTED,
        {"band_id": str(band.id), "reason": "reported_lost"},
    )
    db.commit()
    return {"band_id": str(band.id), "is_active": "false", "blocklisted": "true"}


@router.get("/band/responder-keys")
def get_responder_keys(
    db: Session = Depends(get_db),
    _actor: User = Depends(current_user),
) -> dict[str, object]:
    public_key = settings.band_signing_public_key_pem
    if public_key is None or not public_key.get_secret_value():
        raise HTTPException(status_code=503, detail="responder_key_not_configured")
    epoch = _active_epoch(db)
    return {
        "epoch_number": epoch.epoch_number,
        "public_key_pem": public_key.get_secret_value(),
        "algorithm": "ECDSA-P256-SHA256",
        "encryption": "AES-256-GCM",
    }


@router.post("/band/sync")
def sync_band_payload(
    payload: BandSyncRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
    redis_client: Redis = Depends(get_redis_client),
) -> dict[str, object]:
    band = db.get(Band, payload.band_id)
    if band is None:
        raise HTTPException(status_code=404, detail="band_not_found")
    if actor.role is UserRole.PATIENT:
        patient = _patient_for_actor(db, actor)
        if band.patient_id != patient.id:
            raise HTTPException(status_code=403, detail="band_access_denied")
    elif actor.role is UserRole.PHYSICIAN:
        physician = db.scalar(
            select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
        )
        if physician is None or not physician.approved:
            raise HTTPException(status_code=403, detail="approved_physician_required")
        from app.auth_and_audit import physician_has_patient_access

        if not physician_has_patient_access(db, physician.id, band.patient_id):
            raise HTTPException(status_code=403, detail="patient_consent_required")
    else:
        raise HTTPException(status_code=403, detail="forbidden_role")
    blocked = db.scalar(
        select(BandBlocklist.id).where(
            BandBlocklist.band_id == band.id,
            BandBlocklist.revoked_at.is_(None),
        )
    )
    if blocked is not None or not band.is_active:
        raise HTTPException(status_code=409, detail="band_inactive_or_blocklisted")
    try:
        encoded = base64.b64decode(payload.payload, validate=True)
    except (ValueError, binascii.Error) as error:
        raise HTTPException(status_code=422, detail="invalid_band_payload_encoding") from error
    if len(encoded) > 504:
        raise HTTPException(status_code=413, detail="band_payload_too_large")
    epoch = _active_epoch(db)
    public_pem = settings.band_signing_public_key_pem
    if public_pem is None or not public_pem.get_secret_value():
        raise HTTPException(status_code=503, detail="responder_key_not_configured")
    try:
        decoded = verify_and_decrypt_emergency_payload(
            encoded,
            _unwrap_epoch_key(epoch),
            public_pem.get_secret_value().encode("utf-8"),
            expected_key_id=band.key_id.bytes,
            expected_tag_uid=band.tag_uid,
        )
    except ValueError:
        db.add(
            PayloadIssue(
                band_id=band.id,
                issue_code="invalid_payload",
                details={"size_bytes": len(encoded)},
                state=DeviceEventState.REJECTED,
            )
        )
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.BAND_PAYLOAD_REJECTED,
            {"band_id": str(band.id), "size_bytes": len(encoded)},
        )
        db.commit()
        raise HTTPException(status_code=400, detail="invalid_band_payload")
    replay_key = (
        f"band:sync:{band.id}:"
        f"{hashlib.sha256(encoded).hexdigest()}"
    )
    if not redis_client.set(
        replay_key,
        "1",
        ex=settings.payload_validity_hours * 60 * 60,
        nx=True,
    ):
        raise HTTPException(status_code=409, detail="band_payload_replayed")
    db.add(
        PayloadIssue(
            band_id=band.id,
            issue_code="payload_verified",
            details={"size_bytes": len(encoded)},
            state=DeviceEventState.VERIFIED,
        )
    )
    try:
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.BAND_PAYLOAD_VERIFIED,
            {"band_id": str(band.id), "size_bytes": len(encoded)},
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        redis_client.delete(replay_key)
        raise
    return {"band_id": str(band.id), "verified": True, "categories": sorted(decoded)}


@router.post("/band/sos", status_code=status.HTTP_202_ACCEPTED)
def receive_band_sos(
    payload: BandSosRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
    redis_client: Redis = Depends(get_redis_client),
) -> dict[str, str]:
    patient = _patient_for_actor(db, actor)
    band = db.get(Band, payload.band_id)
    if band is None or band.patient_id != patient.id:
        raise HTTPException(status_code=404, detail="band_not_found")
    replay_key = f"band:sos:{band.id}:{payload.event_id}"
    if not redis_client.set(replay_key, "1", ex=30 * 24 * 60 * 60, nx=True):
        raise HTTPException(status_code=409, detail="sos_event_replayed")
    event = SosEvent(
        band_id=band.id,
        patient_id=patient.id,
        payload={
            "event_id": str(payload.event_id),
            "occurred_at": payload.occurred_at.astimezone(timezone.utc).isoformat(),
        },
        state=DeviceEventState.RECEIVED,
    )
    db.add(event)
    try:
        db.flush()
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.BAND_SOS_RECEIVED,
            {"sos_event_id": str(event.id), "band_id": str(band.id)},
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        redis_client.delete(replay_key)
        raise
    return {"event_id": str(event.id), "state": event.state.value}
