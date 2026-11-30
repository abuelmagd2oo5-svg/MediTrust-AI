"""Password, JWT, and Smart Band cryptographic primitives.

Band envelopes use canonical CBOR ``[H, N, C, S]``. ``H`` is canonical CBOR
header bytes and the AES-GCM AAD; ``C`` includes the 16-byte GCM tag; ``S`` is
the 64-byte raw ECDSA r||s signature over H||N||C.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, Mapping

import cbor2
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from redis import Redis

from app.models.clinical import VerificationState
from app.core.redis_client import deny_token, is_token_denied

_PASSWORD_N = 2**15
_PASSWORD_R = 8
_PASSWORD_P = 1
_PASSWORD_SALT_BYTES = 16
_PASSWORD_HASH_BYTES = 32
_BAND_KEY_BYTES = 32
_BAND_NONCE_BYTES = 12
_GCM_TAG_BYTES = 16
_BAND_MAX_BYTES = 504
_BAND_MAX_VALIDITY_HOURS = 168
_ALLOWED_ROLES = frozenset({"patient", "physician", "admin"})

EmergencyCategory = Literal["blood_group", "allergy", "condition", "emergency_contact"]


@dataclass(frozen=True)
class AccessTokenClaims:
    subject: str
    role: str
    token_id: str
    issued_at: int
    expires_at: int


@dataclass(frozen=True)
class VerifiedEmergencyRecord:
    category: EmergencyCategory
    value: str | Mapping[str, str]
    verification_state: VerificationState
    severe: bool = False
    chronic: bool = False


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("Password must not be empty")
    salt = secrets.token_bytes(_PASSWORD_SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_PASSWORD_N,
        r=_PASSWORD_R,
        p=_PASSWORD_P,
        dklen=_PASSWORD_HASH_BYTES,
        maxmem=64 * 1024 * 1024,
    )
    return (
        f"scrypt${_PASSWORD_N}${_PASSWORD_R}${_PASSWORD_P}$"
        f"{_b64encode(salt)}${_b64encode(derived)}"
    )


def verify_password(password: str, encoded_hash: str) -> bool:
    try:
        scheme, n_text, r_text, p_text, salt_text, digest_text = encoded_hash.split("$", 5)
        if (
            scheme != "scrypt"
            or int(n_text) != _PASSWORD_N
            or int(r_text) != _PASSWORD_R
            or int(p_text) != _PASSWORD_P
        ):
            return False
        salt = _b64decode(salt_text)
        expected = _b64decode(digest_text)
        if len(salt) != _PASSWORD_SALT_BYTES or len(expected) != _PASSWORD_HASH_BYTES:
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=_PASSWORD_N,
            r=_PASSWORD_R,
            p=_PASSWORD_P,
            dklen=_PASSWORD_HASH_BYTES,
            maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, UnicodeDecodeError):
        return False


def create_access_token(
    subject: uuid.UUID | str,
    role: str,
    secret_key: str,
    *,
    expires_minutes: int = 30,
    now: datetime | None = None,
) -> str:
    if role not in _ALLOWED_ROLES:
        raise ValueError("Unsupported role")
    if expires_minutes < 1:
        raise ValueError("Token lifetime must be positive")
    issued = _aware_utc(now or datetime.now(timezone.utc))
    issued_at = int(issued.timestamp())
    payload = {
        "sub": str(subject),
        "role": role,
        "jti": uuid.uuid4().hex,
        "iat": issued_at,
        "exp": int((issued + timedelta(minutes=expires_minutes)).timestamp()),
    }
    header = {"alg": "HS256", "typ": "JWT"}
    encoded_header = _b64encode(
        json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    encoded_payload = _b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"{encoded_header}.{encoded_payload}".encode("ascii")
    signature = hmac.new(secret_key.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{encoded_header}.{encoded_payload}.{_b64encode(signature)}"


def verify_access_token(
    token: str,
    secret_key: str,
    redis_client: Redis,
    *,
    now: datetime | None = None,
) -> AccessTokenClaims:
    _, payload, _ = _decode_jwt(token, secret_key)
    current_time = int(_aware_utc(now or datetime.now(timezone.utc)).timestamp())
    subject = payload.get("sub")
    role = payload.get("role")
    token_id = payload.get("jti")
    issued_at = payload.get("iat")
    expires_at = payload.get("exp")
    if (
        not isinstance(subject, str)
        or not isinstance(role, str)
        or role not in _ALLOWED_ROLES
        or not isinstance(token_id, str)
        or not token_id
        or not isinstance(issued_at, int)
        or isinstance(issued_at, bool)
        or not isinstance(expires_at, int)
        or isinstance(expires_at, bool)
        or issued_at > current_time + 60
        or expires_at <= current_time
        or expires_at <= issued_at
    ):
        raise ValueError("Invalid or expired access token")
    if is_token_denied(token_id, redis_client=redis_client):
        raise ValueError("Revoked access token")
    return AccessTokenClaims(subject, role, token_id, issued_at, expires_at)


def revoke_access_token(token: str, secret_key: str, redis_client: Redis) -> None:
    _, payload, _ = _decode_jwt(token, secret_key)
    token_id = payload.get("jti")
    expires_at = payload.get("exp")
    if (
        not isinstance(token_id, str)
        or not token_id
        or not isinstance(expires_at, int)
        or isinstance(expires_at, bool)
    ):
        raise ValueError("Token is missing revocation claims")
    ttl = expires_at - int(datetime.now(timezone.utc).timestamp())
    if ttl > 0:
        deny_token(token_id, ttl, redis_client=redis_client)


def generate_ecdsa_keypair() -> tuple[bytes, bytes]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def derive_band_key_hkdf(epoch_key: bytes, key_id: bytes, tag_uid: bytes) -> bytes:
    if len(epoch_key) != _BAND_KEY_BYTES:
        raise ValueError("K_epoch must be exactly 32 bytes")
    if len(key_id) != 16:
        raise ValueError("key_id must be exactly 16 bytes")
    if len(tag_uid) != 7:
        raise ValueError("NTAG215 tag_uid must be exactly 7 bytes")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=_BAND_KEY_BYTES,
        salt=None,
        info=key_id + tag_uid,
    ).derive(epoch_key)


def wrap_epoch_key(epoch_key: bytes, master_key: bytes, epoch_number: int) -> bytes:
    if len(epoch_key) != _BAND_KEY_BYTES or len(master_key) != _BAND_KEY_BYTES:
        raise ValueError("Epoch and master keys must each be exactly 32 bytes")
    if epoch_number < 1:
        raise ValueError("Epoch number must be positive")
    nonce = secrets.token_bytes(_BAND_NONCE_BYTES)
    aad = str(epoch_number).encode("ascii")
    return nonce + AESGCM(master_key).encrypt(nonce, epoch_key, aad)


def unwrap_epoch_key(wrapped_key: bytes, master_key: bytes, epoch_number: int) -> bytes:
    if len(master_key) != _BAND_KEY_BYTES:
        raise ValueError("Master key must be exactly 32 bytes")
    if len(wrapped_key) != _BAND_NONCE_BYTES + _BAND_KEY_BYTES + _GCM_TAG_BYTES:
        raise ValueError("Wrapped epoch key has an invalid length")
    if epoch_number < 1:
        raise ValueError("Epoch number must be positive")
    try:
        key = AESGCM(master_key).decrypt(
            wrapped_key[:_BAND_NONCE_BYTES],
            wrapped_key[_BAND_NONCE_BYTES:],
            str(epoch_number).encode("ascii"),
        )
    except InvalidTag as error:
        raise ValueError("Wrapped epoch key authentication failed") from error
    if len(key) != _BAND_KEY_BYTES:
        raise ValueError("Unwrapped epoch key has an invalid length")
    return key


def compile_and_sign_emergency_payload(
    records: list[VerifiedEmergencyRecord],
    epoch_key: bytes,
    key_id: bytes,
    tag_uid: bytes,
    signing_private_key_pem: bytes,
    *,
    validity_hours: int = _BAND_MAX_VALIDITY_HOURS,
    now: datetime | None = None,
) -> bytes:
    if validity_hours < 1 or validity_hours > _BAND_MAX_VALIDITY_HOURS:
        raise ValueError("Payload validity must be between 1 and 168 hours")
    current = _aware_utc(now or datetime.now(timezone.utc))
    issued_at = int(current.timestamp())
    expires_at = int((current + timedelta(hours=validity_hours)).timestamp())
    key = derive_band_key_hkdf(epoch_key, key_id, tag_uid)
    header = {
        "v": 1,
        "kid": key_id,
        "uid": tag_uid,
        "iat": issued_at,
        "exp": expires_at,
    }
    header_bytes = cbor2.dumps(header, canonical=True)
    nonce = secrets.token_bytes(_BAND_NONCE_BYTES)
    cleartext = cbor2.dumps(_emergency_data(records), canonical=True)
    ciphertext = AESGCM(key).encrypt(nonce, cleartext, header_bytes)
    signing_key = _load_ecdsa_private_key(signing_private_key_pem)
    signature_der = signing_key.sign(
        header_bytes + nonce + ciphertext,
        ec.ECDSA(hashes.SHA256()),
    )
    signature_raw = _der_signature_to_raw(signature_der)
    encoded = cbor2.dumps(
        [header_bytes, nonce, ciphertext, signature_raw],
        canonical=True,
    )
    if len(encoded) > _BAND_MAX_BYTES:
        raise ValueError(f"Emergency payload exceeds {_BAND_MAX_BYTES} bytes")
    return encoded


def verify_and_decrypt_emergency_payload(
    encoded_payload: bytes,
    epoch_key: bytes,
    signing_public_key_pem: bytes,
    *,
    expected_key_id: bytes,
    expected_tag_uid: bytes,
    now: datetime | None = None,
) -> dict[str, object]:
    if len(encoded_payload) > _BAND_MAX_BYTES:
        raise ValueError("Emergency payload exceeds 504 bytes")
    if len(expected_key_id) != 16 or len(expected_tag_uid) != 7:
        raise ValueError("Expected band identifiers have invalid lengths")
    try:
        envelope = cbor2.loads(encoded_payload)
    except (ValueError, TypeError, EOFError) as error:
        raise ValueError("Malformed emergency payload") from error
    if (
        not isinstance(envelope, list)
        or len(envelope) != 4
        or not all(isinstance(part, bytes) for part in envelope)
    ):
        raise ValueError("Malformed emergency payload envelope")
    if cbor2.dumps(envelope, canonical=True) != encoded_payload:
        raise ValueError("Emergency payload envelope is not canonical CBOR")
    header_bytes, nonce, ciphertext, signature_raw = envelope
    if len(nonce) != _BAND_NONCE_BYTES or len(ciphertext) < _GCM_TAG_BYTES or len(signature_raw) != 64:
        raise ValueError("Invalid emergency payload component length")
    try:
        header = cbor2.loads(header_bytes)
    except (ValueError, TypeError, EOFError) as error:
        raise ValueError("Malformed emergency payload header") from error
    if (
        not isinstance(header, dict)
        or header.get("v") != 1
        or not isinstance(header.get("kid"), bytes)
        or len(header["kid"]) != 16
        or not isinstance(header.get("uid"), bytes)
        or len(header["uid"]) != 7
        or not _is_int_claim(header.get("iat"))
        or not _is_int_claim(header.get("exp"))
    ):
        raise ValueError("Invalid emergency payload header")
    if cbor2.dumps(header, canonical=True) != header_bytes:
        raise ValueError("Emergency payload header is not canonical CBOR")
    if not hmac.compare_digest(header["kid"], expected_key_id):
        raise ValueError("Emergency payload key ID mismatch")
    if not hmac.compare_digest(header["uid"], expected_tag_uid):
        raise ValueError("Emergency payload tag UID mismatch")
    current_time = int(_aware_utc(now or datetime.now(timezone.utc)).timestamp())
    issued_at = header["iat"]
    expires_at = header["exp"]
    if (
        issued_at > current_time + 60
        or expires_at <= current_time
        or expires_at <= issued_at
        or expires_at - issued_at > _BAND_MAX_VALIDITY_HOURS * 3600
    ):
        raise ValueError("Emergency payload is expired or has invalid validity")

    verification_key = _load_ecdsa_public_key(signing_public_key_pem)
    signature_der = _raw_signature_to_der(signature_raw)
    try:
        verification_key.verify(
            signature_der,
            header_bytes + nonce + ciphertext,
            ec.ECDSA(hashes.SHA256()),
        )
    except InvalidSignature as error:
        raise ValueError("Invalid emergency payload signature") from error

    band_key = derive_band_key_hkdf(epoch_key, header["kid"], header["uid"])
    try:
        cleartext = AESGCM(band_key).decrypt(nonce, ciphertext, header_bytes)
    except InvalidTag as error:
        raise ValueError("Emergency payload authentication failed") from error
    try:
        data = cbor2.loads(cleartext)
    except (ValueError, TypeError, EOFError) as error:
        raise ValueError("Malformed emergency payload contents") from error
    required_keys = {"blood_group", "allergies", "conditions", "emergency_contacts"}
    if not isinstance(data, dict) or set(data) != required_keys:
        raise ValueError("Invalid emergency payload contents")
    if (
        not isinstance(data["allergies"], list)
        or not all(isinstance(item, str) for item in data["allergies"])
        or not isinstance(data["conditions"], list)
        or not all(isinstance(item, str) for item in data["conditions"])
    ):
        raise ValueError("Invalid emergency payload contents")
    if not isinstance(data["emergency_contacts"], list) or not all(
        isinstance(contact, dict)
        and set(contact) <= {"name", "phone", "relationship"}
        and {"name", "phone"} <= set(contact)
        and all(isinstance(value, str) and value for value in contact.values())
        for contact in data["emergency_contacts"]
    ):
        raise ValueError("Invalid emergency payload contents")
    if data["blood_group"] is not None and not isinstance(data["blood_group"], str):
        raise ValueError("Invalid emergency payload contents")
    return data


def _emergency_data(records: list[VerifiedEmergencyRecord]) -> dict[str, object]:
    blood_groups: set[str] = set()
    allergies: set[str] = set()
    conditions: set[str] = set()
    contacts: dict[tuple[tuple[str, str], ...], dict[str, str]] = {}
    for record in records:
        if record.verification_state is not VerificationState.S_VER:
            continue
        if record.category == "blood_group":
            if not isinstance(record.value, str) or not record.value.strip():
                raise ValueError("Verified blood_group must be a non-empty string")
            blood_groups.add(record.value.strip())
        elif record.category == "allergy":
            if record.severe:
                allergies.add(_validated_text(record.value, "allergy"))
        elif record.category == "condition":
            if record.chronic:
                conditions.add(_validated_text(record.value, "condition"))
        elif record.category == "emergency_contact":
            if not isinstance(record.value, Mapping):
                raise ValueError("Emergency contact must be a string mapping")
            contact = dict(record.value)
            if set(contact) - {"name", "phone", "relationship"} or not {"name", "phone"} <= set(contact):
                raise ValueError("Emergency contact must contain name and phone only")
            if any(not isinstance(value, str) or not value.strip() for value in contact.values()):
                raise ValueError("Emergency contact values must be non-empty strings")
            normalized = tuple(sorted((key, value.strip()) for key, value in contact.items()))
            contacts[normalized] = dict(normalized)
        else:
            raise ValueError("Unsupported emergency record category")
    if len(blood_groups) > 1:
        raise ValueError("Multiple distinct S_VER blood_group values cannot be serialized")
    return {
        "blood_group": next(iter(blood_groups), None),
        "allergies": sorted(allergies),
        "conditions": sorted(conditions),
        "emergency_contacts": [contacts[key] for key in sorted(contacts)],
    }


def _validated_text(value: str | Mapping[str, str], name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Verified {name} must be a non-empty string")
    return value.strip()


def _load_ecdsa_private_key(pem: bytes) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        raise ValueError("Signing key must be an ECDSA P-256 private key")
    return key


def _load_ecdsa_public_key(pem: bytes) -> ec.EllipticCurvePublicKey:
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        raise ValueError("Verification key must be an ECDSA P-256 public key")
    return key


def _der_signature_to_raw(signature: bytes) -> bytes:
    r, s = utils.decode_dss_signature(signature)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _raw_signature_to_der(signature: bytes) -> bytes:
    if len(signature) != 64:
        raise ValueError("ECDSA signature must be 64 bytes")
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    return utils.encode_dss_signature(r, s)


def _decode_jwt(token: str, secret_key: str) -> tuple[dict[str, object], dict[str, object], bytes]:
    try:
        header_part, payload_part, signature_part = token.split(".")
        signing_input = f"{header_part}.{payload_part}".encode("ascii")
        supplied_signature = _b64decode(signature_part)
        expected_signature = hmac.new(
            secret_key.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        if not hmac.compare_digest(supplied_signature, expected_signature):
            raise ValueError("Invalid JWT signature")
        header_value = json.loads(_b64decode(header_part))
        payload_value = json.loads(_b64decode(payload_part))
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Malformed access token") from error
    if (
        not isinstance(header_value, dict)
        or header_value.get("alg") != "HS256"
        or header_value.get("typ") != "JWT"
        or not isinstance(payload_value, dict)
    ):
        raise ValueError("Invalid access token header or claims")
    return header_value, payload_value, supplied_signature


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    if not value or any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for char in value):
        raise ValueError("Invalid base64url value")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _is_int_claim(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Datetime must include a timezone")
    return value.astimezone(timezone.utc)
