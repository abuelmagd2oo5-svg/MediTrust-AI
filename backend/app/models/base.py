"""قاعدة SQLAlchemy المشتركة لكل المخططات.

الجداول كلها على `Base` واحدة حتى تُنشأ معاً، لكن كل جدول يصرّح بمخطط
PostgreSQL الخاص به. العزل المنطقي (سريري مقابل تحفيز) يأتي من المخطط
ومن غياب العلاقات بين الجانبين، لا من محرّك قاعدة منفصل في هذه المرحلة.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class UUIDPrimaryKeyMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
        onupdate=utcnow,
    )
