from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.scheduling import AppointmentSlot, Booking
from tests.factories import berlin_day, create_business, create_receptionist, seeded_business_id, sync_engine
from tests.helpers import RECEPTIONIST_EMAILS, auth, login, login_as

pytestmark = pytest.mark.usefixtures("seeded")

CUSTOMER = {
    "customer_name": "Max Mustermann",
    "customer_email": "max@example.com",
    "customer_phone": "+49 151 1234 5678",
}


async def _owner_slot(client: httpx.AsyncClient, offset: int, start: str, end: str) -> dict:
    owner = await login(client, "business")
    r = await client.post(
        "/api/business/slots",
        json={"date": berlin_day(offset).isoformat(), "start_time": start, "end_time": end},
        headers=auth(owner),
    )
    assert r.status_code == 201, r.text
    return r.json()


async def test_lists_only_assigned_businesses(client: httpx.AsyncClient) -> None:
    anna = await login(client, "receptionist")
    businesses = (await client.get("/api/receptionist/businesses", headers=auth(anna))).json()
    assert [b["name"] for b in businesses] == ["Müller Haustechnik GmbH"]

    newcomer = create_receptionist(["fr"])  # unassigned
    token = await login_as(client, newcomer["email"], newcomer["password"], "receptionist")
    assert (await client.get("/api/receptionist/businesses", headers=auth(token))).json() == []


async def test_unassigned_business_forbidden(client: httpx.AsyncClient) -> None:
    other = create_business()
    anna = await login(client, "receptionist")
    base = f"/api/receptionist/businesses/{other['business_id']}"
    for method, path in [
        ("GET", base),
        ("GET", f"{base}/slots"),
        ("POST", f"{base}/slots/00000000-0000-0000-0000-000000000000/booking"),
        ("DELETE", f"{base}/slots/00000000-0000-0000-0000-000000000000/booking"),
    ]:
        r = await client.request(method, path, json=CUSTOMER if method == "POST" else None, headers=auth(anna))
        assert r.status_code == 403, (method, path, r.text)


async def test_book_visible_to_owner_then_unbook_and_rebook(client: httpx.AsyncClient) -> None:
    slot = await _owner_slot(client, 14, "09:00", "09:30")
    business_id = seeded_business_id()
    anna = await login(client, "receptionist")
    path = f"/api/receptionist/businesses/{business_id}/slots/{slot['id']}/booking"

    r = await client.post(path, json=CUSTOMER, headers=auth(anna))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "booked"
    assert body["booking"]["customer_phone"] == "+4915112345678"
    assert body["booking"]["booked_by"] == "receptionist"
    assert body["booking"]["booked_by_name"] == "Anna Schmidt"

    owner = await login(client, "business")
    owner_view = next(
        s for s in (await client.get("/api/business/slots", headers=auth(owner))).json() if s["id"] == slot["id"]
    )
    assert owner_view["status"] == "booked"
    assert owner_view["booking"]["customer_name"] == "Max Mustermann"

    assert (await client.post(path, json=CUSTOMER, headers=auth(anna))).status_code == 409  # double booking

    assert (await client.delete(path, headers=auth(anna))).status_code == 204
    slots = (await client.get(f"/api/receptionist/businesses/{business_id}/slots", headers=auth(anna))).json()
    assert next(s for s in slots if s["id"] == slot["id"])["status"] == "available"

    ravi = await login_as(client, RECEPTIONIST_EMAILS["ravi"], "Reception@123", "receptionist")
    assert (await client.post(path, json={**CUSTOMER, "customer_name": "Priya"}, headers=auth(ravi))).status_code == 201

    engine = sync_engine()
    with Session(engine) as session:
        statuses = session.scalars(sa.select(Booking.status).where(Booking.slot_id == slot["id"])).all()
    engine.dispose()
    assert sorted(s.value for s in statuses) == ["booked", "cancelled"]


async def test_concurrent_booking_exactly_one_wins(client: httpx.AsyncClient) -> None:
    slot = await _owner_slot(client, 15, "10:00", "10:30")
    business_id = seeded_business_id()
    anna = await login(client, "receptionist")
    path = f"/api/receptionist/businesses/{business_id}/slots/{slot['id']}/booking"

    responses = await asyncio.gather(
        *[client.post(path, json={**CUSTOMER, "customer_name": f"Caller {i}"}, headers=auth(anna)) for i in range(10)]
    )
    codes = sorted(r.status_code for r in responses)
    assert codes.count(201) == 1, codes
    assert codes.count(409) == 9, codes


@pytest.mark.parametrize(
    "payload",
    [
        {**CUSTOMER, "customer_name": "A"},
        {**CUSTOMER, "customer_email": "not-an-email"},
        {**CUSTOMER, "customer_phone": "12"},
        {**CUSTOMER, "notes": "x" * 501},
    ],
)
async def test_invalid_customer_details(client: httpx.AsyncClient, payload: dict) -> None:
    slot = await _owner_slot(client, 16, "08:00", "08:30")
    anna = await login(client, "receptionist")
    path = f"/api/receptionist/businesses/{seeded_business_id()}/slots/{slot['id']}/booking"
    r = await client.post(path, json=payload, headers=auth(anna))
    assert r.status_code == 422, r.text
    # cleanup so parametrized runs can reuse the same time window
    owner = await login(client, "business")
    await client.delete(f"/api/business/slots/{slot['id']}", headers=auth(owner))


async def test_past_slot_cannot_be_booked(client: httpx.AsyncClient) -> None:
    business_id = seeded_business_id()
    now = datetime.now(UTC)
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        slot = AppointmentSlot(
            business_id=uuid.UUID(business_id), start_at=now - timedelta(hours=3), end_at=now - timedelta(hours=2)
        )
        session.add(slot)
        session.flush()
        slot_id = slot.id
    engine.dispose()
    anna = await login(client, "receptionist")
    r = await client.post(
        f"/api/receptionist/businesses/{business_id}/slots/{slot_id}/booking", json=CUSTOMER, headers=auth(anna)
    )
    assert r.status_code == 409
    assert "past" in r.json()["detail"]


async def test_unbook_without_booking_404(client: httpx.AsyncClient) -> None:
    slot = await _owner_slot(client, 17, "11:00", "11:30")
    anna = await login(client, "receptionist")
    r = await client.delete(
        f"/api/receptionist/businesses/{seeded_business_id()}/slots/{slot['id']}/booking", headers=auth(anna)
    )
    assert r.status_code == 404
