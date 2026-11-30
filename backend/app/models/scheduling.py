"""Hospital scheduling, bookable slots, appointments, and ratings."""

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
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class AppointmentStatus(str, enum.Enum):
    REQUESTED = "Requested"
    ACCEPTED = "Accepted"
    REJECTED = "Rejected"
    CANCELLED = "Cancelled"
    COMPLETED = "Completed"


class SlotStatus(str, enum.Enum):
    AVAILABLE = "available"
    BOOKED = "booked"
    UNAVAILABLE = "unavailable"


class Hospital(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "hospitals"
    __table_args__ = {"schema": "scheduling"}

    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    timezone_name: Mapped[str] = mapped_column(
        String(64), nullable=False, default="UTC", server_default="UTC"
    )


class Room(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "rooms"
    __table_args__ = (
        UniqueConstraint("hospital_id", "room_code", name="uq_hospital_room_code"),
        {"schema": "scheduling"},
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("scheduling.hospitals.id", ondelete="RESTRICT"), nullable=False
    )
    room_code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default=text("true"))


class Schedule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "schedules"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_schedule_positive_range"),
        Index("ix_schedules_physician_range", "physician_id", "starts_at", "ends_at"),
        {"schema": "scheduling"},
    )

    physician_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.physician_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("scheduling.hospitals.id", ondelete="RESTRICT"), nullable=False
    )
    room_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("scheduling.rooms.id", ondelete="RESTRICT"), nullable=True
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    slots: Mapped[list[Slot]] = relationship(back_populates="schedule")


class Slot(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "slots"
    __table_args__ = (
        UniqueConstraint("physician_id", "start_time", name="uq_slot_physician_start"),
        CheckConstraint("end_time > start_time", name="ck_slot_positive_duration"),
        Index("ix_slots_schedule_status_start", "schedule_id", "status", "start_time"),
        {"schema": "scheduling"},
    )

    schedule_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("scheduling.schedules.id", ondelete="RESTRICT"), nullable=False
    )
    physician_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.physician_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[SlotStatus] = mapped_column(
        Enum(
            SlotStatus,
            name="slot_status",
            native_enum=False,
            length=16,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=SlotStatus.AVAILABLE,
        server_default=SlotStatus.AVAILABLE.value,
    )

    schedule: Mapped[Schedule] = relationship(back_populates="slots")


class Appointment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "appointments"
    __table_args__ = (
        UniqueConstraint("physician_id", "slot_id", name="uq_appointment_physician_slot"),
        Index("ix_appointments_physician_status", "physician_id", "status"),
        Index("ix_appointments_patient_created", "patient_id", "created_at"),
        {"schema": "scheduling"},
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=False
    )
    physician_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("identity.physician_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    slot_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("scheduling.slots.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[AppointmentStatus] = mapped_column(
        Enum(
            AppointmentStatus,
            name="appointment_status",
            native_enum=False,
            length=16,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=AppointmentStatus.REQUESTED,
        server_default=AppointmentStatus.REQUESTED.value,
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class Rating(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "ratings"
    __table_args__ = (
        UniqueConstraint("appointment_id", "patient_id", name="uq_rating_appointment_patient"),
        CheckConstraint("score >= 1 AND score <= 5", name="ck_rating_score_range"),
        {"schema": "scheduling"},
    )

    appointment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("scheduling.appointments.id", ondelete="RESTRICT"),
        nullable=False,
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=False
    )
    score: Mapped[int] = mapped_column(nullable=False)
    comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
