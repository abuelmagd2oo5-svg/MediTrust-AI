from __future__ import annotations

from types import SimpleNamespace

from app.models.identity import UserRole
from seed import _seed_user


class FakeSession:
    def __init__(self, existing_user: object | None = None) -> None:
        self.existing_user = existing_user
        self.added: list[object] = []

    def scalar(self, _statement: object) -> object | None:
        return self.existing_user

    def add(self, instance: object) -> None:
        self.added.append(instance)

    def flush(self) -> None:
        pass


def test_new_seed_user_gets_generated_password(monkeypatch) -> None:
    generated_password = "generated-test-password"
    monkeypatch.setattr(
        "seed.secrets.token_urlsafe",
        lambda _length: generated_password,
    )
    monkeypatch.setattr("seed.hash_password", lambda password: f"hashed:{password}")
    session = FakeSession()

    user = _seed_user(
        session,
        email="seed.patient@meditrust.example",
        full_name="Seed Patient",
        role=UserRole.PATIENT,
    )

    assert user.hashed_password == f"hashed:{generated_password}"
    assert session.added == [user]


def test_existing_seed_user_password_is_not_reset(monkeypatch) -> None:
    existing_user = SimpleNamespace(
        role=UserRole.PATIENT,
        is_active=False,
        hashed_password="existing-hash",
    )

    def reject_password_reset(_password: str) -> str:
        raise AssertionError("existing seed password was reset")

    monkeypatch.setattr("seed.hash_password", reject_password_reset)
    session = FakeSession(existing_user)

    user = _seed_user(
        session,
        email="seed.patient@meditrust.example",
        full_name="Seed Patient",
        role=UserRole.PATIENT,
    )

    assert user is existing_user
    assert user.is_active is True
    assert user.hashed_password == "existing-hash"
