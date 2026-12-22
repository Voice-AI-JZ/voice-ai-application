from __future__ import annotations

import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.calls import Call, CallTranscriptEntry
from app.models.scheduling import Booking
from app.realtime.channels import call_key
from tests.factories import berlin_day, sync_engine
from tests.helpers import auth, login

pytestmark = pytest.mark.usefixtures("seeded")
INTERNAL = {"X-Internal-Token": "test-internal-token"}


class NoopRooms:
    async def participant_identities(self, room_name: str) -> set[str]:
        return set()

    async def delete_room(self, room_name: str) -> None:
        pass


@pytest.fixture
async def call_id(client: httpx.AsyncClient, app) -> str:
    app.state.room_service = NoopRooms()
    for key in await app.state.redis.keys("ratelimit:callstart:*"):
        await app.state.redis.delete(key)
    r = await client.post(
        "/api/calls/start", json={"customerPhoneNumber": "+494066969102", "businessPhoneNumber": "+493023125100"}
    )
    return r.json()["callId"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "worker-ready"),
        ("GET", "context"),
        ("POST", "transcript"),
        ("PATCH", "customer"),
        ("GET", "slots/next"),
        ("POST", "bookings"),
        ("POST", "request-handoff"),
        ("POST", "ai-stopped"),
        ("POST", "end"),
    ],
)
async def test_internal_endpoints_require_token(client: httpx.AsyncClient, method: str, path: str) -> None:
    url = f"/internal/calls/{uuid.uuid4()}/{path}"
    assert (await client.request(method, url, json={})).status_code == 401
    assert (await client.request(method, url, json={}, headers={"X-Internal-Token": "wrong"})).status_code == 401


async def test_worker_ready_registers_session(client: httpx.AsyncClient, app, call_id: str) -> None:
    r = await client.post(
        f"/internal/calls/{call_id}/worker-ready", json={"voice_session_id": "vs-123456789"}, headers=INTERNAL
    )
    assert r.status_code == 200
    live = await app.state.redis.hgetall(call_key(call_id))
    assert live["voice_session_id"] == "vs-123456789" and live["state"] == "ai_active"
    engine = sync_engine()
    with Session(engine) as session:
        call = session.get(Call, uuid.UUID(call_id))
    engine.dispose()
    assert call.status == "ai_active" and call.ai_connected_at is not None


async def test_context_contains_business_facts(client: httpx.AsyncClient, call_id: str) -> None:
    ctx = (await client.get(f"/internal/calls/{call_id}/context", headers=INTERNAL)).json()
    assert ctx["business"]["name"] == "Müller Haustechnik GmbH"
    assert "emergency" in ctx["business"]["opening_hours"].lower()
    assert ctx["caller_number"] == "+494066969102"
    assert len(ctx["today"]) == 10


async def test_transcript_is_ordered_and_idempotent(client: httpx.AsyncClient, call_id: str) -> None:
    entries = [
        (0, "agent", "Hello, thank you for calling Müller Haustechnik"),
        (1, "customer", "Hello, I need a plumber"),
        (2, "agent", "Of course, how can I help?"),
    ]
    for seq, speaker, text in entries:
        r = await client.post(
            f"/internal/calls/{call_id}/transcript",
            json={"seq": seq, "speaker": speaker, "text": text},
            headers=INTERNAL,
        )
        assert r.json() == {"stored": True}
    dup = await client.post(
        f"/internal/calls/{call_id}/transcript",
        json={"seq": 1, "speaker": "customer", "text": "Hello, I need a plumber"},
        headers=INTERNAL,
    )
    assert dup.json() == {"stored": False}
    engine = sync_engine()
    with Session(engine) as session:
        rows = session.execute(
            sa.select(CallTranscriptEntry.seq, CallTranscriptEntry.speaker)
            .where(CallTranscriptEntry.call_id == uuid.UUID(call_id))
            .order_by(CallTranscriptEntry.seq)
        ).all()
    engine.dispose()
    assert [tuple(r) for r in rows] == [(0, "agent"), (1, "customer"), (2, "agent")]


async def test_customer_details_saved_on_call(client: httpx.AsyncClient, app, call_id: str) -> None:
    r = await client.patch(
        f"/internal/calls/{call_id}/customer",
        json={
            "name": "Max Mustermann",
            "email": "max@example.com",
            "phone": "+49 151 1234567",
            "preferred_language": "de",
            "concern": "Leaking tap in the kitchen",
        },
        headers=INTERNAL,
    )
    assert r.status_code == 200
    assert set(r.json()["saved"]) == {"name", "email", "phone", "preferred_language", "concern"}
    engine = sync_engine()
    with Session(engine) as session:
        call = session.get(Call, uuid.UUID(call_id))
    engine.dispose()
    assert (call.customer_name, call.customer_email, call.customer_phone, call.preferred_language) == (
        "Max Mustermann",
        "max@example.com",
        "+491511234567",
        "de",
    )
    assert call.customer_concern == "Leaking tap in the kitchen"
    assert await app.state.redis.hget(call_key(call_id), "preferred_language") == "de"
    bad = await client.patch(f"/internal/calls/{call_id}/customer", json={"preferred_language": "xx"}, headers=INTERNAL)
    assert bad.status_code == 422


async def test_agent_booking_is_marked_ai_and_linked_to_call(client: httpx.AsyncClient, call_id: str) -> None:
    owner = await login(client, "business")
    created = await client.post(
        "/api/business/slots",
        headers=auth(owner),
        json={"date": berlin_day(1).isoformat(), "start_time": "06:00", "end_time": "06:30"},
    )
    assert created.status_code in (201, 409), created.text
    nxt = (await client.get(f"/internal/calls/{call_id}/slots/next", headers=INTERNAL)).json()
    assert nxt["date"] and nxt["slots"]
    on_day = (
        await client.get(f"/internal/calls/{call_id}/slots", params={"date": nxt["date"]}, headers=INTERNAL)
    ).json()
    assert {s["id"] for s in on_day["slots"]} == {s["id"] for s in nxt["slots"]}

    slot_id = nxt["slots"][0]["id"]
    body = {
        "slot_id": slot_id,
        "customer_name": "Max Mustermann",
        "customer_email": "max@example.com",
        "customer_phone": "+4915112345678",
    }
    r = await client.post(f"/internal/calls/{call_id}/bookings", json=body, headers=INTERNAL)
    assert r.status_code == 201, r.text
    assert r.json()["booking"]["booked_by"] == "ai"
    assert r.json()["booking"]["booked_by_name"] == "AI assistant"
    again = await client.post(f"/internal/calls/{call_id}/bookings", json=body, headers=INTERNAL)
    assert again.status_code == 409

    engine = sync_engine()
    with Session(engine) as session:
        booking = session.scalar(
            sa.select(Booking).where(Booking.slot_id == uuid.UUID(slot_id), Booking.status == "booked")
        )
    engine.dispose()
    assert booking.booked_by_type.value == "ai" and str(booking.call_id) == call_id

    owner = await login(client, "business")
    slots = (await client.get("/api/business/slots", headers=auth(owner))).json()
    assert next(s for s in slots if s["id"] == slot_id)["booking"]["booked_by"] == "ai"


async def test_end_endpoint_ends_call(client: httpx.AsyncClient, app, call_id: str) -> None:
    r = await client.post(f"/internal/calls/{call_id}/end", json={"reason": "customer_disconnected"}, headers=INTERNAL)
    assert r.json() == {"ended": True}
    assert await app.state.redis.hget(call_key(call_id), "state") == "ended"
    r = await client.post(
        f"/internal/calls/{call_id}/worker-ready", json={"voice_session_id": "vs-late-12345"}, headers=INTERNAL
    )
    assert r.status_code == 409  # a late worker cannot revive an ended call
