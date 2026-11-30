"""Appointment booking and consent lifecycle endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth_and_audit import current_user, require_roles
from app.database import get_db
from app.models.audit import AuditEventType, Consent, ConsentType
from app.models.clinical import Patient
from app.models.identity import PhysicianProfile, User, UserRole
from app.models.scheduling import Appointment, AppointmentStatus, Slot, SlotStatus
from app.services.audit_ledger import append_audit_entry

router = APIRouter(prefix="/api/scheduling", tags=["scheduling"])


class BookingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot_id: uuid.UUID


class AppointmentStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["Accepted", "Rejected", "Cancelled", "Completed"]


def _appointment_response(appointment: Appointment) -> dict[str, str]:
    return {
        "id": str(appointment.id),
        "patient_id": str(appointment.patient_id),
        "physician_id": str(appointment.physician_id),
        "slot_id": str(appointment.slot_id),
        "status": appointment.status.value,
    }


@router.get("/physicians/{physician_id}/slots")
def available_slots(
    physician_id: uuid.UUID,
    db: Session = Depends(get_db),
    _actor: User = Depends(current_user),
) -> list[dict[str, str]]:
    physician = db.get(PhysicianProfile, physician_id)
    if physician is None or not physician.approved:
        raise HTTPException(status_code=404, detail="approved_physician_not_found")
    now = datetime.now(timezone.utc)
    slots = db.scalars(
        select(Slot)
        .where(
            Slot.physician_id == physician_id,
            Slot.status == SlotStatus.AVAILABLE,
            Slot.start_time > now,
        )
        .order_by(Slot.start_time)
    ).all()
    return [
        {
            "id": str(slot.id),
            "start_time": slot.start_time.isoformat(),
            "end_time": slot.end_time.isoformat(),
        }
        for slot in slots
    ]


@router.post("/appointments", status_code=status.HTTP_201_CREATED)
def book_appointment(
    payload: BookingRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.PATIENT)),
) -> dict[str, str]:
    patient = db.scalar(select(Patient).where(Patient.user_id == actor.id))
    if patient is None:
        raise HTTPException(status_code=409, detail="patient_profile_missing")
    slot = db.scalar(select(Slot).where(Slot.id == payload.slot_id).with_for_update())
    if slot is None or slot.status is not SlotStatus.AVAILABLE:
        raise HTTPException(status_code=409, detail="slot_unavailable")
    if slot.start_time <= datetime.now(timezone.utc):
        raise HTTPException(status_code=409, detail="slot_in_the_past")
    physician = db.get(PhysicianProfile, slot.physician_id)
    if physician is None or not physician.approved:
        raise HTTPException(status_code=409, detail="approved_physician_required")

    appointment = Appointment(
        patient_id=patient.id,
        physician_id=physician.id,
        slot_id=slot.id,
        status=AppointmentStatus.REQUESTED,
    )
    db.add(appointment)
    try:
        db.flush()
        consent = Consent(
            patient_id=patient.id,
            physician_id=physician.id,
            appointment_id=appointment.id,
            consent_type=ConsentType.APPOINTMENT_TEMP,
            purpose="appointment",
            granted_by_user_id=actor.id,
        )
        db.add(consent)
        db.flush()
        slot.status = SlotStatus.BOOKED
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.APPOINTMENT_REQUESTED,
            {
                "appointment_id": str(appointment.id),
                "patient_id": str(patient.id),
                "physician_id": str(physician.id),
                "slot_id": str(slot.id),
                "consent_id": str(consent.id),
            },
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="appointment_booking_conflict") from error
    db.refresh(appointment)
    return _appointment_response(appointment)


@router.get("/appointments")
def list_appointments(
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> list[dict[str, str]]:
    if actor.role is UserRole.PATIENT:
        patient = db.scalar(select(Patient).where(Patient.user_id == actor.id))
        if patient is None:
            return []
        query = select(Appointment).where(Appointment.patient_id == patient.id)
    elif actor.role is UserRole.PHYSICIAN:
        physician = db.scalar(
            select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
        )
        if physician is None or not physician.approved:
            raise HTTPException(status_code=403, detail="approved_physician_required")
        query = select(Appointment).where(Appointment.physician_id == physician.id)
    else:
        raise HTTPException(status_code=403, detail="forbidden_role")
    appointments = db.scalars(query.order_by(Appointment.requested_at.desc())).all()
    return [_appointment_response(item) for item in appointments]


@router.patch("/appointments/{appointment_id}/status")
def update_appointment_status(
    appointment_id: uuid.UUID,
    payload: AppointmentStatusRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(current_user),
) -> dict[str, str]:
    appointment = db.scalar(
        select(Appointment)
        .where(Appointment.id == appointment_id)
        .with_for_update()
    )
    if appointment is None:
        raise HTTPException(status_code=404, detail="appointment_not_found")
    slot = db.scalar(select(Slot).where(Slot.id == appointment.slot_id).with_for_update())
    target = AppointmentStatus(payload.status)

    if actor.role is UserRole.PHYSICIAN:
        physician = db.scalar(
            select(PhysicianProfile).where(PhysicianProfile.user_id == actor.id)
        )
        if physician is None or not physician.approved or physician.id != appointment.physician_id:
            raise HTTPException(status_code=403, detail="appointment_access_denied")
        allowed = {
            AppointmentStatus.REQUESTED: {
                AppointmentStatus.ACCEPTED,
                AppointmentStatus.REJECTED,
            },
            AppointmentStatus.ACCEPTED: {AppointmentStatus.COMPLETED},
        }
        if target not in allowed.get(appointment.status, set()):
            raise HTTPException(status_code=409, detail="invalid_appointment_transition")
    elif actor.role is UserRole.PATIENT:
        patient = db.scalar(select(Patient).where(Patient.user_id == actor.id))
        if (
            patient is None
            or patient.id != appointment.patient_id
            or target is not AppointmentStatus.CANCELLED
            or appointment.status not in {AppointmentStatus.REQUESTED, AppointmentStatus.ACCEPTED}
        ):
            raise HTTPException(status_code=403, detail="appointment_access_denied")
    elif actor.role is UserRole.ADMIN:
        if target is not AppointmentStatus.CANCELLED or appointment.status not in {
            AppointmentStatus.REQUESTED,
            AppointmentStatus.ACCEPTED,
        }:
            raise HTTPException(status_code=409, detail="invalid_appointment_transition")
    else:
        raise HTTPException(status_code=403, detail="forbidden_role")

    appointment.status = target
    appointment.decided_at = datetime.now(timezone.utc)
    if target in {
        AppointmentStatus.REJECTED,
        AppointmentStatus.CANCELLED,
        AppointmentStatus.COMPLETED,
    }:
        consent = db.scalar(
            select(Consent)
            .where(
                Consent.appointment_id == appointment.id,
                Consent.consent_type == ConsentType.APPOINTMENT_TEMP,
                Consent.revoked_at.is_(None),
            )
            .with_for_update()
        )
        if consent is None:
            raise HTTPException(status_code=409, detail="appointment_consent_missing")
        consent.revoked_at = datetime.now(timezone.utc)
        append_audit_entry(
            db,
            actor.id,
            AuditEventType.CONSENT_REVOKED,
            {"consent_id": str(consent.id), "appointment_id": str(appointment.id)},
        )
    if target in {AppointmentStatus.REJECTED, AppointmentStatus.CANCELLED} and slot is not None:
        slot.status = SlotStatus.UNAVAILABLE

    audit_event = {
        AppointmentStatus.ACCEPTED: AuditEventType.APPOINTMENT_ACCEPTED,
        AppointmentStatus.REJECTED: AuditEventType.APPOINTMENT_REJECTED,
        AppointmentStatus.CANCELLED: AuditEventType.APPOINTMENT_CANCELLED,
        AppointmentStatus.COMPLETED: AuditEventType.APPOINTMENT_COMPLETED,
    }[target]
    append_audit_entry(
        db,
        actor.id,
        audit_event,
        {"appointment_id": str(appointment.id), "status": target.value},
    )
    db.commit()
    db.refresh(appointment)
    return _appointment_response(appointment)
