# MediTrust AI engineering and security standards

These rules apply across backend, mobile, web, and firmware. Preserve the
invariants in [`.cursorrules`](../.cursorrules) and treat patient data as
highly sensitive.

## Architecture and typing

- Keep API transport, application services, domain rules, persistence, and
  device protocol code in separate layers.
- Python code uses explicit types and SQLAlchemy 2 typed mappings. Use Pydantic
  v2 models for external input/output and enforce bounds, enums, normalization,
  and cross-field validation at the boundary.
- Use only the six PostgreSQL schemas: `identity`, `clinical`, `scheduling`,
  `audit`, `device`, and `social`. Do not add a gamification or triage schema.
- Apply schema/index/trigger changes through database initialization or a
  migration; `create_all` alone does not migrate existing tables.

## Roles and authorization

- The only human roles are `patient`, `physician`, and `admin`.
- Public registration accepts patients and physicians only. Seed/provision
  admin users through a trusted process. A physician gains offline responder
  access only after explicit approval.
- Enforce authorization on every object access. Patients may access only their
  own records and appointments; physicians must be approved and appropriately
  scoped. Never trust a client-supplied role or owner ID.
- Use parameterized SQL/SQLAlchemy expressions. Treat all client values as
  hostile and validate UUIDs, lengths, enums, upload types, and identifiers.
- Return stable structured JSON errors; do not expose stack traces, SQL,
  tokens, passwords, secrets, or local paths. Never log OTPs, raw identity
  documents, or private key material.

## Verification and clinical boundaries

- Egyptian National ID OCR and medical-document VLM use the fixed confidence
  gate `0.99`. Any field below 0.99 is `S_PEND`.
- `blood_group`, `allergy`, and `medication_dose` are always `S_PEND` for
  specialist physician review, even at confidence 1.0. They can never be
  auto-assigned `S_VER`. Conflicts are `S_CONF`; never silently resolve them.
- Track actor, source type, document reference, timestamp, and confidence in
  clinical provenance. Only `S_VER` facts may enter `S_EMERG`.
- Do not add definitive AI diagnosis generation.

## Appointment and consent lifecycle

- Booking inserts an appointment in `Requested` state and an
  `Appointment_Temp` consent in a single transaction. Enforce unique
  `(physician_id, slot_id)` appointments and `(physician_id, start_time)` slots.
- Completing, cancelling, or rejecting an appointment revokes its temporary
  consent in that same transaction. Explicit consent can be granted/revoked
  independently and records `revoked_at`.
- Test atomic rollback, duplicate slot booking, unauthorized transitions, and
  consent isolation.

## Audit ledger

- Canonicalize ledger JSON deterministically and hash it with SHA-256 together
  with `previous_hash`.
- Install a PostgreSQL `BEFORE UPDATE OR DELETE` trigger on
  `audit.ledger_entries` that raises `Audit ledger is append-only`.
- Include platform events and six Smart Band event types. Test chain
  verification and trigger rejection for both update and delete.

## Smart Band cryptography

- Encode `S_EMERG` as canonical CBOR containing only verified blood group,
  severe allergies, chronic conditions, and verified emergency contacts.
- Use canonical CBOR header bytes `H` as AES-GCM AAD; use a 12-byte nonce `N`,
  AES-256-GCM ciphertext plus tag `C`, and ECDSA P-256 raw 64-byte signature
  `S` over `H || N || C`. The outer canonical CBOR envelope is `[H, N, C, S]`.
- Derive the band key with HKDF-SHA256 from epoch key `K_epoch`, using
  `key_id || tag_uid` as `info`; key IDs are 16 bytes and NTAG215 UIDs are
  7 bytes. Reject complete envelopes larger than 504 bytes.
- Store only wrapped epoch keys. Keep the master key and signing private key
  server-side and out of logs, source control, and client configuration.
- Reject malformed CBOR, invalid keys/signatures/tags, expired payloads, and
  blocklisted bands. Do not fall back to plaintext or weaker cryptography.

## Tests and UX

- Every new API route or security-sensitive engine includes focused `pytest`
  tests in `backend/tests/`. Test forged/expired JWTs, RBAC, IDOR, SQL/XSS
  payloads where relevant, race/replay cases, input boundaries, and structured
  error responses.
- Use explicit commits/rollbacks and database constraints for security-
  sensitive races. Run focused tests and relevant backend/frontend checks.
- Maintain Arabic/English localization and correct RTL/LTR mirroring. Meet
  keyboard/touch accessibility and do not rely on color alone for
  verification, conflicts, or urgency.
- Do not reintroduce gamification, triage assessments, `emergency_bay`, a
  separate paramedic role, or `EV1` tokens.
