"""PostgreSQL session management and creation of the six application schemas."""

from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models.base import Base

SCHEMAS = ("identity", "clinical", "scheduling", "audit", "device", "social")

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

_LEDGER_GUARD_FUNCTION = """
CREATE OR REPLACE FUNCTION audit.reject_ledger_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'Audit ledger is append-only';
END;
$$;
"""

_LEDGER_GUARD_TRIGGER = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger
        WHERE tgname = 'trg_audit_ledger_append_only'
          AND tgrelid = 'audit.ledger_entries'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_audit_ledger_append_only
        BEFORE UPDATE OR DELETE ON audit.ledger_entries
        FOR EACH ROW
        EXECUTE FUNCTION audit.reject_ledger_mutation();
    END IF;
END;
$$;
"""

_LEDGER_TRUNCATE_GUARD_TRIGGER = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger
        WHERE tgname = 'trg_audit_ledger_no_truncate'
          AND tgrelid = 'audit.ledger_entries'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_audit_ledger_no_truncate
        BEFORE TRUNCATE ON audit.ledger_entries
        FOR EACH STATEMENT
        EXECUTE FUNCTION audit.reject_ledger_mutation();
    END IF;
END;
$$;
"""


def init_db() -> None:
    """Create schemas and model tables, then enforce append-only ledger rows."""
    import app.models  # noqa: F401 - register every mapped model on Base.metadata

    with engine.begin() as connection:
        for schema in SCHEMAS:
            connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
        Base.metadata.create_all(bind=connection)
        connection.execute(text(_LEDGER_GUARD_FUNCTION))
        connection.execute(text(_LEDGER_GUARD_TRIGGER))
        connection.execute(text(_LEDGER_TRUNCATE_GUARD_TRIGGER))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
