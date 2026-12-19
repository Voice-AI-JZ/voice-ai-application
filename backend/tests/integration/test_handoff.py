"""Handoff orchestration against real Redis + Postgres (LiveKit RoomService faked).

Receptionist presence is placed in Redis under a fake process id; the test subscribes to that process's channel
and to the voice session's channel to observe exactly what the orchestrator routes where.
"""

from __future__ import annotations

import asyncio
import time
import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.calls import Call, CallEvent
from app.realtime.channels import busy_key, call_key, presence_key
from app.workers.voice_agent.api_client import InternalApi
from app.workers.voice_agent.control import ControlCallbacks, run_call_control
from tests.factories import seeded_business_id, sync_engine
from tests.helpers import auth, login
from tests.integration.handoff_support import INTERNAL, Capture, name_of, new_call, online, request

pytestmark = pytest.mark.usefixtures("seeded")


async def test_eligibility_language_assignment_presence_busy(env) -> None:
    await online(env, "anna", "ravi", "lukas", "sofia")
    vs = uuid.uuid4().hex
    async with Capture(env["redis"], vs) as cap:
        hindi = await request(env, await new_call(env, vs), "hi")
        assert hindi["status"] == "offered" and name_of(env, hindi["receptionist_id"]) == "ravi"
        offer = (await cap.wait_for(lambda: cap.api_payloads("handoff.offered")))[0]
        assert offer["business_name"] == "Müller Haustechnik GmbH"
        assert offer["preferred_language"] == "hi"
        assert offer["customer_concern"] == "Needs a quote for a new boiler"

    german = await request(env, await new_call(env, uuid.uuid4().hex), "de")
    assert name_of(env, german["receptionist_id"]) in ("anna", "lukas")

    spanish = await request(env, await new_call(env, uuid.uuid4().hex), "es")  # Sofia speaks it but is unassigned
    assert spanish == {"status": "no_receptionist_available", "reason": "no_language_match"}

    # Both German speakers unavailable (one busy, one offline) → language matches but nobody online
    for key in await env["redis"].keys("busy:*"):
        await env["redis"].delete(key)
    await env["redis"].set(busy_key(env["ids"]["anna"][0]), "other-call:x")
    await env["redis"].delete(presence_key(env["ids"]["lukas"][0]))
    german2 = await request(env, await new_call(env, uuid.uuid4().hex), "de")
    assert german2 == {"status": "no_receptionist_available", "reason": "none_online_for_language"}

    # After the admin assigns Sofia, Spanish callers reach her
    admin = await login(env["client"], "admin")
    path = f"/api/admin/businesses/{seeded_business_id()}/receptionists/{env['ids']['sofia'][0]}"
    await env["client"].put(path, headers=auth(admin))
    try:
        spanish2 = await request(env, await new_call(env, uuid.uuid4().hex), "es")
        assert spanish2["status"] == "offered" and name_of(env, spanish2["receptionist_id"]) == "sofia"
    finally:
        await env["client"].delete(path, headers=auth(admin))


async def test_atomic_claims_under_concurrency(env) -> None:
    await online(env, "ravi")
    call_a, call_b = await new_call(env, uuid.uuid4().hex), await new_call(env, uuid.uuid4().hex)
    results = await asyncio.gather(request(env, call_a, "hi"), request(env, call_b, "hi"))
    statuses = sorted(r["status"] for r in results)
    assert statuses == ["no_receptionist_available", "offered"]  # one receptionist never gets two calls

    for key in await env["redis"].keys("busy:*"):
        await env["redis"].delete(key)
    await online(env, "anna", "lukas")
    call_c = await new_call(env, uuid.uuid4().hex)
    results = await asyncio.gather(*(request(env, call_c, "de") for _ in range(5)))
    assert sum(r["status"] == "offered" for r in results) == 1  # one call is never offered twice
    assert len(await env["redis"].keys("busy:*")) == 1


async def test_decline_then_next_then_failed_notice(env) -> None:
    await online(env, "anna", "lukas")
    vs = uuid.uuid4().hex
    call_id = await new_call(env, vs)
    async with Capture(env["redis"], vs) as cap:
        first = await request(env, call_id, "de")
        first_name = name_of(env, first["receptionist_id"])
        r = await env["client"].post(
            f"/api/calls/{call_id}/decline",
            json={"handoff_id": first["handoff_id"]},
            headers=auth(env["ids"][first_name][1]),
        )
        assert r.json() == {"declined": True}
        offers = await cap.wait_for(
            lambda: len(cap.api_payloads("handoff.offered")) == 2 and cap.api_payloads("handoff.offered")
        )
        second_id = (await env["redis"].hgetall(call_key(call_id)))["receptionist_id"]
        assert name_of(env, second_id) != first_name
        assert not await env["redis"].exists(busy_key(first["receptionist_id"]))  # first one released
        assert cap.api_payloads("handoff.cancelled")[0]["reason"] == "declined"

        second_name = name_of(env, second_id)
        await env["client"].post(
            f"/api/calls/{call_id}/decline",
            json={"handoff_id": offers[1]["handoff_id"]},
            headers=auth(env["ids"][second_name][1]),
        )
        failed = await cap.wait_for(lambda: cap.voice_events("handoff.failed"))
        assert failed[0]["call_id"] == call_id
    live = await env["redis"].hgetall(call_key(call_id))
    assert live["state"] == "ai_active" and "receptionist_id" not in live
    assert await env["redis"].keys("busy:*") == []


async def test_offer_timeout_moves_to_next_receptionist(env, monkeypatch) -> None:
    monkeypatch.setattr(env["app"].state.settings, "handoff_offer_timeout_s", 1)
    await online(env, "anna", "lukas")
    vs = uuid.uuid4().hex
    call_id = await new_call(env, vs)
    async with Capture(env["redis"], vs) as cap:
        first = await request(env, call_id, "de")
        # nobody answers: the per-process sweeper expires the offer and offers the call to the other German speaker
        await cap.wait_for(lambda: len(cap.api_payloads("handoff.offered")) >= 2, timeout=6)
        assert cap.api_payloads("handoff.cancelled")[0]["reason"] == "timeout"
        live = await env["redis"].hgetall(call_key(call_id))
        assert live["receptionist_id"] != first["receptionist_id"]
        await cap.wait_for(lambda: cap.voice_events("handoff.failed"), timeout=6)  # second one also times out


async def test_full_acknowledged_handoff_and_completion(env) -> None:
    await online(env, "ravi")
    vs = uuid.uuid4().hex
    call_id = await new_call(env, vs)
    rid, token = env["ids"]["ravi"]
    client = env["client"]
    async with Capture(env["redis"], vs) as cap:
        offer = await request(env, call_id, "hi")
        handoff_id = offer["handoff_id"]

        assert (
            await client.post(f"/api/calls/{call_id}/accept", json={"handoff_id": "wrong"}, headers=auth(token))
        ).status_code == 409
        other = env["ids"]["anna"][1]
        assert (
            await client.post(f"/api/calls/{call_id}/accept", json={"handoff_id": handoff_id}, headers=auth(other))
        ).status_code == 409
        accepted = await client.post(
            f"/api/calls/{call_id}/accept", json={"handoff_id": handoff_id}, headers=auth(token)
        )
        assert accepted.status_code == 200
        body = accepted.json()
        assert body["roomName"] == f"call-{call_id}" and body["participantToken"]
        assert body["context"]["customer_concern"] == "Needs a quote for a new boiler"
        retry = await client.post(f"/api/calls/{call_id}/accept", json={"handoff_id": handoff_id}, headers=auth(token))
        assert retry.status_code == 200  # idempotent

        ready_url = f"/api/calls/{call_id}/receptionist-ready"
        not_joined = await client.post(ready_url, json={"handoff_id": handoff_id}, headers=auth(token))
        assert not_joined.status_code == 409 and "not connected" in not_joined.json()["detail"]
        assert cap.voice_events("receptionist.ready") == []

        env["rooms"].participants[f"call-{call_id}"] = {f"customer-{call_id}", f"receptionist-{rid}"}
        ready = await client.post(ready_url, json={"handoff_id": handoff_id}, headers=auth(token))
        assert ready.json() == {"state": "human_connecting"}
        event = (await cap.wait_for(lambda: cap.voice_events("receptionist.ready")))[0]
        trace_ctx = event.pop("trace")  # AC-T5: control messages carry the API span's trace context
        assert trace_ctx["traceparent"].startswith("00-")
        assert event == {"type": "receptionist.ready", "call_id": call_id, "handoff_id": handoff_id}
        assert cap.api_payloads("call.human_active") == []  # not before the AI confirms it stopped

        stopped_url = f"/internal/calls/{call_id}/ai-stopped"
        wrong = await client.post(
            stopped_url, json={"voice_session_id": "other", "handoff_id": handoff_id}, headers=INTERNAL
        )
        assert wrong.status_code == 409
        ok = await client.post(stopped_url, json={"voice_session_id": vs, "handoff_id": handoff_id}, headers=INTERNAL)
        assert ok.status_code == 200
        again = await client.post(
            stopped_url, json={"voice_session_id": vs, "handoff_id": handoff_id}, headers=INTERNAL
        )
        assert again.status_code == 200
        await cap.wait_for(lambda: cap.api_payloads("call.human_active"))

        current = (await client.get("/api/receptionist/current-call", headers=auth(token))).json()
        assert current["call"]["call_id"] == call_id and current["participantToken"]

        done = await client.post(f"/api/calls/{call_id}/complete", headers=auth(token))
        assert done.status_code == 200
        await cap.wait_for(lambda: cap.api_payloads("call.ended"))
        await cap.wait_for(lambda: cap.voice_events("call.ended"))

    assert await env["redis"].hget(call_key(call_id), "state") == "ended"
    assert not await env["redis"].exists(busy_key(rid))
    assert env["rooms"].deleted == [f"call-{call_id}"]
    assert (await client.get("/api/receptionist/current-call", headers=auth(token))).json() == {"call": None}

    engine = sync_engine()
    with Session(engine) as session:
        call = session.get(Call, uuid.UUID(call_id))
        events = session.scalars(
            sa.select(CallEvent.type).where(CallEvent.call_id == call.id).order_by(CallEvent.created_at)
        ).all()
    engine.dispose()
    assert call.status == "ended" and call.human_connected_at is not None and str(call.assigned_receptionist_id) == rid
    for expected in (
        "started",
        "ai_connected",
        "handoff_requested",
        "handoff_offered",
        "handoff_accepted",
        "receptionist_joined",
        "human_active",
        "ended",
    ):
        assert expected in events, events

    # released: Ravi can be offered the next call
    assert (await request(env, await new_call(env, uuid.uuid4().hex), "hi"))["status"] == "offered"


async def test_customer_hangup_during_offer_releases_receptionist(env) -> None:
    await online(env, "ravi")
    client = env["client"]
    r = await client.post(
        "/api/calls/start", json={"customerPhoneNumber": "+494066969103", "businessPhoneNumber": "+493023125100"}
    )
    started = r.json()
    vs = uuid.uuid4().hex
    await client.post(
        f"/internal/calls/{started['callId']}/worker-ready", json={"voice_session_id": vs}, headers=INTERNAL
    )
    async with Capture(env["redis"], vs) as cap:
        await request(env, started["callId"], "hi")
        current = (await client.get("/api/receptionist/current-call", headers=auth(env["ids"]["ravi"][1]))).json()
        assert current["offer"]["call_id"] == started["callId"]
        await client.post(
            f"/api/calls/{started['callId']}/hangup", headers={"X-Call-Token": started["customerAccessToken"]}
        )
        await cap.wait_for(lambda: cap.api_payloads("call.ended"))
    assert not await env["redis"].exists(busy_key(env["ids"]["ravi"][0]))
    assert await env["redis"].zcard("handoff:deadlines") == 0


async def test_voice_session_stops_via_reconciliation_when_ready_message_is_lost(env, app, telemetry) -> None:
    reconciled_before = telemetry.counter(
        "voiceai.voice.control.transitions", transition="handed_off", detected_via="reconcile"
    )
    await online(env, "ravi")
    client = env["client"]
    r = await client.post(
        "/api/calls/start", json={"customerPhoneNumber": "+494066969103", "businessPhoneNumber": "+493023125100"}
    )
    call_id = r.json()["callId"]
    vs = uuid.uuid4().hex
    api = InternalApi("http://testserver", "test-internal-token", transport=httpx.ASGITransport(app=app))
    handed_over = asyncio.Event()
    timings = {}

    async def hand_over(call):
        timings["handed_over"] = time.monotonic()
        handed_over.set()

    async def noop(*_):
        return None

    registered = asyncio.Event()
    control = asyncio.create_task(
        run_call_control(
            env["redis"],
            api,
            call_id,
            vs,
            ControlCallbacks(hand_over=hand_over, handoff_failed=noop, call_ended=noop),
            registered=registered,
        )
    )
    await asyncio.wait_for(registered.wait(), 5)
    app.state.drop_ready_publish = True  # simulate the receptionist.ready pub/sub message being lost
    try:
        offer = await request(env, call_id, "hi")
        token = env["ids"]["ravi"][1]
        await client.post(f"/api/calls/{call_id}/accept", json={"handoff_id": offer["handoff_id"]}, headers=auth(token))
        env["rooms"].participants[f"call-{call_id}"] = {f"receptionist-{env['ids']['ravi'][0]}"}
        await client.post(
            f"/api/calls/{call_id}/receptionist-ready", json={"handoff_id": offer["handoff_id"]}, headers=auth(token)
        )
        timings["ready"] = time.monotonic()
        assert await asyncio.wait_for(control, timeout=5) == "handed_off"
    finally:
        await api.aclose()
    assert timings["handed_over"] - timings["ready"] < 3.0
    assert await env["redis"].hget(call_key(call_id), "state") == "human_active"
    # AC-T5: the missed notification is visible as a transition learned by reconciling, and the voice side's
    # span carries the call id (the pub/sub message was dropped, so there is nothing to link to).
    reconciled_after = telemetry.counter(
        "voiceai.voice.control.transitions", transition="handed_off", detected_via="reconcile"
    )
    assert reconciled_after == reconciled_before + 1
    [transition_span] = telemetry.finished_spans("voice.control.handed_off", call_id=call_id)
    assert transition_span.attributes["voice.detected_via"] == "reconcile" and not transition_span.links
    # AC-T6: the handoff spans on the API side carry the ids and the time-to-human sample was recorded.
    assert telemetry.finished_spans("handoff.request", call_id=call_id)
    [ready_span] = telemetry.finished_spans("handoff.receptionist_ready", call_id=call_id)
    assert ready_span.attributes["handoff_id"] == offer["handoff_id"]
    [stopped_span] = telemetry.finished_spans("handoff.ai_stopped", call_id=call_id)
    assert stopped_span.attributes["handoff.transition_result"] == 1
    assert stopped_span.attributes["handoff.time_to_human_s"] >= 0
    assert telemetry.counter("voiceai.handoff.completed", how="ai_stopped") >= 1
