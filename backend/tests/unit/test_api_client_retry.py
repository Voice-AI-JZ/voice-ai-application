"""The voice worker's internal API client retries idempotent calls on transient failures only."""

from __future__ import annotations

import httpx
import pytest
import respx

from app.workers.voice_agent import api_client
from app.workers.voice_agent.api_client import InternalApi, InternalApiError

BASE = "http://backend.test"
CALL = "11111111-1111-1111-1111-111111111111"


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(api_client, "RETRY_DELAYS_S", (0.0, 0.0, 0.0))


@pytest.fixture
async def api():
    client = InternalApi(BASE, "secret")
    yield client
    await client.aclose()


@respx.mock
async def test_idempotent_call_recovers_from_connection_error_and_503(api) -> None:
    route = respx.post(f"{BASE}/internal/calls/{CALL}/ai-stopped").mock(
        side_effect=[
            httpx.ConnectError("refused"),
            httpx.Response(503),
            httpx.Response(200, json={"state": "human_active"}),
        ]
    )
    assert await api.ai_stopped(CALL, "vs", "h") == {"state": "human_active"}
    assert route.call_count == 3


@respx.mock
async def test_idempotent_call_gives_up_after_the_retry_budget(api) -> None:
    route = respx.post(f"{BASE}/internal/calls/{CALL}/end").mock(return_value=httpx.Response(502))
    with pytest.raises(InternalApiError) as exc:
        await api.end_call(CALL, "x")
    assert exc.value.status == 502 and route.call_count == 4  # first try + 3 retries


@respx.mock
async def test_client_errors_are_not_retried(api) -> None:
    route = respx.post(f"{BASE}/internal/calls/{CALL}/worker-ready").mock(
        return_value=httpx.Response(409, json={"detail": "Call has ended"})
    )
    with pytest.raises(InternalApiError) as exc:
        await api.worker_ready(CALL, "vs-12345678")
    assert exc.value.status == 409 and exc.value.detail == "Call has ended" and route.call_count == 1


@respx.mock
async def test_bookings_and_handoff_requests_are_sent_once(api) -> None:
    book = respx.post(f"{BASE}/internal/calls/{CALL}/bookings").mock(side_effect=httpx.ConnectError("refused"))
    handoff = respx.post(f"{BASE}/internal/calls/{CALL}/request-handoff").mock(return_value=httpx.Response(503))
    with pytest.raises(InternalApiError):
        await api.book(CALL, slot_id="s1")
    with pytest.raises(InternalApiError):
        await api.request_handoff(CALL, reason="r")
    assert book.call_count == 1 and handoff.call_count == 1
