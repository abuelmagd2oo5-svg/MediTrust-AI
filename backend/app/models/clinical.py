"""Clinical source records, review state, and provenance."""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utcnow


class VerificationState(str, enum.Enum):
    S_VER = "S_VER"
    S_PEND = "S_PEND"
    S_CONF = "S_CONF"


class ReviewTaskState(str, enum.Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    REJECTED = "rejected"


class DocumentKind(str, enum.Enum):
    NATIONAL_ID = "national_id"
    MEDICAL = "medical"


class Patient(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "patients"
    __table_args__ = {"schema": "clinical"}

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.users.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    preferred_language: Mapped[str] = mapped_column(
        String(8), nullable=False, default="ar", server_default="ar"
    )

    user: Mapped["User"] = relationship("User", back_populates="patient")
    resources: Mapped[list[FhirResource]] = relationship(back_populates="patient")


class FhirResource(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "fhir_resources"
    __table_args__ = (
        Index("ix_fhir_patient_type_state", "patient_id", "resource_type", "verification_state"),
        {"schema": "clinical"},
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=False
    )
    resource_type: Mapped[str] = mapped_column(String(80), nullable=False)
    resource: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    verification_state: Mapped[VerificationState] = mapped_column(
        Enum(
            VerificationState,
            name="verification_state",
            native_enum=False,
            length=8,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=VerificationState.S_PEND,
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    critical_attribute: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    verified_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    patient: Mapped[Patient] = relationship(back_populates="resources")
    provenance: Mapped[list[Provenance]] = relationship(back_populates="resource")


class Provenance(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "provenance"
    __table_args__ = (
        UniqueConstraint("resource_id", "actor_id", "source_type", name="uq_provenance_source"),
        CheckConstraint(
            "confidence_score >= 0 AND confidence_score <= 1",
            name="ck_provenance_confidence_range",
        ),
        {"schema": "clinical"},
    )

    resource_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.fhir_resources.id", ondelete="CASCADE"), nullable=False
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=True
    )
    source_type: Mapped[str] = mapped_column(String(40), nullable=False)
    document_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    confidence_score: Mapped[float] = mapped_column(nullable=False)

    resource: Mapped[FhirResource] = relationship(back_populates="provenance")


class Document(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "(ocr_confidence IS NULL OR (ocr_confidence >= 0 AND ocr_confidence <= 1)) "
            "AND (vlm_confidence IS NULL OR (vlm_confidence >= 0 AND vlm_confidence <= 1))",
            name="ck_document_confidence_range",
        ),
        Index("ix_documents_patient_state", "patient_id", "verification_state"),
        {"schema": "clinical"},
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=False
    )
    uploaded_by_user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[DocumentKind] = mapped_column(
        Enum(
            DocumentKind,
            name="document_kind",
            native_enum=False,
            length=16,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
    )
    storage_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    media_type: Mapped[str] = mapped_column(String(120), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    ocr_confidence: Mapped[float | None] = mapped_column(nullable=True)
    vlm_confidence: Mapped[float | None] = mapped_column(nullable=True)
    verification_state: Mapped[VerificationState] = mapped_column(
        Enum(
            VerificationState,
            name="document_verification_state",
            native_enum=False,
            length=8,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=VerificationState.S_PEND,
    )
    extracted_data: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)


class CorrectionRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "correction_requests"
    __table_args__ = (
        Index("ix_correction_requests_patient_state", "patient_id", "state"),
        {"schema": "clinical"},
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("clinical.patients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    resource_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("clinical.fhir_resources.id", ondelete="RESTRICT"),
        nullable=False,
    )
    submitted_by_user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )


class ReviewTask(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "review_tasks"
    __table_args__ = (
        Index("ix_review_tasks_state_created", "state", "created_at"),
        {"schema": "clinical"},
    )

    document_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.documents.id", ondelete="RESTRICT"), nullable=True
    )
    resource_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.fhir_resources.id", ondelete="RESTRICT"), nullable=True
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=False
    )
    assigned_physician_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.physician_profiles.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    state: Mapped[ReviewTaskState] = mapped_column(
        Enum(
            ReviewTaskState,
            name="review_task_state",
            native_enum=False,
            length=16,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=ReviewTaskState.OPEN,
    )
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Conflict(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "conflicts"
    __table_args__ = (
        Index("ix_conflicts_patient_state", "patient_id", "verification_state"),
        {"schema": "clinical"},
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=False
    )
    incoming_resource_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.fhir_resources.id", ondelete="RESTRICT"), nullable=False
    )
    verified_resource_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.fhir_resources.id", ondelete="RESTRICT"), nullable=False
    )
    conflict_type: Mapped[str] = mapped_column(String(80), nullable=False)
    details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    verification_state: Mapped[VerificationState] = mapped_column(
        Enum(
            VerificationState,
            name="conflict_verification_state",
            native_enum=False,
            length=8,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=VerificationState.S_CONF,
    )
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
