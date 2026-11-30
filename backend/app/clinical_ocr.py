"""Clinical extraction intake and physician review endpoints."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth_and_audit import current_user, physician_has_patient_access, require_roles
from app.config import settings
from app.database import get_db
from app.models.audit import AuditEventType
from app.models.clinical import (
    Conflict,
    FhirResource,
    Patient,
    Provenance,
    ReviewTask,
    ReviewTaskState,
    VerificationState,
)
from app.models.identity import IdCheck, PhysicianProfile, User, UserRole
from app.services.audit_ledger import append_audit_entry

router = APIRouter(prefix="/api/clinical", tags=["clinical"])
CONFIDENCE_THRESHOLD = settings.confidence_threshold
CRITICAL_ATTRIBUTES = frozenset({"blood_group", "allergy", "medication_dose"})


class NationalIdExtractionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: uuid.UUID
    national_id: str = Field(min_length=14, max_length=14, pattern=r"^[0-9]{14}$")
    document_ref: str = Field(min_length=1, max_length=512)
    confidence: float = Field(ge=0, le=1)


class MedicalFieldExtractionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: uuid.UUID
    resource_type: str = Field(min_length=1, max_length=80)
    identity_key: str = Field(min_length=1, max_length=200)
    attribute_key: Literal[
        "blood_group", "allergy", "medication_dose", "condition", "other"
    ]
    value: str = Field(min_length=1, max_length=5000)
    confidence: float = Field(ge=0, le=1)
    document_ref: str = Field(min_length=1, max_length=512)
    resource_metadata: dict[str, object] = Field(default_factory=dict)

    @field_validator("identity_key")
    @classmethod
    def normalize_identity_key(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not normalized:
            raise ValueError("identity_key must not be blank")
        return normalized

    @field_validator("resource_type", "document_ref")
    @classmethod
    def trim_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized

    @model_validator(mode="after")
    def validate_metadata_size(self) -> "MedicalFieldExtractionRequest":
        encoded = json.dumps(self.resource_metadata, allow_nan=False).encode("utf-8")
        if len(encoded) > 16_384:
            raise ValueError("resource_metadata exceeds the allowed size")
        return self


class ResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: Literal["accept_incoming", "keep_verified"] = "accept_incoming"


def classify_extraction_state(
    confidence: float,
    *,
    critical_attribute: bool,
    has_conflict: bool = False,
) -> VerificationState:
    if not 0 <= confidence <= 1:
        raise ValueError("confidence must be between 0 and 1")
    if has_conflict:
        return VerificationState.S_CONF
    if critical_attribute or confidence < CONFIDENCE_THRESHOLD:
        return VerificationState.S_PEND
    return VerificationState.S_VER


def _require_approved_physician(
    db: Session,
    actor: User,
    patient_id: uuid.UUID,
) -> PhysicianProfile:
    if actor.role is not UserRole.PHYSICIAN:
        raise HTTPException(status_code=403, detail="forbidden_role")
    physician = db.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
    )
    if physician is None or not physician.approved:
        raise HTTPException(status_code=403, detail="approved_physician_required")
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    if not physician_has_patient_access(db, physician.id, patient.id):
        raise HTTPException(status_code=403, detail="patient_consent_required")
    return physician


def _national_id_digest(value: str) -> str:
    secret = settings.jwt_secret_key.get_secret_value().encode("utf-8")
    return hmac.new(secret, b"meditrust:national-id:" + value.encode("ascii"), hashlib.sha256).hexdigest()


def _resource_payload(resource: FhirResource) -> dict[str, Any]:
    return {
        "id": str(resource.id),
        "patient_id": str(resource.patient_id),
        "resource_type": resource.resource_type,
        "resource": resource.resource,
        "verification_state": resource.verification_state.value,
        "critical_attribute": resource.critical_attribute,
        "is_current": resource.is_current,
    }


def submit_national_id_extraction(
    payload: NationalIdExtractionRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, str]:
    physician = _require_approved_physician(db, actor, payload.patient_id)
    patient = db.get(Patient, payload.patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    state = classify_extraction_state(
        payload.confidence,
        critical_attribute=False,
    )
    check = IdCheck(
        user_id=patient.user_id,
        submitted_by_user_id=actor.id,
        national_id_hash=_national_id_digest(payload.national_id),
        document_ref=payload.document_ref,
        confidence_score=payload.confidence,
        verification_state=state,
    )
    if state is VerificationState.S_PEND:
        check.reviewed_by_user_id = None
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
                "physician_id": str(physician.id),
                "verification_state": state.value,
            },
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="id_check_transaction_conflict") from error
    except SQLAlchemyError:
        db.rollback()
        raise
    return {"id_check_id": str(check.id), "verification_state": state.value}


def submit_medical_field_extraction(
    payload: MedicalFieldExtractionRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, object]:
    physician = _require_approved_physician(db, actor, payload.patient_id)
    patient = db.get(Patient, payload.patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="patient_not_found")

    identity_key = payload.identity_key
    existing = db.scalars(
        select(FhirResource).where(
            FhirResource.patient_id == patient.id,
            FhirResource.resource_type == payload.resource_type,
            FhirResource.verification_state == VerificationState.S_VER,
            FhirResource.is_current.is_(True),
        )
    ).all()
    matching = [
        item
        for item in existing
        if item.resource.get("identity_key") == identity_key
    ]
    conflict_source = next(
        (item for item in matching if item.resource.get("value") != payload.value),
        None,
    )
    critical = payload.attribute_key in CRITICAL_ATTRIBUTES
    state = classify_extraction_state(
        payload.confidence,
        critical_attribute=critical,
        has_conflict=conflict_source is not None,
    )
    now = datetime.now(timezone.utc)
    resource_data: dict[str, object] = {
        **payload.resource_metadata,
        "identity_key": identity_key,
        "attribute_key": payload.attribute_key,
        "value": payload.value,
    }
    resource = FhirResource(
        patient_id=patient.id,
        resource_type=payload.resource_type,
        resource=resource_data,
        verification_state=state,
        critical_attribute=critical,
        is_current=state is VerificationState.S_VER,
        verified_at=now if state is VerificationState.S_VER else None,
    )
    db.add(resource)
    try:
        db.flush()
        db.add(
            Provenance(
                resource_id=resource.id,
                actor_id=actor.id,
                source_type="medical_document_vlm",
                document_ref=payload.document_ref,
                confidence_score=payload.confidence,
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
        elif state is VerificationState.S_CONF:
            db.add(
                ReviewTask(
                    resource_id=resource.id,
                    patient_id=patient.id,
                    reason="verified_fact_conflict_requires_review",
                )
            )
        if state is VerificationState.S_CONF and conflict_source is not None:
            db.add(
                Conflict(
                    patient_id=patient.id,
                    incoming_resource_id=resource.id,
                    verified_resource_id=conflict_source.id,
                    conflict_type="verified_fact_contradiction",
                    details={},
                )
            )
        for previous in matching:
            if state is VerificationState.S_VER:
                previous.is_current = False

        audit_event = (
            AuditEventType.CONFLICT_RAISED
            if state is VerificationState.S_CONF
            else AuditEventType.DOCUMENT_UPLOADED
        )
        append_audit_entry(
            db,
            actor.id,
            audit_event,
            {
                "resource_id": str(resource.id),
                "patient_id": str(patient.id),
                "verification_state": state.value,
                "confidence": payload.confidence,
            },
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(resource)
    return {
        "resource": _resource_payload(resource),
        "review_required": state is not VerificationState.S_VER,
        "conflict_with": str(conflict_source.id) if conflict_source else None,
    }


@router.get("/patients/{patient_id}/resources")
def patient_resources(
    patient_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, object]:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise HTTPException(status_code=404, detail="patient_not_found")
    if actor.role is UserRole.PATIENT:
        if patient.user_id != actor.id:
            raise HTTPException(status_code=403, detail="patient_access_denied")
    elif actor.role is UserRole.PHYSICIAN:
        _require_approved_physician(db, actor, patient_id)
    else:
        raise HTTPException(status_code=403, detail="forbidden_role")
    resources = db.scalars(
        select(FhirResource)
        .where(FhirResource.patient_id == patient.id)
        .order_by(FhirResource.created_at.desc())
    ).all()
    return {"patient_id": str(patient.id), "resources": [_resource_payload(item) for item in resources]}


@router.get("/review-queue")
def review_queue(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PHYSICIAN)),
) -> dict[str, list[dict[str, object]]]:
    physician = db.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
    )
    if physician is None or not physician.approved:
        raise HTTPException(status_code=403, detail="approved_physician_required")
    tasks = db.scalars(
        select(ReviewTask)
        .where(ReviewTask.state == ReviewTaskState.OPEN)
        .order_by(ReviewTask.created_at)
    ).all()
    visible_tasks: list[dict[str, object]] = []
    for task in tasks:
        if not physician_has_patient_access(db, physician.id, task.patient_id):
            continue
        resource = db.get(FhirResource, task.resource_id) if task.resource_id else None
        provenance = (
            db.scalar(
                select(Provenance)
                .where(Provenance.resource_id == task.resource_id)
                .order_by(Provenance.timestamp.desc())
                .limit(1)
            )
            if task.resource_id
            else None
        )
        visible_tasks.append(
            {
                "task_id": str(task.id),
                "resource": _resource_payload(resource) if resource is not None else None,
                "reason": task.reason,
                "confidence": provenance.confidence_score if provenance is not None else None,
            }
        )
    id_checks = db.scalars(
        select(IdCheck)
        .where(IdCheck.verification_state == VerificationState.S_PEND)
        .order_by(IdCheck.created_at)
    ).all()
    visible_id_checks = []
    for check in id_checks:
        patient = db.scalar(select(Patient).where(Patient.user_id == check.user_id))
        if (
            patient is not None
            and check.submitted_by_user_id != actor.id
            and physician_has_patient_access(db, physician.id, patient.id)
        ):
            visible_id_checks.append(
                {
                    "id_check_id": str(check.id),
                    "patient_id": str(patient.id),
                    "confidence": check.confidence_score,
                }
            )
    return {"medical_fields": visible_tasks, "id_checks": visible_id_checks}


@router.post("/id-checks/{id_check_id}/review")
def review_national_id_check(
    id_check_id: uuid.UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PHYSICIAN)),
) -> dict[str, str]:
    check = db.scalar(select(IdCheck).where(IdCheck.id == id_check_id).with_for_update())
    if check is None:
        raise HTTPException(status_code=404, detail="id_check_not_found")
    physician = db.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
    )
    patient = db.scalar(select(Patient).where(Patient.user_id == check.user_id))
    if (
        physician is None
        or not physician.approved
        or patient is None
        or check.submitted_by_user_id == actor.id
        or not physician_has_patient_access(db, physician.id, patient.id)
    ):
        raise HTTPException(status_code=403, detail="id_check_review_access_denied")
    if check.verification_state is not VerificationState.S_PEND:
        raise HTTPException(status_code=409, detail="id_check_already_reviewed")
    check.verification_state = VerificationState.S_VER
    check.reviewed_by_user_id = actor.id
    check.reviewed_at = datetime.now(timezone.utc)
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.ID_CHECK_REVIEWED,
        {"id_check_id": str(check.id), "patient_id": str(patient.id)},
    )
    db.commit()
    return {"id_check_id": str(check.id), "verification_state": check.verification_state.value}


@router.post("/resources/{resource_id}/review")
def review_resource(
    resource_id: uuid.UUID,
    payload: ResolveRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PHYSICIAN)),
) -> dict[str, object]:
    physician = db.scalar(
        select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
    )
    if physician is None or not physician.approved:
        raise HTTPException(status_code=403, detail="approved_physician_required")
    resource = db.scalar(
        select(FhirResource).where(FhirResource.id == resource_id).with_for_update()
    )
    if resource is None:
        raise HTTPException(status_code=404, detail="resource_not_found")
    if not physician_has_patient_access(db, physician.id, resource.patient_id):
        raise HTTPException(status_code=403, detail="patient_consent_required")
    if resource.verification_state not in {
        VerificationState.S_PEND,
        VerificationState.S_CONF,
    }:
        raise HTTPException(status_code=409, detail="resource_already_reviewed")
    provenance = db.scalar(
        select(Provenance).where(
            Provenance.resource_id == resource.id,
            Provenance.source_type == "medical_document_vlm",
        )
    )
    if provenance is not None and provenance.actor_id == actor.id:
        raise HTTPException(status_code=403, detail="independent_physician_review_required")

    conflicts = db.scalars(
        select(Conflict).where(
            Conflict.incoming_resource_id == resource.id,
            Conflict.resolved_at.is_(None),
        )
    ).all()
    now = datetime.now(timezone.utc)
    if resource.verification_state is VerificationState.S_CONF and not conflicts:
        raise HTTPException(status_code=409, detail="unresolved_conflict_missing")
    if payload.resolution == "accept_incoming":
        for conflict in conflicts:
            previous = db.get(FhirResource, conflict.verified_resource_id)
            if previous is not None:
                previous.is_current = False
            conflict.resolved_by_user_id = actor.id
            conflict.resolved_at = now
        resource.verification_state = VerificationState.S_VER
        resource.is_current = True
        resource.verified_by_user_id = actor.id
        resource.verified_at = now
    else:
        if resource.verification_state is not VerificationState.S_CONF:
            raise HTTPException(status_code=409, detail="keep_verified_requires_conflict")
        resource.is_current = False
        for conflict in conflicts:
            conflict.resolved_by_user_id = actor.id
            conflict.resolved_at = now

    tasks = db.scalars(
        select(ReviewTask).where(
            ReviewTask.resource_id == resource.id,
            ReviewTask.state == ReviewTaskState.OPEN,
        )
    ).all()
    for task in tasks:
        task.state = ReviewTaskState.COMPLETED
        task.completed_at = now
    append_audit_entry(
        db,
        actor.id,
        AuditEventType.CONFLICT_RESOLVED
        if conflicts
        else AuditEventType.DOCUMENT_REVIEWED,
        {
            "resource_id": str(resource.id),
            "resolution": payload.resolution,
            "patient_id": str(resource.patient_id),
        },
    )
    db.commit()
    db.refresh(resource)
    return {"resource": _resource_payload(resource), "resolution": payload.resolution}
