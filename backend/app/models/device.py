"""Smart Band inventory, key epochs, blocklist, payload faults, and SOS events."""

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
    LargeBinary,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utcnow


class DeviceEventState(str, enum.Enum):
    RECEIVED = "received"
    VERIFIED = "verified"
    REJECTED = "rejected"
    RESOLVED = "resolved"


class Band(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "bands"
    __table_args__ = (
        CheckConstraint("octet_length(tag_uid) = 7", name="ck_band_ntag215_uid_length"),
        Index("ix_bands_patient_active", "patient_id", "is_active"),
        {"schema": "device"},
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=False
    )
    tag_uid: Mapped[bytes] = mapped_column(LargeBinary(7), nullable=False, unique=True)
    key_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, unique=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    enrolled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )


class KeyEpoch(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "key_epochs"
    __table_args__ = (
        CheckConstraint("epoch_number > 0", name="ck_key_epoch_positive"),
        CheckConstraint("ends_at IS NULL OR ends_at > starts_at", name="ck_key_epoch_range"),
        {"schema": "device"},
    )

    epoch_number: Mapped[int] = mapped_column(nullable=False, unique=True)
    wrapped_epoch_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )


class BandBlocklist(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "band_blocklist"
    __table_args__ = (
        Index("ix_band_blocklist_active", "band_id", "revoked_at"),
        {"schema": "device"},
    )

    band_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("device.bands.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    reason: Mapped[str] = mapped_column(String(240), nullable=False)
    blocked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PayloadIssue(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "payload_issues"
    __table_args__ = (
        Index("ix_payload_issues_band_created", "band_id", "created_at"),
        {"schema": "device"},
    )

    band_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("device.bands.id", ondelete="RESTRICT"), nullable=True
    )
    issue_code: Mapped[str] = mapped_column(String(64), nullable=False)
    details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    state: Mapped[DeviceEventState] = mapped_column(
        Enum(
            DeviceEventState,
            name="payload_issue_state",
            native_enum=False,
            length=16,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=DeviceEventState.RECEIVED,
    )


class SosEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "sos_events"
    __table_args__ = (
        Index("ix_sos_events_patient_created", "patient_id", "created_at"),
        {"schema": "device"},
    )

    band_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("device.bands.id", ondelete="RESTRICT"), nullable=True
    )
    patient_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("clinical.patients.id", ondelete="RESTRICT"), nullable=True
    )
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=text("now()")
    )
    state: Mapped[DeviceEventState] = mapped_column(
        Enum(
            DeviceEventState,
            name="sos_event_state",
            native_enum=False,
            length=16,
            values_callable=lambda values: [item.value for item in values],
        ),
        nullable=False,
        default=DeviceEventState.RECEIVED,
    )
