"""Shared helpers for handoff/call-lifecycle integration tests (real Redis + Postgres, LiveKit RoomService faked)."""

from __future__ import annotations

import asyncio
import json
import time

from app.realtime.channels import presence_key, user_connections_key
from app.realtime.presence import presence_value

INTERNAL = {"X-Internal-Token": "test-internal-token"}
FAKE_PROCESS = "proc-under-test"
PASSWORD = "Reception@123"


class FakeRooms:
    def __init__(self) -> None:
        self.participants: dict[str, set[str]] = {}
        self.deleted: list[str] = []

    async def participant_identities(self, room_name: str) -> set[str]:
        return self.participants.get(room_name, set())

    async def delete_room(self, room_name: str) -> None:
        self.deleted.append(room_name)


class Capture:
    """Collects pub/sub messages for the fake API process and one voice session."""

    def __init__(self, redis, voice_session_id: str):
        self.redis = redis
        self.channels = [f"api:{FAKE_PROCESS}", f"voice:{voice_session_id}"]
        self.messages: list[tuple[str, dict]] = []
        self._task: asyncio.Task | None = None

    async def __aenter__(self):
        self._pubsub = self.redis.pubsub()
        await self._pubsub.subscribe(*self.channels)
        self._task = asyncio.create_task(self._run())
        return self

    async def _run(self):
        while True:
            msg = await self._pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
            if msg:
                self.messages.append((msg["channel"], json.loads(msg["data"])))

    async def __aexit__(self, *exc):
        self._task.cancel()
        await self._pubsub.aclose()

    def api_payloads(self, type_: str) -> list[dict]:
        return [m[1]["payload"] for m in self.messages if m[0].startswith("api:") and m[1]["payload"]["type"] == type_]

    def voice_events(self, type_: str) -> list[dict]:
        return [m[1] for m in self.messages if m[0].startswith("voice:") and m[1]["type"] == type_]

    async def wait_for(self, predicate, timeout: float = 5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = predicate()
            if result:
                return result
            await asyncio.sleep(0.05)
        raise AssertionError(f"timed out; messages={self.messages}")


async def online(env, *names: str) -> None:
    """Mark receptionists as connected to the fake process (presence + user connection route)."""
    for name in names:
        rid = env["ids"][name][0]
        await env["redis"].set(presence_key(rid), presence_value(FAKE_PROCESS, f"conn-{name}"), ex=45)
        await env["redis"].hset(user_connections_key(rid), f"conn-{name}", FAKE_PROCESS)


async def new_call(env, voice_session_id: str) -> str:
    client = env["client"]
    r = await client.post(
        "/api/calls/start", json={"customerPhoneNumber": "+494066969103", "businessPhoneNumber": "+493023125100"}
    )
    call_id = r.json()["callId"]
    r = await client.post(
        f"/internal/calls/{call_id}/worker-ready", json={"voice_session_id": voice_session_id}, headers=INTERNAL
    )
    assert r.status_code == 200
    return call_id


async def request(env, call_id: str, language: str | None) -> dict:
    r = await env["client"].post(
        f"/internal/calls/{call_id}/request-handoff",
        json={
            "reason": "Caller asked for a person",
            "preferred_language": language,
            "customer_concern": "Needs a quote for a new boiler",
        },
        headers=INTERNAL,
    )
    assert r.status_code == 200, r.text
    return r.json()


def name_of(env, receptionist_id: str) -> str:
    return next(n for n, (rid, _) in env["ids"].items() if rid == receptionist_id)
