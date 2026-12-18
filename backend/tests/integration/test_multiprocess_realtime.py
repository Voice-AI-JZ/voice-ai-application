"""Two separate FastAPI OS processes: events published via one reach sockets held by the other (AC-07.4/07.5)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import websockets
from redis.asyncio import Redis

from app.config import get_settings
from app.realtime.channels import business_channel
from tests.factories import seeded_business_id
from tests.helpers import SEED_LOGINS
from tests.integration.servers import uvicorn_processes

pytestmark = [pytest.mark.usefixtures("seeded"), pytest.mark.multiprocess]

INTERNAL = {"X-Internal-Token": "test-internal-token"}


async def _login(base: str, role: str) -> tuple[str, str]:
    email, password = SEED_LOGINS[role]
    async with httpx.AsyncClient(base_url=base) as c:
        token = (await c.post("/api/auth/login", json={"email": email, "password": password, "role": role})).json()[
            "access_token"
        ]
        me = (await c.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})).json()
    return token, me["id"]


async def _connect(base: str, token: str):
    async with httpx.AsyncClient(base_url=base) as c:
        ticket = (await c.post("/api/realtime/ticket", headers={"Authorization": f"Bearer {token}"})).json()["ticket"]
    ws = await websockets.connect(base.replace("http", "ws") + f"/ws?ticket={ticket}")
    ready = json.loads(await ws.recv())
    assert ready["type"] == "connection.ready"
    return ws, ready


async def _drain(ws, seconds: float = 0.8) -> list[dict]:
    received = []
    try:
        while True:
            received.append(json.loads(await asyncio.wait_for(ws.recv(), timeout=seconds)))
    except TimeoutError:
        return received


async def test_cross_process_delivery_exactly_once() -> None:
    with uvicorn_processes(18000, 18001) as (api_a, api_b):
        token, receptionist_id = await _login(api_a, "receptionist")
        ws_b, ready_b = await _connect(api_b, token)  # socket lives in process B
        try:
            health_a = httpx.get(f"{api_a}/api/health").json()
            assert ready_b["process_id"] != health_a["process_id"]  # genuinely different processes

            payload = {"type": "test.ping", "value": 42}
            async with httpx.AsyncClient(base_url=api_a) as c:  # request handled by process A
                resp = await c.post(
                    "/internal/realtime/notify", json={"user_id": receptionist_id, "payload": payload}, headers=INTERNAL
                )
                assert resp.json() == {"published": 1}
            messages = await _drain(ws_b)
            assert messages.count(payload) == 1
        finally:
            await ws_b.close()


async def test_business_events_reach_owner_sockets_on_both_processes_once_each() -> None:
    with uvicorn_processes(18002, 18003) as (api_a, api_b):
        token, _ = await _login(api_a, "business")
        ws_a, _ = await _connect(api_a, token)
        ws_b, _ = await _connect(api_b, token)
        redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
        try:
            event = {
                "type": "document.status",
                "business_id": seeded_business_id(),
                "document_id": "doc-x",
                "status": "ready",
                "chunk_count": 3,
                "error": None,
            }
            await asyncio.sleep(0.3)
            await redis.publish(business_channel(seeded_business_id()), json.dumps(event))  # as a Celery worker would
            got_a, got_b = await asyncio.gather(_drain(ws_a), _drain(ws_b))
            assert got_a.count(event) == 1
            assert got_b.count(event) == 1
        finally:
            await ws_a.close()
            await ws_b.close()
            await redis.aclose()


async def test_client_reconnects_after_process_restart() -> None:
    """A socket's process dies; a new connection (as the frontend does with backoff) works on the restarted process."""
    with uvicorn_processes(18004) as (api,):
        token, _ = await _login(api, "receptionist")
        ws, _ = await _connect(api, token)
    # process stopped: the socket is closed
    with pytest.raises(websockets.ConnectionClosed):
        await asyncio.wait_for(ws.recv(), timeout=5)
    with uvicorn_processes(18004) as (api,):
        ws2, ready = await _connect(api, token)
        assert ready["type"] == "connection.ready"
        await ws2.close()


async def test_presence_removed_within_one_second_of_disconnect_on_real_server() -> None:
    """AC-07.2 against a real uvicorn process (not the in-process test client)."""
    with uvicorn_processes(18006) as (api,):
        token, receptionist_id = await _login(api, "receptionist")
        redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
        try:
            ws, ready = await _connect(api, token)
            presence = json.loads(await redis.get(f"presence:{receptionist_id}"))
            assert presence["connection_id"] == ready["connection_id"]
            assert 0 < await redis.ttl(f"presence:{receptionist_id}") <= 45
            await ws.close()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 1.0
            while await redis.exists(f"presence:{receptionist_id}") and loop.time() < deadline:
                await asyncio.sleep(0.05)
            assert not await redis.exists(f"presence:{receptionist_id}")
        finally:
            await redis.aclose()
