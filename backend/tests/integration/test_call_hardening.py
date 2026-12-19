"""Hardening of the call/handoff lifecycle: every waiting state has a deadline, call end is atomic, Postgres never
resurrects an ended call, idempotent retries repair the DB mirror, and stale calls are reaped."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.calls import Call, CallEvent
from app.realtime.channels import busy_key, call_key
from app.services import handoff as handoff_module
from app.services.calls import REAPER_LOCK_KEY, reap_stale_calls, utcnow
from app.services.handoff import DEADLINES_KEY, HandoffService
from tests.factories import sync_engine
from tests.helpers import auth
from tests.integration.handoff_support import INTERNAL, Capture, name_of, new_call, online, request

pytestmark = pytest.mark.usefixtures("seeded")


def db_call(call_id: str) -> Call:
    engine = sync_engine()
    with Session(engine) as session:
        call = session.get(Call, uuid.UUID(call_id))
    engine.dispose()
    return call


def db_events(call_id: str) -> list[str]:
    engine = sync_engine()
    with Session(engine) as session:
        events = session.scalars(
            sa.select(CallEvent.type).where(CallEvent.call_id == uuid.UUID(call_id)).order_by(CallEvent.created_at)
        ).all()
    engine.dispose()
    return list(events)


async def test_claim_registers_deadline_atomically(env) -> None:
    await online(env, "ravi")
    call_id = await new_call(env, uuid.uuid4().hex)
    offer = await request(env, call_id, "hi")
    members = await env["redis"].zrange(DEADLINES_KEY, 0, -1)
    assert f"offer|{call_id}|{offer['handoff_id']}" in members


async def test_accept_swaps_offer_deadline_for_join_deadline_and_join_timeout_moves_on(env, monkeypatch) -> None:
    monkeypatch.setattr(env["app"].state.settings, "handoff_join_timeout_s", 1)
    await online(env, "anna", "lukas")
    vs = uuid.uuid4().hex
    call_id = await new_call(env, vs)
    async with Capture(env["redis"], vs) as cap:
        first = await request(env, call_id, "de")
        token = env["ids"][name_of(env, first["receptionist_id"])][1]
        r = await env["client"].post(
            f"/api/calls/{call_id}/accept", json={"handoff_id": first["handoff_id"]}, headers=auth(token)
        )
        assert r.status_code == 200
        members = await env["redis"].zrange(DEADLINES_KEY, 0, -1)
        assert f"join|{call_id}|{first['handoff_id']}" in members
        assert f"offer|{call_id}|{first['handoff_id']}" not in members

        # The receptionist never arrives in the room: the join deadline releases them and rings the other one.
        await cap.wait_for(lambda: len(cap.api_payloads("handoff.offered")) >= 2, timeout=6)
        assert cap.api_payloads("handoff.cancelled")[0]["reason"] == "join_timeout"
        live = await env["redis"].hgetall(call_key(call_id))
        assert live["state"] == "offered" and live["receptionist_id"] != first["receptionist_id"]
        assert not await env["redis"].exists(busy_key(first["receptionist_id"]))
    assert "handoff_join_timeout" in db_events(call_id)
    assert db_call(call_id).assigned_receptionist_id is None


async def test_ai_stop_timeout_forces_human_active(env, monkeypatch) -> None:
    monkeypatch.setattr(handoff_module, "AI_STOP_TIMEOUT_S", 1)
    await online(env, "ravi")
    vs = uuid.uuid4().hex
    call_id = await new_call(env, vs)
    rid, token = env["ids"]["ravi"]
    async with Capture(env["redis"], vs) as cap:
        offer = await request(env, call_id, "hi")
        await env["client"].post(
            f"/api/calls/{call_id}/accept", json={"handoff_id": offer["handoff_id"]}, headers=auth(token)
        )
        # The participant_joined webhook has recorded the receptionist: no LiveKit API call is needed.
        await env["redis"].hset(call_key(call_id), "receptionist_in_room", f"receptionist-{rid}")
        ready = await env["client"].post(
            f"/api/calls/{call_id}/receptionist-ready", json={"handoff_id": offer["handoff_id"]}, headers=auth(token)
        )
        assert ready.json() == {"state": "human_connecting"}
        members = await env["redis"].zrange(DEADLINES_KEY, 0, -1)
        assert f"aistop|{call_id}|{offer['handoff_id']}" in members
        # The AI job never confirms it stopped (dead worker): the line is opened to the human anyway.
        await cap.wait_for(lambda: cap.api_payloads("call.human_active"), timeout=6)
    assert await env["redis"].hget(call_key(call_id), "state") == "human_active"
    call = db_call(call_id)
    assert call.status == "human_active" and call.human_connected_at is not None
    assert await env["redis"].zcard(DEADLINES_KEY) == 0


async def test_ended_call_is_never_resurrected_in_postgres(env) -> None:
    call_id = await new_call(env, uuid.uuid4().hex)
    r = await env["client"].post(
        f"/internal/calls/{call_id}/end", json={"reason": "customer_disconnected"}, headers=INTERNAL
    )
    assert r.json() == {"ended": True}
    # A late mirror of an earlier Redis transition (release back to the AI) must not undo the terminal status.
    await HandoffService(env["app"].state)._db_update(
        call_id, "handoff_declined", status="ai_active", assigned_receptionist_id=None
    )
    call = db_call(call_id)
    assert call.status == "ended" and call.end_reason == "customer_disconnected"
    assert "handoff_declined" in db_events(call_id)  # the event itself is still recorded


async def test_end_snapshot_is_atomic_with_state_change(env) -> None:
    """A receptionist claimed in the same instant the call ends is still released."""
    await online(env, "ravi")
    call_id = await new_call(env, uuid.uuid4().hex)
    offer = await request(env, call_id, "hi")
    # Simulate the race: Postgres already ended, Redis still offered → end_call's Lua snapshot sees the claim.
    r = await env["client"].post(
        f"/internal/calls/{call_id}/end", json={"reason": "customer_disconnected"}, headers=INTERNAL
    )
    assert r.json() == {"ended": True}
    assert not await env["redis"].exists(busy_key(offer["receptionist_id"]))
    live = await env["redis"].hgetall(call_key(call_id))
    assert live["state"] == "ended" and live["end_reason"] == "customer_disconnected"
    assert await env["redis"].zcard(DEADLINES_KEY) == 0


async def test_idempotent_accept_repairs_db_mirror_and_complete_trusts_redis(env) -> None:
    await online(env, "ravi")
    call_id = await new_call(env, uuid.uuid4().hex)
    rid, token = env["ids"]["ravi"]
    offer = await request(env, call_id, "hi")
    first = await env["client"].post(
        f"/api/calls/{call_id}/accept", json={"handoff_id": offer["handoff_id"]}, headers=auth(token)
    )
    assert first.status_code == 200
    # Pretend the first Postgres mirror write was lost.
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(Call).where(Call.id == uuid.UUID(call_id)).values(assigned_receptionist_id=None, status="offered")
        )
    engine.dispose()
    retry = await env["client"].post(
        f"/api/calls/{call_id}/accept", json={"handoff_id": offer["handoff_id"]}, headers=auth(token)
    )
    assert retry.status_code == 200
    call = db_call(call_id)
    assert str(call.assigned_receptionist_id) == rid and call.status == "joining"
    assert db_events(call_id).count("handoff_accepted") == 1  # the retry does not duplicate the event

    # Even with a lost mirror, completing the call works because Redis names the receptionist.
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        session.execute(sa.update(Call).where(Call.id == uuid.UUID(call_id)).values(assigned_receptionist_id=None))
    engine.dispose()
    done = await env["client"].post(f"/api/calls/{call_id}/complete", headers=auth(token))
    assert done.status_code == 200 and done.json()["status"] == "ended"


async def test_handoff_failure_is_recorded_in_the_call_hash(env) -> None:
    await online(env, "ravi")
    vs = uuid.uuid4().hex
    call_id = await new_call(env, vs)
    rid, token = env["ids"]["ravi"]
    offer = await request(env, call_id, "hi")
    await env["client"].post(
        f"/api/calls/{call_id}/decline", json={"handoff_id": offer["handoff_id"]}, headers=auth(token)
    )
    live = await env["redis"].hgetall(call_key(call_id))
    assert live["state"] == "ai_active"
    assert live["handoff_failure"] == "none_online_for_language" and float(live["handoff_failed_at"]) > 0
    # A new request clears the recorded failure before trying again.
    await request(env, call_id, "hi")
    live = await env["redis"].hgetall(call_key(call_id))
    assert "handoff_failed_at" not in live


async def test_reaper_ends_overlong_and_state_lost_calls(env) -> None:
    app = env["app"]
    old = await new_call(env, uuid.uuid4().hex)
    lost = await new_call(env, uuid.uuid4().hex)
    fresh = await new_call(env, uuid.uuid4().hex)
    engine = sync_engine()
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(Call).where(Call.id == uuid.UUID(old)).values(started_at=utcnow() - timedelta(hours=5))
        )
        session.execute(
            sa.update(Call).where(Call.id == uuid.UUID(lost)).values(started_at=utcnow() - timedelta(minutes=15))
        )
    engine.dispose()
    await env["redis"].delete(call_key(lost))  # Redis lost the routing record (restart without persistence)
    await env["redis"].delete(REAPER_LOCK_KEY)

    ended = dict(await reap_stale_calls(app.state))
    assert ended[old] == "max_duration" and ended[lost] == "state_lost" and fresh not in ended
    assert db_call(old).status == "ended" and db_call(lost).end_reason == "state_lost"
    assert db_call(fresh).status == "ai_active"
    assert await reap_stale_calls(app.state) == []  # the lock is held: no second run within the interval


async def test_call_start_rate_limit_keys_always_expire(env) -> None:
    redis = env["redis"]
    for key in await redis.keys("ratelimit:*"):
        await redis.delete(key)
    r = await env["client"].post(
        "/api/calls/start", json={"customerPhoneNumber": "+494066969101", "businessPhoneNumber": "+493023125100"}
    )
    assert r.status_code == 201
    keys = await redis.keys("ratelimit:callstart:*")
    assert len(keys) == 2  # per-IP and global
    for key in keys:
        assert 0 < await redis.ttl(key) <= 60


async def test_health_reports_realtime_relay(env) -> None:
    body = (await env["client"].get("/api/health")).json()
    assert body["realtime"] == "ok" and body["status"] == "ok"


async def test_sweeper_ignores_stale_members(env) -> None:
    await env["redis"].zadd(
        DEADLINES_KEY, {f"offer|{uuid.uuid4()}|deadbeef": time.time() - 5, "bogus|x|y": time.time() - 5}
    )
    await asyncio.sleep(2.5)  # the per-process sweeper runs every second
    assert await env["redis"].zcard(DEADLINES_KEY) == 0


async def test_control_loop_reports_handoff_failure_from_the_hash_and_stops_when_superseded(env, app) -> None:
    """A lost pub/sub message cannot hide a failed handoff; a newer voice session evicts the old one."""
    import httpx

    from app.workers.voice_agent.api_client import InternalApi
    from app.workers.voice_agent.control import ControlCallbacks, run_call_control

    client = env["client"]
    r = await client.post(
        "/api/calls/start", json={"customerPhoneNumber": "+494066969103", "businessPhoneNumber": "+493023125100"}
    )
    call_id = r.json()["callId"]
    vs = uuid.uuid4().hex
    api = InternalApi("http://testserver", "test-internal-token", transport=httpx.ASGITransport(app=app))
    failures: list[dict] = []

    async def handoff_failed(event):
        failures.append(event)

    async def noop(*_):
        return None

    registered = asyncio.Event()
    control = asyncio.create_task(
        run_call_control(
            env["redis"],
            api,
            call_id,
            vs,
            ControlCallbacks(hand_over=noop, handoff_failed=handoff_failed, call_ended=noop),
            registered=registered,
        )
    )
    try:
        await asyncio.wait_for(registered.wait(), 5)
        # The only Hindi speaker declines: the API records the failure in the hash as well as publishing it.
        await online(env, "ravi")
        offer = await request(env, call_id, "hi")
        app.state.drop_ready_publish = True  # irrelevant here, but proves nothing depends on the publish
        r = await client.post(
            f"/api/calls/{call_id}/decline",
            json={"handoff_id": offer["handoff_id"]},
            headers=auth(env["ids"]["ravi"][1]),
        )
        assert r.json() == {"declined": True}
        for _ in range(60):
            if failures:
                break
            await asyncio.sleep(0.1)
        assert [f["reason"] for f in failures] == ["none_online_for_language"]
        await asyncio.sleep(2.5)  # several reconcile rounds later it is still reported exactly once
        assert len(failures) == 1

        # A second voice session registers for the same call: the first loop must stop.
        r = await client.post(
            f"/internal/calls/{call_id}/worker-ready", json={"voice_session_id": uuid.uuid4().hex}, headers=INTERNAL
        )
        assert r.status_code == 200
        assert await asyncio.wait_for(control, timeout=5) == "superseded"
    finally:
        if not control.done():
            control.cancel()
        await api.aclose()
