"""An idle connection must be given up by the client before the server closes it.

Otherwise the voice worker can send a request in the instant the API closes the connection: the request fails with a
ReadError although both sides are healthy. Bookings and handoff requests are sent exactly once, so the agent would tell
the caller that the booking system is not reachable.
"""

from __future__ import annotations

import http.client
import json
import re
import time

import pytest

from app.errors import UNEXPECTED_ERROR
from app.scripts import devstack
from app.workers.voice_agent import api_client
from app.workers.voice_agent.api_client import InternalApi
from tests.integration.servers import BACKEND_DIR, SERVER_ARGS, uvicorn_processes


def _seconds(text: str) -> float:
    match = re.search(r"--timeout-keep-alive[\s\",]+(\d+)", text)
    assert match, f"no --timeout-keep-alive in: {text[-160:]}"
    return float(match.group(1))


def _production_command() -> str:
    [cmd] = re.findall(r"^CMD (.+)$", (BACKEND_DIR / "Dockerfile").read_text(encoding="utf-8"), re.M)
    return cmd


def _devstack_commands() -> list[str]:
    class Args:
        host, no_workers, voice = "127.0.0.1", True, False

    return [" ".join(command) for _, command in devstack.build_processes(Args())]


@pytest.mark.parametrize("command", [_production_command(), *_devstack_commands(), " ".join(SERVER_ARGS)])
def test_the_server_keeps_idle_connections_well_beyond_the_client(command: str) -> None:
    assert _seconds(command) >= api_client.KEEPALIVE_EXPIRY_S + 30  # margin for a paused process or a slow network


async def test_the_voice_worker_uses_that_expiry() -> None:
    api = InternalApi("http://backend.test", "secret")
    pool = api._client._transport._pool
    assert pool._keepalive_expiry == api_client.KEEPALIVE_EXPIRY_S
    assert pool._max_connections == 100 and pool._max_keepalive_connections == 20  # httpx's defaults are kept
    await api.aclose()


@pytest.mark.multiprocess
def test_a_connection_survives_a_server_error() -> None:
    """On a real server: one failed request must not break the next one on the same connection (it used to be closed
    right after the 500, without a `Connection: close` header)."""
    port = 8138
    with uvicorn_processes(port):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.connect()
        connection.auto_open = 0
        failing = json.dumps(
            {"email": "nul\x00byte@example.org", "password": "x", "role": "admin"}
        )  # Postgres refuses it
        for _ in range(3):
            connection.request("POST", "/api/auth/login", failing, {"Content-Type": "application/json"})
            response = connection.getresponse()
            assert response.status == 500 and json.loads(response.read())["detail"] == UNEXPECTED_ERROR
            time.sleep(0.2)
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            assert response.status == 200 and response.read()
        connection.close()


@pytest.mark.multiprocess
def test_a_connection_idle_for_longer_than_the_client_allows_is_still_usable() -> None:
    """On a real server: what used to be closed after 5 s answers a second request after 7 s."""
    port = 8137
    with uvicorn_processes(port):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.connect()
        connection.auto_open = 0  # never reconnect behind the test's back: both requests use this one connection
        sock = connection.sock
        for pause in (7.0, 0.0):
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            assert response.status == 200 and response.read()
            time.sleep(pause)
        assert connection.sock is sock
        connection.close()
