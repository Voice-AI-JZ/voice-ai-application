from __future__ import annotations

import json
import uuid

import httpx
import jwt
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.calls import Call, CallEvent
from app.realtime.channels import call_key
from tests.factories import sync_engine
from tests.helpers import auth, login

pytestmark = pytest.mark.usefixtures("seeded")

CUSTOMER = "+494066969101"
BUSINESS_NUMBER = "+493023125100"


class FakeRoomService:
    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.participants: dict[str, set[str]] = {}

    async def participant_identities(self, room_name: str) -> set[str]:
        return self.participants.get(room_name, set())

    async def delete_room(self, room_name: str) -> None:
        self.deleted.append(room_name)


@pytest.fixture
def rooms(app) -> FakeRoomService:
    fake = FakeRoomService()
    original = app.state.room_service
    app.state.room_service = fake
    yield fake
    app.state.room_service = original


@pytest.fixture(autouse=True)
async def _reset_rate_limit(app):
    for key in await app.state.redis.keys("ratelimit:callstart:*"):
        await app.state.redis.delete(key)


async def _start(client: httpx.AsyncClient, customer: str = CUSTOMER, business: str = BUSINESS_NUMBER):
    return await client.post(
        "/api/calls/start", json={"customerPhoneNumber": customer, "businessPhoneNumber": business}
    )


async def test_lines_cover_every_registered_number(client: httpx.AsyncClient) -> None:
    lines = (await client.get("/api/simulation/lines")).json()
    numbers = {line["businessPhoneNumber"] for line in lines}
    assert {"+493023125100", "+493023125101"} <= numbers
    for number in ("+493023125100", "+493023125101"):
        assert sum(1 for line in lines if line["businessPhoneNumber"] == number) == 4  # one per dummy caller
    assert all(line["businessName"] for line in lines)

    owner = await login(client, "business")
    added = await client.post(
        "/api/business/phone-numbers", json={"e164": "+49 69 90009 777", "label": "Promo"}, headers=auth(owner)
    )
    assert added.status_code == 201
    lines = (await client.get("/api/simulation/lines")).json()
    assert sum(1 for line in lines if line["businessPhoneNumber"] == "+496990009777") == 4
    await client.delete(f"/api/business/phone-numbers/{added.json()['id']}", headers=auth(owner))
    lines = (await client.get("/api/simulation/lines")).json()
    assert not any(line["businessPhoneNumber"] == "+496990009777" for line in lines)


async def test_unregistered_number_is_not_in_service(client: httpx.AsyncClient) -> None:
    r = await _start(client, business="+49 30 9999 9999")
    assert r.status_code == 404
    assert r.json()["detail"] == "This number is not in service"
    assert (await _start(client, customer="12")).status_code == 422


async def test_start_returns_scoped_livekit_token_with_agent_dispatch(
    client: httpx.AsyncClient, app, telemetry
) -> None:
    r = await _start(client, business="+49 30 23125 100")  # spaces are normalised
    assert r.status_code == 201, r.text
    body = r.json()
    call_id = body["callId"]
    assert body["roomName"] == f"call-{call_id}"
    assert body["serverUrl"] == get_settings().livekit_url
    assert body["businessName"] == "Müller Haustechnik GmbH"

    claims = jwt.decode(
        body["participantToken"],
        get_settings().secret("livekit_api_secret"),
        algorithms=["HS256"],
        options={"verify_aud": False},
    )
    assert claims["sub"] == f"customer-{call_id}"
    assert claims["video"]["room"] == f"call-{call_id}"
    assert claims["video"]["roomJoin"] is True
    agents = claims["roomConfig"]["agents"]
    assert agents[0]["agentName"] == get_settings().agent_name
    metadata = json.loads(agents[0]["metadata"])
    assert metadata["call_id"] == call_id
    # AC-T5: the dispatch metadata carries the call.start trace context; the voice job links its trace to it.
    [span] = telemetry.finished_spans("call.start", call_id=call_id)
    version, trace_id, span_id, _flags = metadata["trace"]["traceparent"].split("-")
    assert (version, trace_id, span_id) == ("00", f"{span.context.trace_id:032x}", f"{span.context.span_id:016x}")
    assert span.attributes["business_id"] and span.attributes["livekit.room"] == f"call-{call_id}"
    assert span.parent is not None  # child of the FastAPI server span for POST /api/calls/start

    live = await app.state.redis.hgetall(call_key(call_id))
    assert live["state"] == "initiated"
    assert live["room_name"] == f"call-{call_id}"
    assert 0 < await app.state.redis.ttl(call_key(call_id)) <= 6 * 3600

    engine = sync_engine()
    with Session(engine) as session:
        call = session.get(Call, uuid.UUID(call_id))
        events = session.scalars(sa.select(CallEvent.type).where(CallEvent.call_id == call.id)).all()
    engine.dispose()
    assert call.status == "initiated"
    assert call.business_phone_number == "+493023125100"
    assert call.customer_phone_number == CUSTOMER
    assert call.customer_token_hash != body["customerAccessToken"]  # only the hash is stored
    assert events == ["started"]


async def test_status_and_hangup_require_the_call_token(client: httpx.AsyncClient, app, rooms) -> None:
    body = (await _start(client)).json()
    call_id, token = body["callId"], body["customerAccessToken"]

    assert (await client.get(f"/api/calls/{call_id}/status")).status_code == 403
    status = await client.get(f"/api/calls/{call_id}/status", headers={"X-Call-Token": token})
    assert status.json() == {"state": "initiated", "receptionist_name": None, "end_reason": None}

    assert (await client.post(f"/api/calls/{call_id}/hangup", headers={"X-Call-Token": "wrong"})).status_code == 403
    first = await client.post(f"/api/calls/{call_id}/hangup", headers={"X-Call-Token": token})
    assert first.status_code == 200 and first.json()["already_ended"] is False
    second = await client.post(f"/api/calls/{call_id}/hangup", headers={"X-Call-Token": token})
    assert second.status_code == 200 and second.json()["already_ended"] is True  # idempotent
    assert rooms.deleted == [f"call-{call_id}"]  # deleted once

    assert await app.state.redis.hget(call_key(call_id), "state") == "ended"
    engine = sync_engine()
    with Session(engine) as session:
        call = session.get(Call, uuid.UUID(call_id))
    engine.dispose()
    assert call.status == "ended"
    assert call.end_reason == "customer_hangup"
    assert call.ended_at is not None


async def test_call_start_is_rate_limited(client: httpx.AsyncClient) -> None:
    codes = [(await _start(client)).status_code for _ in range(11)]
    assert codes[:10] == [201] * 10
    assert codes[10] == 429
