"""Validated runtime settings loaded from environment or backend/.env."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        extra="ignore",
        case_sensitive=False,
    )

    database_url: str = "postgresql+psycopg://meditrust:meditrust-local-only@localhost:5432/meditrust_dev"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret_key: SecretStr = SecretStr("development-only-change-this-secret-before-deployment")
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_expire_minutes: int = Field(default=30, ge=1, le=1440)
    confidence_threshold: float = 0.99
    gemini_api_key: SecretStr | None = None
    band_signing_private_key_pem: SecretStr | None = None
    band_signing_public_key_pem: SecretStr | None = None
    band_master_key_hex: SecretStr | None = None
    payload_validity_hours: int = Field(default=168, ge=1, le=168)
    admin_email: str | None = Field(default=None, validation_alias="MEDTRUST_ADMIN_EMAIL")
    admin_password: SecretStr | None = Field(default=None, validation_alias="MEDTRUST_ADMIN_PASSWORD")
    admin_name: str = Field(
        default="MediTrust Administrator",
        validation_alias="MEDTRUST_ADMIN_NAME",
    )
    app_name: str = "MediTrust AI"

    @field_validator("confidence_threshold")
    @classmethod
    def enforce_sdd_confidence_gate(cls, value: float) -> float:
        if value != 0.99:
            raise ValueError("CONFIDENCE_THRESHOLD is fixed by the SDD at 0.99")
        return value

    @field_validator("jwt_secret_key")
    @classmethod
    def require_strong_jwt_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET_KEY must contain at least 32 UTF-8 bytes")
        return value

    @field_validator("band_master_key_hex")
    @classmethod
    def validate_band_master_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or value.get_secret_value() == "":
            return value
        encoded = value.get_secret_value()
        if len(encoded) != 64 or any(
            character not in "0123456789abcdefABCDEF" for character in encoded
        ):
            raise ValueError("BAND_MASTER_KEY_HEX must encode exactly 32 bytes")
        return value


settings = Settings()
