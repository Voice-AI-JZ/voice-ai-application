from __future__ import annotations

import uuid

import httpx
import pytest

from tests.helpers import auth, login, login_as

pytestmark = pytest.mark.usefixtures("seeded")

ADMIN_ROUTES = [
    ("GET", "/api/admin/receptionists", None),
    (
        "POST",
        "/api/admin/receptionists",
        {"email": "x@guptagu.demo", "full_name": "X Y", "password": "abc12345", "languages": ["en"]},
    ),
    ("GET", "/api/admin/businesses", None),
    ("PUT", f"/api/admin/businesses/{uuid.uuid4()}/receptionists/{uuid.uuid4()}", None),
    ("DELETE", f"/api/admin/businesses/{uuid.uuid4()}/receptionists/{uuid.uuid4()}", None),
]


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
async def test_admin_routes_authorization(client: httpx.AsyncClient, method: str, path: str, body) -> None:
    r = await client.request(method, path, json=body)
    assert r.status_code == 401
    for role in ("business", "receptionist"):
        token = await login(client, role)
        r = await client.request(method, path, json=body, headers=auth(token))
        assert r.status_code == 403, (role, r.text)


async def _business_id(client: httpx.AsyncClient, admin_token: str) -> str:
    r = await client.get("/api/admin/businesses", headers=auth(admin_token))
    return next(b["id"] for b in r.json() if b["name"] == "Müller Haustechnik GmbH")


async def test_create_receptionist_unassigned_and_can_log_in(client: httpx.AsyncClient) -> None:
    admin = await login(client, "admin")
    email = f"claire.{uuid.uuid4().hex[:6]}@guptagu.demo"
    r = await client.post(
        "/api/admin/receptionists",
        json={"email": email, "full_name": "Claire Dubois", "password": "Bonjour2026", "languages": ["fr", "en"]},
        headers=auth(admin),
    )
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["languages"] == ["fr", "en"]
    assert created["assigned_businesses"] == []

    listed = (await client.get("/api/admin/receptionists", headers=auth(admin))).json()
    assert any(x["email"] == email and x["assigned_businesses"] == [] for x in listed)

    token = await login_as(client, email, "Bonjour2026", "receptionist")
    me = (await client.get("/api/auth/me", headers=auth(token))).json()
    assert me["languages"] == ["fr", "en"]


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"email": "anna.schmidt@guptagu.demo", "full_name": "Dup", "password": "abc12345", "languages": ["de"]}, 409),
        ({"email": "new1@guptagu.demo", "full_name": "No Lang", "password": "abc12345", "languages": []}, 422),
        ({"email": "new2@guptagu.demo", "full_name": "Bad Lang", "password": "abc12345", "languages": ["xx"]}, 422),
        ({"email": "new3@guptagu.demo", "full_name": "Weak", "password": "short", "languages": ["en"]}, 422),
        ({"email": "new4@guptagu.demo", "full_name": "Letters", "password": "onlyletters", "languages": ["en"]}, 422),
        ({"email": "not-an-email", "full_name": "Bad Email", "password": "abc12345", "languages": ["en"]}, 422),
    ],
)
async def test_create_receptionist_validation(client: httpx.AsyncClient, payload: dict, status: int) -> None:
    admin = await login(client, "admin")
    r = await client.post("/api/admin/receptionists", json=payload, headers=auth(admin))
    assert r.status_code == status, r.text


async def test_assign_and_unassign_are_idempotent(client: httpx.AsyncClient) -> None:
    admin = await login(client, "admin")
    business_id = await _business_id(client, admin)
    receptionists = (await client.get("/api/admin/receptionists", headers=auth(admin))).json()
    sofia = next(r for r in receptionists if r["email"] == "sofia.garcia@guptagu.demo")
    path = f"/api/admin/businesses/{business_id}/receptionists/{sofia['id']}"

    for _ in range(2):
        assert (await client.put(path, headers=auth(admin))).status_code == 200
    businesses = (await client.get("/api/admin/businesses", headers=auth(admin))).json()
    mueller = next(b for b in businesses if b["id"] == business_id)
    assert [r["full_name"] for r in mueller["receptionists"]].count("Sofia García") == 1

    for _ in range(2):
        assert (await client.delete(path, headers=auth(admin))).status_code == 204
    receptionists = (await client.get("/api/admin/receptionists", headers=auth(admin))).json()
    sofia = next(r for r in receptionists if r["email"] == "sofia.garcia@guptagu.demo")
    assert sofia["assigned_businesses"] == []


async def test_assign_unknown_ids_404(client: httpx.AsyncClient) -> None:
    admin = await login(client, "admin")
    business_id = await _business_id(client, admin)
    me = (await client.get("/api/auth/me", headers=auth(admin))).json()
    # unknown receptionist, unknown business, and a non-receptionist user id
    for path in (
        f"/api/admin/businesses/{business_id}/receptionists/{uuid.uuid4()}",
        f"/api/admin/businesses/{uuid.uuid4()}/receptionists/{me['id']}",
        f"/api/admin/businesses/{business_id}/receptionists/{me['id']}",
    ):
        assert (await client.put(path, headers=auth(admin))).status_code == 404


async def test_businesses_listing_shows_languages_and_receptionists(client: httpx.AsyncClient) -> None:
    admin = await login(client, "admin")
    businesses = (await client.get("/api/admin/businesses", headers=auth(admin))).json()
    mueller = next(b for b in businesses if b["name"] == "Müller Haustechnik GmbH")
    assert mueller["customer_languages"] == ["de", "en", "hi", "es"]
    names = {r["full_name"] for r in mueller["receptionists"]}
    assert {"Anna Schmidt", "Ravi Kumar", "Lukas Weber"} <= names
    assert len(mueller["phone_numbers"]) >= 1


async def test_receptionist_password_change_round_trip(client: httpx.AsyncClient) -> None:
    admin = await login(client, "admin")
    email = f"pw.{uuid.uuid4().hex[:6]}@guptagu.demo"
    await client.post(
        "/api/admin/receptionists",
        json={"email": email, "full_name": "Pass Word", "password": "OldPass123", "languages": ["en"]},
        headers=auth(admin),
    )
    token = await login_as(client, email, "OldPass123", "receptionist")

    r = await client.post(
        "/api/me/password", json={"current_password": "wrong", "new_password": "NewPass456"}, headers=auth(token)
    )
    assert r.status_code == 400
    r = await client.post(
        "/api/me/password", json={"current_password": "OldPass123", "new_password": "weak"}, headers=auth(token)
    )
    assert r.status_code == 422
    r = await client.post(
        "/api/me/password",
        json={"current_password": "OldPass123", "new_password": "NewPass456"},
        headers=auth(token),
    )
    assert r.status_code == 204

    assert (await client.get("/api/auth/me", headers=auth(token))).status_code == 401  # old token revoked
    r = await client.post("/api/auth/login", json={"email": email, "password": "OldPass123", "role": "receptionist"})
    assert r.status_code == 401
    await login_as(client, email, "NewPass456", "receptionist")


async def test_password_change_only_for_receptionists(client: httpx.AsyncClient) -> None:
    for role in ("admin", "business"):
        token = await login(client, role)
        r = await client.post(
            "/api/me/password", json={"current_password": "x", "new_password": "NewPass456"}, headers=auth(token)
        )
        assert r.status_code == 403
