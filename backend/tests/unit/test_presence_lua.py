from __future__ import annotations

import json

import pytest
from redis.asyncio import Redis

from app.config import get_settings
from app.realtime.presence import DELETE_PRESENCE, REFRESH_PRESENCE, presence_value

KEY = "presence:lua-test"


@pytest.fixture
async def redis():
    client = Redis.from_url(get_settings().redis_url, decode_responses=True)
    await client.delete(KEY)
    yield client
    await client.delete(KEY)
    await client.aclose()


async def test_refresh_by_owner_extends_ttl(redis: Redis) -> None:
    await redis.set(KEY, presence_value("proc-a", "conn-new"), ex=5)
    assert await redis.eval(REFRESH_PRESENCE, 1, KEY, "conn-new", 45, presence_value("proc-a", "conn-new")) == 1
    assert 40 < await redis.ttl(KEY) <= 45


async def test_refresh_by_older_connection_is_ignored(redis: Redis) -> None:
    await redis.set(KEY, presence_value("proc-b", "conn-new"), ex=5)
    result = await redis.eval(REFRESH_PRESENCE, 1, KEY, "conn-old", 45, presence_value("proc-a", "conn-old"))
    assert result == 0
    assert json.loads(await redis.get(KEY))["connection_id"] == "conn-new"
    assert await redis.ttl(KEY) <= 5


async def test_refresh_recreates_expired_presence(redis: Redis) -> None:
    assert await redis.eval(REFRESH_PRESENCE, 1, KEY, "conn-1", 45, presence_value("proc-a", "conn-1")) == 2
    assert json.loads(await redis.get(KEY)) | {"since": 0} == {
        "process_id": "proc-a",
        "connection_id": "conn-1",
        "since": 0,
    }


async def test_delete_only_by_owner(redis: Redis) -> None:
    await redis.set(KEY, presence_value("proc-b", "conn-new"), ex=45)
    assert await redis.eval(DELETE_PRESENCE, 1, KEY, "conn-old") == 0
    assert await redis.exists(KEY) == 1
    assert await redis.eval(DELETE_PRESENCE, 1, KEY, "conn-new") == 1
    assert await redis.exists(KEY) == 0
