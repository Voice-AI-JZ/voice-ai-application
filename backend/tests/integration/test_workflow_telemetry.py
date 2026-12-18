"""Telemetry audit AC-B1: every critical workflow reports its success and its failure paths (real Redis + Postgres).

Counters are cumulative for the whole test session, so every assertion is a difference."""

from __future__ import annotations

import uuid
from contextlib import contextmanager

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from opentelemetry import trace
from starlette.websockets import WebSocketDisconnect

from app.config import get_settings
from app.db import create_sync_engine_for
from app.llm.provider import LLMError
from app.main import create_app
from app.models.calls import CallState
from app.models.knowledge import OutboxEvent, OutboxStatus
from app.rag import retrieval
from app.rag.embeddings import MockEmbedder
from app.realtime.channels import busy_key, presence_key
from app.realtime.presence import notify_connection, notify_user
from app.redis_client import make_sync_redis
from app.services import livekit_service
from app.workers import dispatcher
from app.workers.dispatcher import system_gauge_readers
from tests.factories import berlin_day, create_business, seeded_business_id, sync_engine
from tests.helpers import SEED_LOGINS, auth, login
from tests.integration.handoff_support import INTERNAL, new_call, online, request

pytestmark = pytest.mark.usefixtures("seeded", "mock_s3")


@pytest.fixture
def grows(telemetry):
    """`with grows(("metric", {labels}), by=1)`: the counter grows by exactly `by` inside the block."""

    @contextmanager
    def check(*expected: tuple[str, dict], by: int = 1):
        before = [telemetry.counter(name, **labels) for name, labels in expected]
        yield
        after = [telemetry.counter(name, **labels) for name, labels in expected]
        for (name, labels), b, a in zip(expected, before, after, strict=True):
            assert a - b == by, f"{name}{labels}: {b} -> {a}"

    return check


async def _clear(app, pattern: str) -> None:
    for key in await app.state.redis.keys(pattern):
        await app.state.redis.delete(key)


# ---------- sign-in ----------


async def test_sign_in_outcomes(client: httpx.AsyncClient, app, grows, monkeypatch) -> None:
    await _clear(app, "loginfail:*")
    email, password = SEED_LOGINS["business"]

    async def attempt(pw: str) -> int:
        return (
            await client.post("/api/auth/login", json={"email": email, "password": pw, "role": "business"})
        ).status_code

    with grows(("voiceai.auth.logins", {"role": "business", "result": "ok"})):
        assert await attempt(password) == 200
    with grows(("voiceai.auth.logins", {"role": "business", "result": "invalid"})):
        assert await attempt("wrong") == 401
    monkeypatch.setattr(app.state.settings, "login_max_failures", 1)
    with grows(("voiceai.auth.logins", {"role": "business", "result": "locked_out"})):
        assert await attempt(password) == 429
    await _clear(app, "loginfail:*")


# ---------- call start ----------


async def test_call_start_failures_by_reason(client: httpx.AsyncClient, app, grows, monkeypatch) -> None:
    await _clear(app, "ratelimit:*")
    body = {"customerPhoneNumber": "+494066969101", "businessPhoneNumber": "+493023125100"}

    with grows(("voiceai.calls.start_failed", {"reason": "unknown_number"})):
        assert (
            await client.post("/api/calls/start", json={**body, "businessPhoneNumber": "+4930000000"})
        ).status_code == 404

    def not_configured(*_a, **_k):
        raise livekit_service.LiveKitNotConfigured("missing")

    with monkeypatch.context() as m, grows(("voiceai.calls.start_failed", {"reason": "livekit_not_configured"})):
        m.setattr(livekit_service, "customer_token", not_configured)
        assert (await client.post("/api/calls/start", json=body)).status_code == 503

    with monkeypatch.context() as m, grows(("voiceai.calls.start_failed", {"reason": "rate_limited_ip"})):
        m.setattr(app.state.settings, "call_start_limit_per_ip_per_minute", 0)
        assert (await client.post("/api/calls/start", json=body)).status_code == 429

    with monkeypatch.context() as m, grows(("voiceai.calls.start_failed", {"reason": "rate_limited_global"})):
        m.setattr(app.state.settings, "call_start_limit_global_per_minute", 0)
        assert (await client.post("/api/calls/start", json=body)).status_code == 429
    await _clear(app, "ratelimit:*")


async def test_call_start_counts_a_redis_outage(client: httpx.AsyncClient, app, grows, monkeypatch) -> None:
    await _clear(app, "ratelimit:*")
    from app.services import calls as call_service

    real = app.state.redis.pipeline

    class Down:
        async def __aenter__(self):
            raise ConnectionError("redis is down")

        async def __aexit__(self, *exc):
            return False

    async def no_limit(*_a):
        return None

    monkeypatch.setattr("app.api.calls._rate_limit", no_limit)
    monkeypatch.setattr(app.state.redis, "pipeline", lambda *a, **k: Down())
    body = {"customerPhoneNumber": "+494066969101", "businessPhoneNumber": "+493023125100"}
    with grows(("voiceai.calls.start_failed", {"reason": "redis_unavailable"})):
        assert (await client.post("/api/calls/start", json=body)).status_code == 503
    monkeypatch.setattr(app.state.redis, "pipeline", real)
    assert issubclass(call_service.CallStartFailed, Exception)


# ---------- booking ----------


async def test_booking_outcomes_and_span(client: httpx.AsyncClient, app, env, grows, telemetry) -> None:
    owner = auth(await login(client, "business"))
    day = berlin_day(40).isoformat()
    slot = (
        await client.post(
            "/api/business/slots", headers=owner, json={"date": day, "start_time": "09:00", "end_time": "09:30"}
        )
    ).json()
    call_id = await new_call(env, uuid.uuid4().hex)
    body = {
        "slot_id": slot["id"],
        "customer_name": "Erika Muster",
        "customer_email": "erika@example.org",
        "customer_phone": "+4915112345678",
    }
    url = f"/internal/calls/{call_id}/bookings"
    telemetry.clear()
    with grows(("voiceai.bookings", {"action": "book", "by": "ai", "outcome": "ok"})):
        assert (await client.post(url, json=body, headers=INTERNAL)).status_code == 201
    with grows(("voiceai.bookings", {"action": "book", "by": "ai", "outcome": "conflict"})):
        assert (await client.post(url, json=body, headers=INTERNAL)).status_code == 409
    with grows(("voiceai.bookings", {"action": "book", "by": "ai", "outcome": "not_found"})):
        r = await client.post(url, json={**body, "slot_id": str(uuid.uuid4())}, headers=INTERNAL)
        assert r.status_code == 404

    booked, taken, _ = telemetry.finished_spans("booking.book", call_id=call_id)
    assert booked.attributes["booking.outcome"] == "ok" and booked.attributes["slot_id"] == slot["id"]
    assert booked.attributes["business_id"] == seeded_business_id()
    assert taken.attributes["booking.outcome"] == "conflict"
    assert taken.status.status_code != trace.StatusCode.ERROR and not taken.events  # an outcome, not a failure
    assert "Erika" not in str(dict(booked.attributes)) and "4915112345678" not in str(dict(booked.attributes))

    receptionist = auth(env["ids"]["anna"][1])
    path = f"/api/receptionist/businesses/{seeded_business_id()}/slots/{slot['id']}/booking"
    with grows(("voiceai.bookings", {"action": "cancel", "by": "receptionist", "outcome": "ok"})):
        r = await client.delete(path, headers=receptionist)
        assert r.status_code in (200, 204), r.text
    with grows(("voiceai.bookings", {"action": "cancel", "by": "receptionist", "outcome": "not_found"})):
        assert (await client.delete(path, headers=receptionist)).status_code == 404


async def test_a_failed_booking_never_exports_the_caller(client, env, telemetry, monkeypatch) -> None:
    """AC-A5/A6 end to end: a database error inside a booking, with the caller's data as statement parameters."""
    owner = auth(await login(client, "business"))
    slot = (
        await client.post(
            "/api/business/slots",
            headers=owner,
            json={"date": berlin_day(41).isoformat(), "start_time": "10:00", "end_time": "10:30"},
        )
    ).json()
    call_id = await new_call(env, uuid.uuid4().hex)
    engine = sync_engine()
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "ALTER TABLE bookings ADD CONSTRAINT forced_failure CHECK (customer_name <> 'Erika Muster') NOT VALID"
            )
        )
    telemetry.clear()
    failed_requests = telemetry.histogram_count("http.server.request.duration", **{"http.response.status_code": 500})
    try:
        transport = httpx.ASGITransport(app=env["app"])  # nothing escapes to the server any more
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            r = await c.post(
                f"/internal/calls/{call_id}/bookings?note=secret-query",
                headers=INTERNAL,
                json={
                    "slot_id": slot["id"],
                    "customer_name": "Erika Muster",
                    "customer_email": "erika@example.org",
                    "customer_phone": "+4915112345678",
                },
            )
        assert r.status_code == 500
    finally:
        with engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE bookings DROP CONSTRAINT forced_failure"))
        engine.dispose()

    spans = telemetry.finished_spans()
    exported = "".join(
        str(s.status.description) + str(dict(s.attributes)) + str([dict(e.attributes) for e in s.events]) for s in spans
    )
    records = telemetry.log_records()
    exported += "".join(str(r.body) + str(dict(r.attributes or {})) for r in records)
    for personal in ("Erika", "erika@example.org", "4915112345678", "secret-query"):
        assert personal not in exported, personal
    assert "forced_failure" in exported  # still diagnosable

    # AC-A6: exactly one ERROR record with the traceback and the request's trace id.
    failures = [r for r in records if str(r.body).startswith("Unhandled error in POST")]
    [failure] = failures
    server = next(
        s for s in spans if s.kind == trace.SpanKind.SERVER and s.attributes.get("http.route", "").endswith("/bookings")
    )
    assert failure.trace_id == server.context.trace_id and failure.severity_text == "ERROR"
    # What the dashboards and the 5xx alert read: the span's status and the request metric.
    assert server.status.status_code == trace.StatusCode.ERROR
    assert [e.name for e in server.events if e.name == "exception"]
    now = telemetry.histogram_count("http.server.request.duration", **{"http.response.status_code": 500})
    assert now == failed_requests + 1
    assert "IntegrityError" in failure.attributes["exception.stacktrace"]
    [book] = [s for s in spans if s.name == "booking.book"]
    assert book.attributes["booking.outcome"] == "error" and book.status.status_code == trace.StatusCode.ERROR


# ---------- handoff ----------


async def test_handoff_response_times_and_rejections(env, grows, telemetry) -> None:
    client, ravi = env["client"], auth(env["ids"]["ravi"][1])
    await online(env, "ravi")

    call_id = await new_call(env, uuid.uuid4().hex)
    offer = await request(env, call_id, "hi")
    body = {"handoff_id": offer["handoff_id"]}
    before = telemetry.histogram_count("voiceai.handoff.offer_response", outcome="accepted")
    assert (await client.post(f"/api/calls/{call_id}/accept", json=body, headers=ravi)).status_code == 200
    assert telemetry.histogram_count("voiceai.handoff.offer_response", outcome="accepted") == before + 1

    with grows(("voiceai.handoff.rejected", {"transition": "receptionist_not_in_room"})):
        r = await client.post(f"/api/calls/{call_id}/receptionist-ready", json=body, headers=ravi)
        assert r.status_code == 409
    with grows(("voiceai.handoff.rejected", {"transition": "accept"})):
        stale = {"handoff_id": uuid.uuid4().hex}
        assert (await client.post(f"/api/calls/{call_id}/accept", json=stale, headers=ravi)).status_code == 409
    with grows(("voiceai.handoff.rejected", {"transition": "ai_stopped"})):
        r = await client.post(
            f"/internal/calls/{call_id}/ai-stopped",
            headers=INTERNAL,
            json={"voice_session_id": "someone-else", "handoff_id": offer["handoff_id"]},
        )
        assert r.status_code == 409
    await client.post(f"/api/calls/{call_id}/complete", headers=ravi)

    await env["redis"].delete(busy_key(env["ids"]["ravi"][0]))
    second = await new_call(env, uuid.uuid4().hex)
    offer = await request(env, second, "hi")
    before = telemetry.histogram_count("voiceai.handoff.offer_response", outcome="declined")
    r = await client.post(f"/api/calls/{second}/decline", json={"handoff_id": offer["handoff_id"]}, headers=ravi)
    assert r.json() == {"declined": True}
    assert telemetry.histogram_count("voiceai.handoff.offer_response", outcome="declined") == before + 1
    assert telemetry.finished_spans("handoff.decline", call_id=second)
    with grows(("voiceai.handoff.rejected", {"transition": "decline"})):
        await client.post(f"/api/calls/{second}/decline", json={"handoff_id": offer["handoff_id"]}, headers=ravi)


async def test_handoff_without_a_receptionist_is_a_counted_failure(env, grows) -> None:
    call_id = await new_call(env, uuid.uuid4().hex)
    with grows(
        ("voiceai.handoff.failed", {"reason": "none_online_for_language"}),
        ("voiceai.handoff.requests", {"result": "no_receptionist_available"}),
    ):
        assert (await request(env, call_id, "hi"))["status"] == "no_receptionist_available"


# ---------- realtime ----------


async def test_lost_realtime_deliveries_are_counted(env, app, grows) -> None:
    redis = env["redis"]
    with grows(("voiceai.realtime.deliveries", {"kind": "user_event", "result": "offline"})):
        assert await notify_user(redis, uuid.uuid4().hex, {"type": "x"}) == 0
    with grows(("voiceai.realtime.deliveries", {"kind": "offer", "result": "no_process"})):
        await notify_connection(redis, "dead-process", "conn", {"type": "handoff.offered"})
    with grows(("voiceai.realtime.deliveries", {"kind": "offer", "result": "delivered"})):
        await notify_connection(redis, app.state.process_id, "conn", {"type": "handoff.offered"})


def test_websocket_rejections_and_close_reasons(grows, telemetry) -> None:
    with TestClient(create_app(get_settings())) as tc:
        with grows(("voiceai.ws.rejected", {"reason": "missing_ticket"})):
            with tc.websocket_connect("/ws") as ws, pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        with grows(("voiceai.ws.rejected", {"reason": "invalid_ticket"})):
            with tc.websocket_connect("/ws?ticket=bogus") as ws, pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        email, password = SEED_LOGINS["receptionist"]
        token = tc.post("/api/auth/login", json={"email": email, "password": password, "role": "receptionist"}).json()
        headers = auth(token["access_token"])

        def ticket() -> str:
            return tc.post("/api/realtime/ticket", headers=headers).json()["ticket"]

        with grows(("voiceai.ws.closed", {"role": "receptionist", "reason": "client"})):
            with tc.websocket_connect(f"/ws?ticket={ticket()}") as ws:
                ws.receive_json()
        with grows(("voiceai.ws.closed", {"role": "receptionist", "reason": "protocol"})):
            with tc.websocket_connect(f"/ws?ticket={ticket()}") as ws:
                ws.receive_json()
                ws.send_text("not json")
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()
    assert telemetry.histogram_count("voiceai.event_loop.lag") >= 0


async def test_background_loops_beat(app, telemetry) -> None:
    import asyncio

    for _ in range(50):
        tasks = {p.attributes["task"] for p in telemetry.metric_points("voiceai.background.last_success_age")}
        if {"deadline_sweeper", "realtime_subscriber"} <= tasks:  # the reaper first beats after its interval
            return
        await asyncio.sleep(0.1)
    raise AssertionError(tasks)


# ---------- knowledge search ----------


class BrokenLLM:
    model_name = "broken"

    async def complete_text(self, *_a, **_k):
        raise LLMError("quota")

    async def complete_json(self, *_a, **_k):
        raise LLMError("quota")


class BrokenEmbedder(MockEmbedder):
    async def aembed_texts(self, texts):
        raise RuntimeError("embedding service is down")


async def test_knowledge_search_outcomes(client, app, grows, telemetry) -> None:
    business = create_business(["en"])
    internal = f"/internal/businesses/{business['business_id']}/knowledge/search"
    before = telemetry.histogram_count("voiceai.rag.search_duration", caller="voice")
    with grows(("voiceai.rag.searches", {"caller": "voice", "outcome": "empty"})):
        assert (await client.post(internal, json={"query": "warranty"}, headers=INTERNAL)).json()["passages"] == []
    assert telemetry.histogram_count("voiceai.rag.search_duration", caller="voice") == before + 1

    owner = auth(await login(client, "business"))
    with grows(("voiceai.rag.searches", {"caller": "business"})):
        assert (
            await client.post("/api/business/knowledge/search", json={"query": "boiler"}, headers=owner)
        ).status_code == 200

    with grows(("voiceai.rag.searches", {"caller": "voice", "outcome": "error"})), pytest.raises(RuntimeError):
        async with app.state.sessionmaker() as session:
            await retrieval.search(
                session, BrokenEmbedder(), BrokenLLM(), uuid.UUID(business["business_id"]), "price", caller="voice"
            )


async def test_silent_llm_fallbacks_are_counted(grows) -> None:
    passage = retrieval.Passage(
        chunk_id="c", document_id="d", filename="f", heading=None, page=None, content="t", score=1.0, sources=[]
    )
    candidate = retrieval._Candidate(uuid.uuid4(), uuid.uuid4(), "f", None, None, "t")
    with grows(
        ("voiceai.rag.llm_failures", {"operation": "rerank"}), ("voiceai.rag.llm_failures", {"operation": "answer"})
    ):
        assert await retrieval._rerank(BrokenLLM(), "q", [candidate]) == [candidate]
        assert await retrieval._answer(BrokenLLM(), "q", [passage]) == retrieval.NOT_FOUND_ANSWER


# ---------- documents ----------


async def test_document_upload_and_delete_outcomes(client, app, grows, monkeypatch) -> None:
    owner = auth(await login(client, "business"))

    async def upload(name: str, data: bytes):
        return await client.post("/api/business/documents", files={"file": (name, data)}, headers=owner)

    with grows(("voiceai.documents.uploads", {"outcome": "stored"})):
        document = (await upload("telemetry.md", b"# Fees\n\nA visit costs 49 EUR.")).json()
    with grows(("voiceai.documents.uploads", {"outcome": "rejected_type"})):
        assert (await upload("virus.exe", b"MZ")).status_code == 415
    with monkeypatch.context() as m, grows(("voiceai.documents.uploads", {"outcome": "rejected_size"})):
        m.setattr(app.state.settings, "max_upload_mb", 0)
        assert (await upload("big.md", b"x" * 200_000)).status_code == 413
    with monkeypatch.context() as m, grows(("voiceai.documents.uploads", {"outcome": "storage_failed"})):

        def unavailable(*_a, **_k):
            raise OSError("s3 unavailable")

        m.setattr(app.state.storage, "put_object", unavailable)
        assert (await upload("telemetry2.md", b"# x\n\ny")).status_code == 500
    with grows(("voiceai.documents.deleted", {})):
        assert (await client.delete(f"/api/business/documents/{document['id']}", headers=owner)).status_code == 204


# ---------- system gauges (dispatcher) ----------


async def test_system_gauges_read_the_live_state(env, app) -> None:
    engine = create_sync_engine_for(get_settings())
    redis = make_sync_redis(get_settings().redis_url)
    read = system_gauge_readers(engine, redis)
    try:
        for key in redis.scan_iter("presence:*"):
            redis.delete(key)
        for key in redis.scan_iter("busy:*"):
            redis.delete(key)
        redis.delete("ingestion")

        calls = read.calls_by_state()
        assert set(calls) == {s.value for s in CallState if s != CallState.ended}  # zeros included
        await new_call(env, uuid.uuid4().hex)
        assert sum(read.calls_by_state().values()) == sum(calls.values()) + 1

        assert read.receptionists_by_state() == {"online": 0, "busy": 0}
        redis.set(presence_key("r1"), "{}", ex=30)
        redis.set(presence_key("r2"), "{}", ex=30)
        redis.set(busy_key("r1"), "c:h", ex=30)
        assert read.receptionists_by_state() == {"online": 2, "busy": 1}

        assert read.queue_depth() == 0
        redis.lpush("ingestion", "task", "task")
        assert read.queue_depth() == 2

        failed = read.outbox_failed()
        with engine.begin() as conn:
            conn.execute(
                sa.insert(OutboxEvent).values(
                    id=uuid.uuid4(),
                    event_type="unit.test",
                    aggregate_id=uuid.uuid4(),
                    payload={},
                    status=OutboxStatus.failed,
                )
            )
        assert read.outbox_failed() == failed + 1
    finally:
        with engine.begin() as conn:
            conn.execute(sa.delete(OutboxEvent).where(OutboxEvent.event_type == "unit.test"))
        redis.delete("ingestion", presence_key("r1"), presence_key("r2"), busy_key("r1"))
        engine.dispose()
        redis.close()


def test_system_gauges_survive_an_outage() -> None:
    """AC-B3: an unreachable database or Redis yields no value; it never raises on the export thread."""
    engine = sa.create_engine("postgresql+psycopg://x:x@127.0.0.1:1/x", connect_args={"connect_timeout": 1})
    redis = make_sync_redis("redis://127.0.0.1:1/0")
    read = system_gauge_readers(engine, redis)
    assert read.outbox_pending() is None and read.calls_by_state() is None
    assert read.queue_depth() is None and read.receptionists_by_state() is None


def test_dispatcher_queue_name_matches_celery() -> None:
    from app.workers.celery_app import INGESTION_QUEUE

    assert dispatcher.INGESTION_QUEUE_NAME == INGESTION_QUEUE


# ---------- health endpoint ----------


@pytest.mark.parametrize("state", ["starting", "ok", "failing"])
async def test_health_reports_telemetry_without_depending_on_it(client, monkeypatch, state: str) -> None:
    from app.telemetry import health

    monkeypatch.setattr(health.current, "state", lambda: state)
    response = await client.get("/api/health")
    assert response.status_code == 200 and response.json()["telemetry"] == state


async def test_health_reports_telemetry_off(client, monkeypatch) -> None:
    monkeypatch.setattr("app.api.health.current_telemetry", lambda: None)
    assert (await client.get("/api/health")).json()["telemetry"] == "off"


# ---------- ingestion ----------


def test_ingestion_engine_produces_query_spans(telemetry, monkeypatch) -> None:
    """The worker's engine was the only one without instrumentation: database time was invisible in document traces."""
    from app.workers import ingestion

    ingestion.default_deps.cache_clear()
    deps = ingestion.default_deps()
    telemetry.clear()
    with trace.get_tracer("test").start_as_current_span("unit.ingestion"), deps.engine.connect() as conn:
        conn.execute(sa.text("SELECT 42"))
    deps.engine.dispose()
    ingestion.default_deps.cache_clear()
    assert [s for s in telemetry.finished_spans() if s.name.startswith("SELECT")]


# ---------- labels ----------


ALLOWED_LABELS = {
    "reason",
    "previous_state",
    "result",
    "outcome",
    "how",
    "kind",
    "acted",
    "event",
    "role",
    "event_type",
    "stage",
    "tool",
    "transition",
    "detected_via",
    "state",
    "action",
    "by",
    "caller",
    "operation",
    "task",
    "provider",
    "recoverable",
}


def test_domain_metrics_have_bounded_labels(telemetry) -> None:
    """Runs against everything the session recorded: no ids, numbers, e-mail addresses or free text as label values."""
    import re

    data = telemetry.reader.get_metrics_data()
    seen = 0
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                if not metric.name.startswith("voiceai."):
                    continue
                for point in metric.data.data_points:
                    seen += 1
                    assert set(point.attributes) <= ALLOWED_LABELS, (metric.name, dict(point.attributes))
                    for value in point.attributes.values():
                        assert isinstance(value, bool) or re.fullmatch(
                            r"[A-Za-z][A-Za-z0-9_.:\- ]{0,48}", str(value)
                        ), (metric.name, value)
                        assert not re.search(r"[0-9a-f]{8}-?[0-9a-f]{4}", str(value)), (metric.name, value)
    assert seen > 20
