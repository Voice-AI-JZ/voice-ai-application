"""Unexpected exceptions: one logged 500 that a browser can read, and a broken connection only when unavoidable."""

from __future__ import annotations

import logging

import httpx
import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from opentelemetry import trace

from app.config import get_settings
from app.errors import UNEXPECTED_ERROR, HandleUnhandledErrors, install_error_handlers
from app.main import create_app

ORIGIN = "https://app.voiceai.example.com"


@pytest.fixture
async def client():
    app = FastAPI()
    install_error_handlers(app)
    app.add_middleware(CORSMiddleware, allow_origins=[ORIGIN], allow_methods=["*"], allow_headers=["*"])

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret detail")

    @app.get("/half")
    async def half():
        async def body():
            yield b"first part"
            raise RuntimeError("broke off")

        return StreamingResponse(body())

    # raise_app_exceptions: whatever reached the server would surface here as an exception
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        yield c


async def test_the_response_is_readable_and_tells_nothing(client, caplog) -> None:
    caplog.set_level(logging.ERROR, logger="app.errors")
    response = await client.get("/boom?ticket=s3cret", headers={"Origin": ORIGIN})
    assert response.status_code == 500 and response.json() == {"detail": UNEXPECTED_ERROR}
    assert response.headers["access-control-allow-origin"] == ORIGIN  # else the browser hides the response
    [record] = caplog.records
    assert record.getMessage() == "Unhandled error in GET /boom" and record.exc_info[0] is RuntimeError


async def test_a_response_already_under_way_is_broken_off(client) -> None:
    with pytest.raises(RuntimeError, match="broke off"):
        await client.get("/half")


async def test_websocket_errors_still_reach_the_server() -> None:
    async def failing(scope, receive, send):
        raise RuntimeError("socket handler failed")

    with pytest.raises(RuntimeError):
        await HandleUnhandledErrors(failing)({"type": "websocket", "path": "/ws"}, None, None)


async def test_the_span_keeps_the_exception(telemetry) -> None:
    async def failing(scope, receive, send):
        raise RuntimeError("why")

    sent = []

    async def send(message):
        sent.append(message)

    with trace.get_tracer("test").start_as_current_span("unit.unhandled"):
        await HandleUnhandledErrors(failing)({"type": "http", "method": "GET", "path": "/x"}, None, send)
    [span] = telemetry.finished_spans("unit.unhandled")
    assert [e.attributes["exception.type"] for e in span.events if e.name == "exception"] == ["RuntimeError"]
    assert sent[0]["status"] == 500


def test_cors_is_outside_the_error_handler_in_the_real_app() -> None:
    order = [m.cls.__name__ for m in create_app(get_settings()).user_middleware]  # outermost first
    assert order.index("CORSMiddleware") < order.index("HandleUnhandledErrors")
