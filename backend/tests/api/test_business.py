from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy.orm import Session

from app.models.scheduling import BookedBy, Booking
from tests.factories import berlin_day, create_business, sync_engine
from tests.helpers import auth, login, login_as

pytestmark = pytest.mark.usefixtures("seeded")


@pytest.fixture
async def owner(client: httpx.AsyncClient) -> str:
    return await login(client, "business")


@pytest.fixture
async def other_owner(client: httpx.AsyncClient) -> dict:
    other = create_business()
    other["token"] = await login_as(client, other["email"], other["password"], "business")
    return other


async def _create(client, token, day, start, end):
    return await client.post(
        "/api/business/slots", json={"date": day.isoformat(), "start_time": start, "end_time": end}, headers=auth(token)
    )


async def test_business_routes_require_business_role(client: httpx.AsyncClient) -> None:
    for path in ("/api/business/profile", "/api/business/slots", "/api/business/phone-numbers"):
        assert (await client.get(path)).status_code == 401
        for role in ("admin", "receptionist"):
            token = await login(client, role)
            assert (await client.get(path, headers=auth(token))).status_code == 403


async def test_create_list_grouped_and_ordered(client: httpx.AsyncClient, other_owner: dict) -> None:
    token = other_owner["token"]  # fresh business so the listing is deterministic
    d1, d2 = berlin_day(3), berlin_day(4)
    for day, start, end in [(d1, "14:00", "14:30"), (d1, "09:00", "09:30"), (d2, "10:00", "11:00")]:
        r = await _create(client, token, day, start, end)
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "available"

    slots = (await client.get("/api/business/slots", headers=auth(token))).json()
    assert [(s["date"], s["start_time"], s["end_time"]) for s in slots] == [
        (d1.isoformat(), "09:00", "09:30"),
        (d1.isoformat(), "14:00", "14:30"),
        (d2.isoformat(), "10:00", "11:00"),
    ]


async def test_overlap_rejected_touching_allowed(client: httpx.AsyncClient, owner: str) -> None:
    day = berlin_day(10)
    assert (await _create(client, owner, day, "10:00", "10:30")).status_code == 201
    assert (await _create(client, owner, day, "10:30", "11:00")).status_code == 201  # touching
    r = await _create(client, owner, day, "10:15", "10:45")
    assert r.status_code == 409
    assert "overlap" in r.json()["detail"].lower()


@pytest.mark.parametrize(
    ("offset", "start", "end"),
    [
        (5, "11:00", "10:00"),
        (5, "11:00", "11:00"),
        (-1, "10:00", "11:00"),
        (5, "10:00", "10:02"),
        (5, "06:00", "23:00"),
    ],
)
async def test_slot_validation(client: httpx.AsyncClient, owner: str, offset: int, start: str, end: str) -> None:
    r = await _create(client, owner, berlin_day(offset), start, end)
    assert r.status_code == 422, r.text


async def test_delete_slot_and_isolation(client: httpx.AsyncClient, owner: str, other_owner: dict) -> None:
    created = (await _create(client, owner, berlin_day(11), "08:00", "08:30")).json()
    # another business cannot delete it
    r = await client.delete(f"/api/business/slots/{created['id']}", headers=auth(other_owner["token"]))
    assert r.status_code == 404
    r = await client.delete(f"/api/business/slots/{created['id']}", headers=auth(owner))
    assert r.status_code == 204
    slots = (await client.get("/api/business/slots", headers=auth(owner))).json()
    assert created["id"] not in {s["id"] for s in slots}


async def test_booked_slot_cannot_be_deleted(client: httpx.AsyncClient, owner: str) -> None:
    created = (await _create(client, owner, berlin_day(12), "08:00", "08:30")).json()
    business_id = (await client.get("/api/business/profile", headers=auth(owner))).json()["id"]
    # Bookings are made by receptionists (F04) or the AI (F10); insert one directly here.
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        session.add(
            Booking(
                slot_id=uuid.UUID(created["id"]),
                business_id=uuid.UUID(business_id),
                customer_name="Max Mustermann",
                customer_email="max@example.com",
                customer_phone="+4915112345678",
                booked_by_type=BookedBy.receptionist,
            )
        )
    engine.dispose()

    r = await client.delete(f"/api/business/slots/{created['id']}", headers=auth(owner))
    assert r.status_code == 409
    assert "Unbook" in r.json()["detail"]

    slots = (await client.get("/api/business/slots", headers=auth(owner))).json()
    booked = next(s for s in slots if s["id"] == created["id"])
    assert booked["status"] == "booked"
    assert booked["booking"]["customer_name"] == "Max Mustermann"
    assert booked["booking"]["customer_email"] == "max@example.com"
    assert booked["booking"]["customer_phone"] == "+4915112345678"


async def test_phone_numbers(client: httpx.AsyncClient, other_owner: dict) -> None:
    token = other_owner["token"]
    r = await client.post(
        "/api/business/phone-numbers", json={"e164": "+49 69 90009 555", "label": "Sales"}, headers=auth(token)
    )
    assert r.status_code == 201, r.text
    assert r.json()["e164"] == "+496990009555"

    dup = await client.post("/api/business/phone-numbers", json={"e164": "+496990009555"}, headers=auth(token))
    assert dup.status_code == 409
    seeded_dup = await client.post("/api/business/phone-numbers", json={"e164": "+493023125100"}, headers=auth(token))
    assert seeded_dup.status_code == 409
    bad = await client.post("/api/business/phone-numbers", json={"e164": "0301234"}, headers=auth(token))
    assert bad.status_code == 422
    # Any international number, not only German ones (the demo has UK businesses).
    uk = await client.post(
        "/api/business/phone-numbers", json={"e164": "+44 20 7946 0555", "label": "London"}, headers=auth(token)
    )
    assert uk.status_code == 201, uk.text
    assert uk.json()["e164"] == "+442079460555"
    seeded_uk = await client.post("/api/business/phone-numbers", json={"e164": "+442079460100"}, headers=auth(token))
    assert seeded_uk.status_code == 409

    numbers = (await client.get("/api/business/phone-numbers", headers=auth(token))).json()
    assert len(numbers) == 3
    for extra in numbers[1:]:
        assert (
            await client.delete(f"/api/business/phone-numbers/{extra['id']}", headers=auth(token))
        ).status_code == 204
    last = await client.delete(f"/api/business/phone-numbers/{numbers[0]['id']}", headers=auth(token))
    assert last.status_code == 409


async def test_phone_number_isolation(client: httpx.AsyncClient, owner: str, other_owner: dict) -> None:
    mine = (await client.get("/api/business/phone-numbers", headers=auth(owner))).json()
    r = await client.delete(f"/api/business/phone-numbers/{mine[0]['id']}", headers=auth(other_owner["token"]))
    assert r.status_code == 404


async def test_profile_update_persists(client: httpx.AsyncClient, other_owner: dict) -> None:
    token = other_owner["token"]
    profile = (await client.get("/api/business/profile", headers=auth(token))).json()
    update = {**profile, "opening_hours": "Mo–Fr 9–17", "customer_languages": ["de", "fr"]}
    for key in ("id", "timezone"):
        update.pop(key)
    r = await client.put("/api/business/profile", json=update, headers=auth(token))
    assert r.status_code == 200, r.text
    again = (await client.get("/api/business/profile", headers=auth(token))).json()
    assert again["opening_hours"] == "Mo–Fr 9–17"
    assert again["customer_languages"] == ["de", "fr"]
    assert again["timezone"] == "Europe/Berlin"

    bad = await client.put("/api/business/profile", json={**update, "customer_languages": ["zz"]}, headers=auth(token))
    assert bad.status_code == 422
