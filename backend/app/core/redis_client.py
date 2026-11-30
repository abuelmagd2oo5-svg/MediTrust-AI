"""Redis-backed OTP and JWT deny-list helpers."""

from __future__ import annotations

import hmac
import secrets
from functools import lru_cache
from typing import Literal
from uuid import UUID

from redis import Redis

from app.config import settings

OtpChannel = Literal["email", "sms"]
_CONSUME_OTP_SCRIPT = """
local value = redis.call('GET', KEYS[1])
if value and value == ARGV[1] then
    redis.call('DEL', KEYS[1])
    return 1
end
return 0
"""


@lru_cache(maxsize=1)
def get_redis_client() -> Redis:
    return Redis.from_url(settings.redis_url, decode_responses=True, protocol=2)


def otp_key(user_id: UUID, channel: OtpChannel) -> str:
    return f"otp:{user_id}:{channel}"


def issue_otp(
    user_id: UUID,
    channel: OtpChannel,
    *,
    ttl_seconds: int = 300,
    redis_client: Redis | None = None,
) -> str:
    if ttl_seconds < 1:
        raise ValueError("OTP expiry must be positive")
    code = f"{secrets.randbelow(1_000_000):06d}"
    client = redis_client or get_redis_client()
    client.setex(otp_key(user_id, channel), ttl_seconds, code)
    return code


def verify_otp(
    user_id: UUID,
    channel: OtpChannel,
    code: str,
    *,
    redis_client: Redis | None = None,
) -> bool:
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return False
    client = redis_client or get_redis_client()
    # Lua makes comparison and one-time consumption atomic across workers.
    return bool(client.eval(_CONSUME_OTP_SCRIPT, 1, otp_key(user_id, channel), code))


def deny_token(jti: str, ttl_seconds: int, *, redis_client: Redis | None = None) -> None:
    if not jti or ttl_seconds < 1:
        raise ValueError("A token ID and positive deny-list TTL are required")
    client = redis_client or get_redis_client()
    client.setex(f"jwt:deny:{jti}", ttl_seconds, "1")


def is_token_denied(jti: str, *, redis_client: Redis | None = None) -> bool:
    client = redis_client or get_redis_client()
    result = client.exists(f"jwt:deny:{jti}")
    return hmac.compare_digest(str(int(result)), "1")
