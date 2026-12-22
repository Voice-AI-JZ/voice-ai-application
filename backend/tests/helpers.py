from __future__ import annotations

import httpx

from app.scripts.seed import ADMIN, BUSINESS_OWNER, RECEPTIONIST_PASSWORD

SEED_LOGINS: dict[str, tuple[str, str]] = {
    "admin": (ADMIN["email"], ADMIN["password"]),
    "business": (BUSINESS_OWNER["email"], BUSINESS_OWNER["password"]),
    "receptionist": ("anna.schmidt@guptagu.demo", RECEPTIONIST_PASSWORD),
}

RECEPTIONIST_EMAILS = {
    "anna": "anna.schmidt@guptagu.demo",
    "ravi": "ravi.kumar@guptagu.demo",
    "lukas": "lukas.weber@guptagu.demo",
    "sofia": "sofia.garcia@guptagu.demo",
}


async def login_as(client: httpx.AsyncClient, email: str, password: str, role: str) -> str:
    response = await client.post("/api/auth/login", json={"email": email, "password": password, "role": role})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


async def login(client: httpx.AsyncClient, role: str) -> str:
    email, password = SEED_LOGINS[role]
    return await login_as(client, email, password, role)


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
