"""HTTP client for FastAPI's `/internal/*` endpoints (service-token authenticated).

Idempotent calls (registration, transcript lines keyed by sequence number, stop/end acknowledgements, reads) are
retried on connection errors and 5xx responses; a booking or handoff request is sent exactly once, because the
LLM-facing tools already turn a failure into a sentence the caller can act on.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.telemetry import metrics as tm

logger = logging.getLogger(__name__)

# Idle connections are dropped after this time, long before the API closes them (uvicorn --timeout-keep-alive 75 in
# the Dockerfile and devstack). With equal values a request can be sent in the instant the server hangs up and fail
# with a ReadError, and a booking or handoff request is never repeated.
KEEPALIVE_EXPIRY_S = 5.0
RETRY_STATUSES = {502, 503, 504}
RETRY_DELAYS_S = (0.3, 0.8, 2.0)


class InternalApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail

    @property
    def transient(self) -> bool:
        return self.status == 0 or self.status in RETRY_STATUSES


class InternalApi:
    def __init__(self, base_url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"X-Internal-Token": token},
            timeout=httpx.Timeout(10.0, connect=5.0),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=KEEPALIVE_EXPIRY_S),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _once(self, method: str, path: str, **kwargs) -> Any:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise InternalApiError(0, f"backend unreachable: {exc}") from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            raise InternalApiError(response.status_code, str(detail))
        return response.json()

    async def _request(self, method: str, path: str, *, idempotent: bool = False, **kwargs) -> Any:
        delays = RETRY_DELAYS_S if idempotent else ()
        for attempt, delay in enumerate((*delays, None)):
            try:
                return await self._once(method, path, **kwargs)
            except InternalApiError as exc:
                if delay is None or not exc.transient:
                    raise
                # The last path segment is the operation (worker-ready, transcript, ...): bounded, no ids.
                tm.voice_api_retries.add(1, {"operation": path.rsplit("/", 1)[-1]})
                logger.warning("%s %s failed (attempt %d: %s); retry in %.1fs", method, path, attempt + 1, exc, delay)
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def worker_ready(self, call_id: str, voice_session_id: str) -> dict:
        return await self._request(
            "POST",
            f"/internal/calls/{call_id}/worker-ready",
            json={"voice_session_id": voice_session_id},
            idempotent=True,
        )

    async def context(self, call_id: str) -> dict:
        return await self._request("GET", f"/internal/calls/{call_id}/context", idempotent=True)

    async def add_transcript(self, call_id: str, seq: int, speaker: str, text: str, language: str | None) -> dict:
        return await self._request(
            "POST",
            f"/internal/calls/{call_id}/transcript",
            json={"seq": seq, "speaker": speaker, "text": text, "language": language},
            idempotent=True,
        )

    async def save_customer(self, call_id: str, **fields: Any) -> dict:
        body = {k: v for k, v in fields.items() if v}
        return await self._request("PATCH", f"/internal/calls/{call_id}/customer", json=body, idempotent=True)

    async def slots_on(self, call_id: str, day: str) -> dict:
        return await self._request("GET", f"/internal/calls/{call_id}/slots", params={"date": day}, idempotent=True)

    async def next_slots(self, call_id: str) -> dict:
        return await self._request("GET", f"/internal/calls/{call_id}/slots/next", idempotent=True)

    async def book(self, call_id: str, **body: Any) -> dict:
        return await self._request("POST", f"/internal/calls/{call_id}/bookings", json=body)

    async def search(self, business_id: str, query: str, call_id: str | None = None) -> dict:
        return await self._request(
            "POST",
            f"/internal/businesses/{business_id}/knowledge/search",
            json={"query": query, "top_k": 3},
            params={"call_id": call_id} if call_id else None,
            idempotent=True,
        )

    async def request_handoff(self, call_id: str, **body: Any) -> dict:
        return await self._request("POST", f"/internal/calls/{call_id}/request-handoff", json=body)

    async def ai_stopped(self, call_id: str, voice_session_id: str, handoff_id: str) -> dict:
        return await self._request(
            "POST",
            f"/internal/calls/{call_id}/ai-stopped",
            json={"voice_session_id": voice_session_id, "handoff_id": handoff_id},
            idempotent=True,
        )

    async def end_call(self, call_id: str, reason: str) -> dict:
        return await self._request("POST", f"/internal/calls/{call_id}/end", json={"reason": reason}, idempotent=True)
