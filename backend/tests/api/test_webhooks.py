"""LiveKit webhook handling: signature verification, de-duplication and participant-departure policies."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid

import pytest
from livekit import api

from app.realtime.channels import busy_key, call_key
from app.services.handoff import DEADLINES_KEY
from tests.integration.handoff_support import INTERNAL, new_call, online, request

pytestmark = pytest.mark.usefixtures("seeded")


def signed(settings, body: dict, *, secret: str | None = None) -> tuple[str, dict[str, str]]:
    raw = json.dumps(body)
    digest = base64.b64encode(hashlib.sha256(raw.encode()).digest()).decode()
    token = (
        api.AccessToken(settings.secret("livekit_api_key"), secret or settings.secret("livekit_api_secret"))
        .with_sha256(digest)
        .to_jwt()
    )
    return raw, {"Authorization": token, "Content-Type": "application/webhook+json"}


def event(
    kind: str,
    call_id: str,
    identity: str | None = None,
    *,
    participant_kind: str = "STANDARD",
    event_id: str | None = None,
    room: str | None = None,
) -> dict:
    body = {"event": kind, "id": event_id or uuid.uuid4().hex, "room": {"name": room or f"call-{call_id}"}}
    if identity:
        body["participant"] = {"identity": identity, "kind": participant_kind}
    return body


async def post(env, body: dict, **kwargs):
    raw, headers = signed(env["app"].state.settings, body, **kwargs)
    return await env["client"].post("/webhooks/livekit", content=raw, headers=headers)


async def accepted_call(env, name: str = "ravi") -> tuple[str, str, str, str]:
    """A call handed to `name` who has accepted and joined (state human_active)."""
    await online(env, name)
    vs = uuid.uuid4().hex
    call_id = await new_call(env, vs)
    rid, token = env["ids"][name]
    offer = await request(env, call_id, "hi")
    await env["client"].post(
        f"/api/calls/{call_id}/accept",
        json={"handoff_id": offer["handoff_id"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    await post(env, event("participant_joined", call_id, f"receptionist-{rid}"))
    r = await env["client"].post(
        f"/api/calls/{call_id}/receptionist-ready",
        json={"handoff_id": offer["handoff_id"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.json() == {"state": "human_connecting"}, r.text
    r = await env["client"].post(
        f"/internal/calls/{call_id}/ai-stopped",
        json={"voice_session_id": vs, "handoff_id": offer["handoff_id"]},
        headers=INTERNAL,
    )
    assert r.status_code == 200
    return call_id, rid, offer["handoff_id"], vs


async def state(env, call_id: str) -> str | None:
    return await env["redis"].hget(call_key(call_id), "state")


async def test_rejects_bad_signature_and_body_tampering(env) -> None:
    call_id = await new_call(env, uuid.uuid4().hex)
    body = event("participant_left", call_id, f"customer-{call_id}")
    assert (await post(env, body, secret="not-the-secret")).status_code == 401
    raw, headers = signed(env["app"].state.settings, body)
    tampered = raw.replace("participant_left", "room_finished")
    assert (await env["client"].post("/webhooks/livekit", content=tampered, headers=headers)).status_code == 401
    assert (await env["client"].post("/webhooks/livekit", content=raw)).status_code == 401
    assert await state(env, call_id) == "ai_active"


async def test_customer_leaving_ends_the_call_once(env) -> None:
    call_id = await new_call(env, uuid.uuid4().hex)
    body = event("participant_left", call_id, f"customer-{call_id}", event_id=f"evt-{uuid.uuid4().hex}")
    first = await post(env, body)
    assert first.json() == {"handled": True, "result": "ended: customer_disconnected"}
    assert await state(env, call_id) == "ended"
    assert (await post(env, body)).json() == {"handled": False, "result": "duplicate"}
    again = await post(env, event("participant_left", call_id, f"customer-{call_id}"))
    assert again.json()["result"] == "noop: already ended"
    assert env["rooms"].deleted.count(f"call-{call_id}") == 1


async def test_room_finished_and_unrelated_rooms(env) -> None:
    call_id = await new_call(env, uuid.uuid4().hex)
    assert (await post(env, event("room_finished", call_id))).json()["result"] == "ended: room_closed"
    assert await state(env, call_id) == "ended"
    other = await post(env, event("room_finished", call_id, room="playground"))
    assert other.json()["result"] == "ignored: not a call room"
    unknown = await post(env, event("room_finished", str(uuid.uuid4())))
    assert unknown.json()["result"] == "ignored: unknown call"
    egress = await post(env, event("participant_left", call_id, "EG_123", participant_kind="EGRESS"))
    assert egress.json()["result"] == "ignored: unknown participant"
    assert (await post(env, event("track_published", call_id))).json() == {
        "handled": False,
        "result": "ignored: event type",
    }


async def test_receptionist_drop_ends_call_after_grace_unless_they_return(env, monkeypatch) -> None:
    monkeypatch.setattr(env["app"].state.settings, "participant_rejoin_grace_s", 1)
    # Case 1: the receptionist reloads the page and is back within the grace period → nothing happens.
    call_id, rid, handoff_id, _ = await accepted_call(env)
    assert await state(env, call_id) == "human_active"
    left = await post(env, event("participant_left", call_id, f"receptionist-{rid}"))
    assert left.json()["result"] == "scheduled: receptionist left"
    assert f"rejoin-receptionist|{call_id}|{handoff_id}" in await env["redis"].zrange(DEADLINES_KEY, 0, -1)
    await post(env, event("participant_joined", call_id, f"receptionist-{rid}"))
    await asyncio.sleep(2.5)
    assert await state(env, call_id) == "human_active"
    assert await env["redis"].zcard(DEADLINES_KEY) == 0

    # Case 2: they do not come back → the call ends and the receptionist is released.
    await post(env, event("participant_left", call_id, f"receptionist-{rid}"))
    await asyncio.sleep(2.5)
    assert await state(env, call_id) == "ended"
    assert await env["redis"].hget(call_key(call_id), "end_reason") == "receptionist_disconnected"
    assert not await env["redis"].exists(busy_key(rid))


async def test_agent_leaving_while_handing_over_opens_the_line(env) -> None:
    await online(env, "ravi")
    vs = uuid.uuid4().hex
    call_id = await new_call(env, vs)
    rid, token = env["ids"]["ravi"]
    offer = await request(env, call_id, "hi")
    await env["client"].post(
        f"/api/calls/{call_id}/accept",
        json={"handoff_id": offer["handoff_id"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    await post(env, event("participant_joined", call_id, f"receptionist-{rid}"))
    await env["client"].post(
        f"/api/calls/{call_id}/receptionist-ready",
        json={"handoff_id": offer["handoff_id"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert await state(env, call_id) == "human_connecting"
    # The AI job died before confirming ai-stopped; its participant leaves the room.
    r = await post(env, event("participant_left", call_id, "agent-AJ_1", participant_kind="AGENT"))
    assert r.json()["result"] == "scheduled: agent left"
    assert await state(env, call_id) == "human_active"
    # The expected departure after a completed handoff changes nothing.
    r = await post(env, event("participant_left", call_id, "agent-AJ_1", participant_kind="AGENT"))
    assert await state(env, call_id) == "human_active"


async def test_agent_crash_during_ai_phase_ends_call_after_grace(env, monkeypatch) -> None:
    monkeypatch.setattr(env["app"].state.settings, "participant_rejoin_grace_s", 1)
    call_id = await new_call(env, uuid.uuid4().hex)
    await post(env, event("participant_joined", call_id, "agent-AJ_2", participant_kind="AGENT"))
    assert await env["redis"].hget(call_key(call_id), "agent_in_room") == "agent-AJ_2"
    await post(env, event("participant_left", call_id, "agent-AJ_2", participant_kind="AGENT"))
    assert await env["redis"].hget(call_key(call_id), "agent_in_room") is None
    await asyncio.sleep(2.5)
    assert await state(env, call_id) == "ended"
    assert await env["redis"].hget(call_key(call_id), "end_reason") == "agent_disconnected"


async def test_receptionist_join_recorded_in_hash_skips_livekit_lookup(env) -> None:
    await online(env, "ravi")
    call_id = await new_call(env, uuid.uuid4().hex)
    rid, token = env["ids"]["ravi"]
    offer = await request(env, call_id, "hi")
    await env["client"].post(
        f"/api/calls/{call_id}/accept",
        json={"handoff_id": offer["handoff_id"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    not_yet = await env["client"].post(
        f"/api/calls/{call_id}/receptionist-ready",
        json={"handoff_id": offer["handoff_id"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert not_yet.status_code == 409  # FakeRooms lists nobody and no webhook arrived
    await post(env, event("participant_joined", call_id, f"receptionist-{rid}"))
    ready = await env["client"].post(
        f"/api/calls/{call_id}/receptionist-ready",
        json={"handoff_id": offer["handoff_id"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ready.json() == {"state": "human_connecting"}
