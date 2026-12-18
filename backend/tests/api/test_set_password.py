"""app.scripts.set_password: replaces a password, revokes existing tokens, rejects weak passwords."""

from __future__ import annotations

import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.identity import User, UserRole
from app.scripts.set_password import set_password
from app.security import hash_password


@pytest.fixture
def engine():
    engine = sa.create_engine(get_settings().sync_database_url)
    yield engine
    engine.dispose()


async def test_set_password_replaces_password_and_revokes_tokens(client: httpx.AsyncClient, engine) -> None:
    email = f"rotate-{uuid.uuid4().hex[:8]}@example.com"
    with Session(engine) as session:
        session.add(
            User(email=email, password_hash=hash_password("OldPass123"), full_name="Rotate Me", role=UserRole.admin)
        )
        session.commit()

    def login(password: str) -> httpx.Response:
        return client.post("/api/auth/login", json={"email": email, "password": password, "role": "admin"})

    old_token = (await login("OldPass123")).json()["access_token"]

    with Session(engine) as session:
        assert set_password(session, email.upper(), "NewPass456")

    assert (await login("OldPass123")).status_code == 401
    assert (await login("NewPass456")).status_code == 200
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_token}"})
    assert me.status_code == 401


def test_set_password_rejects_weak_password_and_unknown_user(engine) -> None:
    with Session(engine) as session:
        with pytest.raises(ValueError, match="at least 8 characters"):
            set_password(session, "nobody@example.com", "short")
        assert set_password(session, "nobody@example.com", "LongEnough123") is False
