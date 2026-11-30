"""Identity, account verification, physician approval, and contact models."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.clinical import VerificationState


class UserRole(str, enum.Enum):
    PATIENT = "patient"
    PHYSICIAN = "physician"
    ADMIN = "admin"


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = {"schema": "identity"}

    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(
            UserRole,
            name="user_role",
            native_enum=False,
            length=16,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        index=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    id_checks: Mapped[list[IdCheck]] = relationship(
        back_populates="user",
        foreign_keys="IdCheck.user_id",
    )
    physician_profile: Mapped[PhysicianProfile | None] = relationship(back_populates="user")
    patient: Mapped["Patient | None"] = relationship(
        "Patient", back_populates="user", uselist=False
    )


class IdCheck(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "id_checks"
    __table_args__ = (
        CheckConstraint(
            "confidence_score >= 0 AND confidence_score <= 1",
            name="ck_id_check_confidence_range",
        ),
        Index("ix_id_checks_user_state", "user_id", "verification_state"),
        {"schema": "identity"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=False
    )
    submitted_by_user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    national_id_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    document_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    confidence_score: Mapped[float] = mapped_column(nullable=False)
    verification_state: Mapped[VerificationState] = mapped_column(
        Enum(
            VerificationState,
            name="id_check_state",
            native_enum=False,
            length=8,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=VerificationState.S_PEND,
    )
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(foreign_keys=[user_id], back_populates="id_checks")


class PhysicianProfile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "physician_profiles"
    __table_args__ = {"schema": "identity"}

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.users.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    license_number: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    specialty: Mapped[str] = mapped_column(String(120), nullable=False)
    approved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    hospital_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("scheduling.hospitals.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    user: Mapped[User] = relationship(back_populates="physician_profile")


class DependentLink(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "dependent_links"
    __table_args__ = (
        UniqueConstraint("guardian_user_id", "dependent_user_id", name="uq_dependent_link"),
        {"schema": "identity"},
    )

    guardian_user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=False
    )
    dependent_user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=False
    )
    relationship_label: Mapped[str] = mapped_column(String(80), nullable=False)


class EmergencyContact(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "emergency_contacts"
    __table_args__ = (
        Index("ix_emergency_contacts_patient_state", "patient_user_id", "verification_state"),
        {"schema": "identity"},
    )

    patient_user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="RESTRICT"), nullable=False
    )
    contact_name: Mapped[str] = mapped_column(String(200), nullable=False)
    phone_number: Mapped[str] = mapped_column(String(32), nullable=False)
    relationship_label: Mapped[str] = mapped_column(String(80), nullable=False)
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    verification_state: Mapped[VerificationState] = mapped_column(
        Enum(
            VerificationState,
            name="contact_verification_state",
            native_enum=False,
            length=8,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=VerificationState.S_PEND,
    )
