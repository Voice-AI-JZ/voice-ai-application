"""Redis clients with bounded waits.

Every process (API, voice job, dispatcher, ingestion) talks to Redis; without socket timeouts a half-open
connection blocks a request or a call's control loop forever, and without a health check a stale pooled
connection is only discovered by the next failing command. Transient connection errors are retried briefly.
"""

from __future__ import annotations

from typing import Any

import redis
from redis import asyncio as aioredis
from redis.asyncio.retry import Retry as AsyncRetry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from redis.retry import Retry

SOCKET_CONNECT_TIMEOUT_S = 2
SOCKET_TIMEOUT_S = 5
HEALTH_CHECK_INTERVAL_S = 30
RETRIES = 3


def _common() -> dict[str, Any]:
    return {
        "decode_responses": True,
        "socket_connect_timeout": SOCKET_CONNECT_TIMEOUT_S,
        "socket_timeout": SOCKET_TIMEOUT_S,
        "health_check_interval": HEALTH_CHECK_INTERVAL_S,
        "retry_on_error": [RedisConnectionError, RedisTimeoutError],
    }


def make_async_redis(url: str) -> aioredis.Redis:
    return aioredis.Redis.from_url(url, retry=AsyncRetry(ExponentialBackoff(cap=1.0, base=0.1), RETRIES), **_common())


def make_sync_redis(url: str) -> redis.Redis:
    return redis.Redis.from_url(url, retry=Retry(ExponentialBackoff(cap=1.0, base=0.1), RETRIES), **_common())
