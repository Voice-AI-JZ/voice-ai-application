from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest

from app.config import get_settings
from app.security import create_access_token
from tests.helpers import SEED_LOGINS, login

pytestmark = pytest.mark.usefixtures("seeded")


@pytest.mark.parametrize("role", ["admin", "business", "receptionist"])
async def test_seed_accounts_can_log_in(client: httpx.AsyncClient, role: str) -> None:
    email, password = SEED_LOGINS[role]
    response = await client.post("/api/auth/login", json={"email": email, "password": password, "role": role})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["user"]["role"] == role
    assert body["user"]["email"] == email


async def test_login_email_is_case_insensitive(client: httpx.AsyncClient) -> None:
    email, password = SEED_LOGINS["admin"]
    response = await client.post(
        "/api/auth/login", json={"email": email.upper(), "password": password, "role": "admin"}
    )
    assert response.status_code == 200


async def test_failures_return_identical_401(client: httpx.AsyncClient) -> None:
    admin_email, admin_password = SEED_LOGINS["admin"]
    attempts = [
        {"email": admin_email, "password": "wrong-password", "role": "admin"},
        {"email": admin_email, "password": admin_password, "role": "receptionist"},
        {"email": "nobody@guptagu.demo", "password": admin_password, "role": "admin"},
    ]
    bodies = []
    for payload in attempts:
        r = await client.post("/api/auth/login", json=payload)
        assert r.status_code == 401
        bodies.append(r.json())
    assert bodies[0] == bodies[1] == bodies[2] == {"detail": "Invalid credentials"}


async def test_rate_limit_after_five_failures(client: httpx.AsyncClient, app) -> None:
    await app.state.redis.flushdb()
    email, _ = SEED_LOGINS["receptionist"]
    for _ in range(5):
        r = await client.post("/api/auth/login", json={"email": email, "password": "bad", "role": "receptionist"})
        assert r.status_code == 401
    r = await client.post("/api/auth/login", json={"email": email, "password": "bad", "role": "receptionist"})
    assert r.status_code == 429
    # even the right password is refused while locked
    r = await client.post(
        "/api/auth/login", json={"email": email, "password": SEED_LOGINS["receptionist"][1], "role": "receptionist"}
    )
    assert r.status_code == 429
    await app.state.redis.flushdb()


async def test_me_returns_user_with_role_details(client: httpx.AsyncClient) -> None:
    token = await login(client, "business")
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["business_name"] == "Müller Haustechnik GmbH"

    token = await login(client, "receptionist")
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.json()["languages"] == ["de", "en"]


@pytest.mark.parametrize("header", [None, "Bearer", "Bearer not-a-jwt", "Basic abc"])
async def test_me_rejects_missing_or_malformed(client: httpx.AsyncClient, header: str | None) -> None:
    headers = {"Authorization": header} if header else {}
    r = await client.get("/api/auth/me", headers=headers)
    assert r.status_code == 401


async def test_me_rejects_expired_token(client: httpx.AsyncClient) -> None:
    token = await login(client, "admin")
    claims = jwt.decode(token, options={"verify_signature": False})
    settings = get_settings()
    past = datetime.now(UTC) - timedelta(days=2)
    # identical claims to a valid token except for the timestamps, so only expiry can cause the 401
    expired = create_access_token(
        settings,
        user_id=claims["sub"],
        role="admin",
        password_changed_at=datetime.fromtimestamp(claims["pwd_at"], UTC),
        now=past,
    )
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401


async def test_parallel_failed_logins_cannot_exceed_the_lockout(client: httpx.AsyncClient, app) -> None:
    import asyncio

    for key in await app.state.redis.keys("loginfail:*"):
        await app.state.redis.delete(key)
    email = SEED_LOGINS["receptionist"][0]
    attempts = [
        client.post("/api/auth/login", json={"email": email, "password": "wrong-pass", "role": "receptionist"})
        for _ in range(12)
    ]
    statuses = sorted(r.status_code for r in await asyncio.gather(*attempts))
    assert statuses.count(401) <= app.state.settings.login_max_failures
    assert statuses.count(429) >= 12 - app.state.settings.login_max_failures
    for key in await app.state.redis.keys("loginfail:*"):
        await app.state.redis.delete(key)
