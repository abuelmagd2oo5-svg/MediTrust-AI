"""Serialized audit-ledger appends and deterministic chain verification."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.audit import AuditEventType, AuditLedgerEntry

GENESIS_HASH = "0" * 64
_LEDGER_ADVISORY_LOCK = 0x4D5452555354


def append_audit_entry(
    db: Session,
    actor_id: UUID | None,
    event_type: AuditEventType,
    details: Mapping[str, Any],
) -> AuditLedgerEntry:
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _LEDGER_ADVISORY_LOCK})
    latest = db.scalar(
        select(AuditLedgerEntry).order_by(AuditLedgerEntry.sequence.desc()).limit(1)
    )
    sequence = 1 if latest is None else latest.sequence + 1
    previous_hash = GENESIS_HASH if latest is None else latest.entry_hash
    canonical = {
        "sequence": sequence,
        "actor_id": str(actor_id) if actor_id else None,
        "event_type": event_type.value,
        "details": dict(details),
        "previous_hash": previous_hash,
    }
    entry_hash = hashlib.sha256(_canonical_json(canonical)).hexdigest()
    entry = AuditLedgerEntry(
        sequence=sequence,
        actor_id=actor_id,
        event_type=event_type,
        details=dict(details),
        previous_hash=previous_hash,
        entry_hash=entry_hash,
    )
    db.add(entry)
    db.flush()
    return entry


def verify_audit_chain(entries: list[AuditLedgerEntry]) -> bool:
    previous_hash = GENESIS_HASH
    expected_sequence = 1
    for entry in entries:
        canonical = {
            "sequence": entry.sequence,
            "actor_id": str(entry.actor_id) if entry.actor_id else None,
            "event_type": entry.event_type.value,
            "details": entry.details,
            "previous_hash": previous_hash,
        }
        expected_hash = hashlib.sha256(_canonical_json(canonical)).hexdigest()
        if (
            entry.sequence != expected_sequence
            or entry.previous_hash != previous_hash
            or entry.entry_hash != expected_hash
        ):
            return False
        previous_hash = entry.entry_hash
        expected_sequence += 1
    return True


def _canonical_json(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
