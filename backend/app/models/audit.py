"""Consent lifecycle and append-only tamper-evident audit ledger."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKeyMixin, utcnow


class ConsentType(str, enum.Enum):
    APPOINTMENT_TEMP = "Appointment_Temp"
    EXPLICIT = "Explicit"


class AuditEventType(str, enum.Enum):
    USER_REGISTERED = "user_registered"
    USER_LOGIN = "user_login"
    ID_CHECK_SUBMITTED = "id_check_submitted"
    ID_CHECK_REVIEWED = "id_check_reviewed"
    PHYSICIAN_APPROVED = "physician_approved"
    CONSENT_GRANTED = "consent_granted"
    CONSENT_REVOKED = "consent_revoked"
    APPOINTMENT_REQUESTED = "appointment_requested"
    APPOINTMENT_ACCEPTED = "appointment_accepted"
    APPOINTMENT_REJECTED = "appointment_rejected"
    APPOINTMENT_CANCELLED = "appointment_cancelled"
    APPOINTMENT_COMPLETED = "appointment_completed"
    DOCUMENT_UPLOADED = "document_uploaded"
    DOCUMENT_REVIEWED = "document_reviewed"
    CONFLICT_RAISED = "conflict_raised"
    CONFLICT_RESOLVED = "conflict_resolved"
    BAND_ENROLLED = "band_enrolled"
    BAND_PAYLOAD_ISSUED = "band_payload_issued"
    BAND_PAYLOAD_VERIFIED = "band_payload_verified"
    BAND_PAYLOAD_REJECTED = "band_payload_rejected"
    BAND_BLOCKLISTED = "band_blocklisted"
    BAND_SOS_RECEIVED = "band_sos_received"
    ADMIN_DECISION_RECORDED = "admin_decision_recorded"
    DEPENDENT_LINK_CHANGED = "dependent_link_changed"
    CORRECTION_REQUESTED = "correction_requested"
    APPOINTMENT_RESCHEDULED = "appointment_rescheduled"
    RATING_SUBMITTED = "rating_submitted"
    REPORT_SUBMITTED = "report_submitted"
    BAND_SYNC_RECEIVED = "band_sync_received"
    BAND_UNPAIRED = "band_unpaired"
    HOSPITAL_CREATED = "hospital_created"
    ROOM_CREATED = "room_created"
    SCHEDULE_CREATED = "schedule_created"
    EMERGENCY_CONTACT_CREATED = "emergency_contact_created"


class Consent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "consents"
    __table_args__ = (
        CheckConstraint(
            "(consent_type = 'Appointment_Temp' AND appointment_id IS NOT NULL) "
            "OR (consent_type = 'Explicit' AND appointment_id IS NULL)",
            name="ck_consent_appointment_scope",
        ),
        UniqueConstraint("appointment_id", name="uq_appointment_temporary_consent"),
        Index(
            "uq_active_explicit_consent",
            "patient_id",
            "physician_id",
            "purpose",
            unique=True,
            postgresql_where=text("consent_type = 'Explicit' AND revoked_at IS NULL"),
        ),
        Index("ix_consents_patient_revoked", "patient_id", "revoked_at"),
        {"schema": "audit"},
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=False
    )
    physician_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.physician_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    appointment_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("scheduling.appointments.id", ondelete="RESTRICT"),
        nullable=True,
    )
    consent_type: Mapped[ConsentType] = mapped_column(
        Enum(
            ConsentType,
            name="consent_type",
            native_enum=False,
            length=24,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
    )
    purpose: Mapped[str] = mapped_column(String(200), nullable=False)
    granted_by_user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=False
    )
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditLedgerEntry(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint("sequence > 0", name="ck_audit_sequence_positive"),
        CheckConstraint(
            "char_length(previous_hash) = 64 AND char_length(entry_hash) = 64",
            name="ck_audit_hash_lengths",
        ),
        UniqueConstraint("sequence", name="uq_audit_sequence"),
        UniqueConstraint("entry_hash", name="uq_audit_entry_hash"),
        Index("ix_audit_actor_sequence", "actor_id", "sequence"),
        {"schema": "audit"},
    )

    sequence: Mapped[int] = mapped_column(nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=True
    )
    event_type: Mapped[AuditEventType] = mapped_column(
        Enum(
            AuditEventType,
            name="audit_event_type",
            native_enum=False,
            length=40,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
    )
    details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
