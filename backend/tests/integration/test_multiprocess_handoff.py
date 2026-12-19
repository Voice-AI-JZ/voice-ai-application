"""Handoff across two real FastAPI processes (AC-11.3 / AC-11.5 / AC-11.6).

The receptionist's WebSocket lives in process B; every request from the "voice session" and the receptionist goes to
process A. The full variant also joins the real LiveKit room as the receptionist (marker `livekit`).
"""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest
import websockets
from livekit import rtc
from redis.asyncio import Redis

from app.config import get_settings
from tests.helpers import RECEPTIONIST_EMAILS
from tests.integration.servers import uvicorn_processes

pytestmark = [pytest.mark.usefixtures("seeded"), pytest.mark.multiprocess]
INTERNAL = {"X-Internal-Token": "test-internal-token"}


async def _receptionist(base: str, name: str) -> tuple[str, str]:
    async with httpx.AsyncClient(base_url=base) as c:
        token = (
            await c.post(
                "/api/auth/login",
                json={"email": RECEPTIONIST_EMAILS[name], "password": "Reception@123", "role": "receptionist"},
            )
        ).json()["access_token"]
        me = (await c.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})).json()
    return token, me["id"]


async def _socket(base: str, token: str):
    async with httpx.AsyncClient(base_url=base) as c:
        ticket = (await c.post("/api/realtime/ticket", headers={"Authorization": f"Bearer {token}"})).json()["ticket"]
    ws = await websockets.connect(base.replace("http", "ws") + f"/ws?ticket={ticket}")
    assert json.loads(await ws.recv())["type"] == "connection.ready"
    return ws


async def _next_event(ws, type_: str, timeout: float = 10) -> dict:
    async def wait():
        while True:
            event = json.loads(await ws.recv())
            if event["type"] == type_:
                return event

    return await asyncio.wait_for(wait(), timeout)


async def _voice_events(redis: Redis, voice_session_id: str, into: list[dict]) -> None:
    async with redis.pubsub() as ps:
        await ps.subscribe(f"voice:{voice_session_id}")
        while True:
            msg = await ps.get_message(ignore_subscribe_messages=True, timeout=0.5)
            if msg:
                into.append(json.loads(msg["data"]))


async def _start_call(api: str, voice_session_id: str) -> dict:
    async with httpx.AsyncClient(base_url=api) as c:
        started = (
            await c.post(
                "/api/calls/start",
                json={"customerPhoneNumber": "+494066969103", "businessPhoneNumber": "+493023125100"},
            )
        ).json()
        r = await c.post(
            f"/internal/calls/{started['callId']}/worker-ready",
            json={"voice_session_id": voice_session_id},
            headers=INTERNAL,
        )
        assert r.status_code == 200
    return started


async def _clear(redis: Redis) -> None:
    for pattern in ("busy:*", "handoff:*", "ratelimit:*"):
        for key in await redis.keys(pattern):
            await redis.delete(key)


async def test_offer_and_decline_cross_process() -> None:
    redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    await _clear(redis)
    with uvicorn_processes(18010, 18011) as (api_a, api_b):
        token, _ = await _receptionist(api_a, "ravi")
        ws = await _socket(api_b, token)  # Ravi's socket is held by process B
        voice_session_id, events = uuid.uuid4().hex, []
        listener = asyncio.create_task(_voice_events(redis, voice_session_id, events))
        try:
            started = await _start_call(api_a, voice_session_id)
            async with httpx.AsyncClient(base_url=api_a) as c:  # the voice worker talks to process A
                result = (
                    await c.post(
                        f"/internal/calls/{started['callId']}/request-handoff",
                        json={"reason": "asked for a person", "preferred_language": "hi"},
                        headers=INTERNAL,
                    )
                ).json()
            assert result["status"] == "offered"
            offer = await _next_event(ws, "handoff.offered")  # delivered by B
            assert offer["call_id"] == started["callId"] and offer["preferred_language"] == "hi"

            async with httpx.AsyncClient(base_url=api_a) as c:
                r = await c.post(
                    f"/api/calls/{started['callId']}/decline",
                    json={"handoff_id": offer["handoff_id"]},
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert r.json() == {"declined": True}
            for _ in range(50):
                if any(e["type"] == "handoff.failed" for e in events):
                    break
                await asyncio.sleep(0.1)
            assert any(e["type"] == "handoff.failed" for e in events)  # nobody else speaks Hindi
        finally:
            listener.cancel()
            await ws.close()
    await redis.aclose()


@pytest.mark.livekit
async def test_full_handoff_with_real_livekit_cross_process() -> None:
    redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    await _clear(redis)
    with uvicorn_processes(18012, 18013) as (api_a, api_b):
        token, receptionist_id = await _receptionist(api_a, "ravi")
        ws = await _socket(api_b, token)
        voice_session_id, events = uuid.uuid4().hex, []
        listener = asyncio.create_task(_voice_events(redis, voice_session_id, events))
        room = rtc.Room()
        try:
            started = await _start_call(api_a, voice_session_id)
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx.AsyncClient(base_url=api_a, timeout=30) as c:
                await c.post(
                    f"/internal/calls/{started['callId']}/request-handoff",
                    json={"reason": "asked for a person", "preferred_language": "hi"},
                    headers=INTERNAL,
                )
                offer = await _next_event(ws, "handoff.offered")
                accepted = (
                    await c.post(
                        f"/api/calls/{started['callId']}/accept",
                        json={"handoff_id": offer["handoff_id"]},
                        headers=headers,
                    )
                ).json()
                await room.connect(accepted["serverUrl"], accepted["participantToken"])  # really join LiveKit
                ready = None
                for _ in range(10):
                    ready = await c.post(
                        f"/api/calls/{started['callId']}/receptionist-ready",
                        json={"handoff_id": offer["handoff_id"]},
                        headers=headers,
                    )
                    if ready.status_code == 200:
                        break
                    await asyncio.sleep(0.5)
                assert ready.status_code == 200, ready.text
                for _ in range(50):
                    if any(e["type"] == "receptionist.ready" for e in events):
                        break
                    await asyncio.sleep(0.1)
                assert any(e["type"] == "receptionist.ready" for e in events)
                # the voice session stops its AI and acknowledges
                r = await c.post(
                    f"/internal/calls/{started['callId']}/ai-stopped",
                    json={"voice_session_id": voice_session_id, "handoff_id": offer["handoff_id"]},
                    headers=INTERNAL,
                )
                assert r.status_code == 200
            human_active = await _next_event(ws, "call.human_active")  # delivered by B
            assert human_active["call_id"] == started["callId"]
            async with httpx.AsyncClient(base_url=api_a) as c:
                await c.post(f"/api/calls/{started['callId']}/complete", headers=headers)
            assert (await _next_event(ws, "call.ended"))["call_id"] == started["callId"]
            assert not await redis.exists(f"busy:{receptionist_id}")
        finally:
            listener.cancel()
            await room.disconnect()
            await ws.close()
    await redis.aclose()
