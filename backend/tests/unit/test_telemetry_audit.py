"""Telemetry audit (docs/plan/telemetry-audit.md): text scrubbing, metric identity, noise, export health, heartbeats and
the voice session observer."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics.export import MetricExportResult
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.sampling import Decision

from app.config import parse_secrets_file
from app.telemetry import health, runtime
from app.telemetry.redaction import SECRET_KEY, redact_attributes, scrub_text
from app.telemetry.setup import PER_CALL_LABELS, WorkflowRootSampler, _Forward, metric_views
from app.telemetry.usage import record_error, record_usage
from app.workers.voice_agent.agent import SessionObserver, TranscriptRecorder
from app.workers.voice_agent.api_client import InternalApi, InternalApiError

REPO = Path(__file__).resolve().parents[3]


# ---------- AC-A4 / AC-A5: redaction ----------


@pytest.mark.parametrize(
    "key",
    [
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.token.type",
        "gen_ai.request.max_tokens",
        "lk.prompt_tokens",
        "microphone.state",
    ],
)
def test_token_counts_and_labels_are_kept(key: str) -> None:
    assert redact_attributes({key: 7}) is None


@pytest.mark.parametrize(
    "key",
    [
        "token",
        "x_internal_token",
        "http.request.header.x-internal-token",
        "access_token",
        "customer_phone",
        "phone_number",
        "api_key",
        "apikey",
        "authorization",
        "db.password",
        "client_secret",
        "set-cookie",
        "credentials",
    ],
)
def test_credential_keys_are_redacted(key: str) -> None:
    assert redact_attributes({key: "v"}) in ({key: "[redacted]"}, {})  # masked, or on the list that is dropped


def test_alloy_uses_the_same_secret_expression() -> None:
    """A pattern that differs between the two would redact in one place and leak (or merge metric series) in the other."""
    config = (REPO / "deploy" / "helm" / "voiceai" / "files" / "config.alloy").read_text(encoding="utf-8")
    patterns = [p.replace("\\\\", "\\") for p in re.findall(r'pattern\s*=\s*"((?:[^"\\]|\\.)*)"', config)]
    assert SECRET_KEY.pattern in patterns


@pytest.mark.parametrize(
    ("text", "gone", "kept"),
    [
        ("duplicate key value\nDETAIL:  Key (email)=(erika@example.org) already exists.", "erika", "Key (email)="),
        ("DETAIL:  Key (lower(name), phone)=(Max, +49 151 1) already exists.", "Max", "already exists"),
        ("DETAIL:  Failing row contains (1, Erika Muster, +4915112345678).", "Erika", "Failing row contains"),
        (
            "[SQL: INSERT INTO b VALUES (%s)]\n[parameters: ('Erika Muster', \"x]y\")]\n(Background on this error at: u)",
            "Erika",
            "INSERT INTO b",
        ),
        ("call from +49 151 2345678 failed", "2345678", "call from [phone] failed"),
        ("no account for max.muster+x@example.co.uk here", "max.muster", "no account for [email] here"),
        ("Authorization: Bearer abc.def-ghi123456", "abc.def", "Bearer [redacted]"),
        ("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln rejected", "eyJ", "rejected"),
        ("GET /ws?ticket=s3cr3t-ticket HTTP/1.1", "s3cr3t", "ticket=[redacted]"),
        (
            'HTTP Request: GET http://api:8000/internal/x?call_id=1&q=heizung "HTTP/1.1 200 OK"',
            "heizung",
            'http://api:8000/internal/x "HTTP/1.1 200 OK"',
        ),
        ("connect postgresql://app:pa55w0rd@db-1.example.internal/db", "pa55w0rd", "db-1.example.internal/db"),
        ("Incorrect API key provided: sk-proj-abcdefgh12345678", "abcdefgh", "Incorrect API key provided"),
    ],
)
def test_text_is_scrubbed_but_stays_readable(text: str, gone: str, kept: str) -> None:
    out = scrub_text(text)
    assert gone not in out and kept in out


@pytest.mark.parametrize(
    "text",
    [
        "LiveKit participant_left in call-641faae9-cbc2-4d19-bd89-dd4c57c3ace8: scheduled: agent left",
        "2026-12-01T07:00:00+00:00 retry in 2.0s",
        "openai.APIConnectionError: Connection error.",
        "Outbox dispatcher started (poll every 1.0s)",
        "slots on 2026-12-03 09:00-09:30",
    ],
)
def test_ordinary_messages_are_untouched(text: str) -> None:
    assert scrub_text(text) == text


def test_log_records_and_span_errors_are_scrubbed(telemetry) -> None:
    with trace.get_tracer("test").start_as_current_span("unit.scrub") as span:
        try:
            raise ValueError("row for erika@example.org, phone +49 151 2345678")
        except ValueError as exc:
            logging.getLogger("voiceai.test").exception("failed for %s", "erika@example.org", extra={"who": "a@b.de"})
            span.record_exception(exc)
            span.set_status(trace.StatusCode.ERROR, str(exc))
    [finished] = telemetry.finished_spans("unit.scrub")
    [record] = [r for r in telemetry.log_records() if str(r.body).startswith("failed for")]
    exported = str(finished.status.description) + str([dict(e.attributes) for e in finished.events])
    exported += str(record.body) + str(dict(record.attributes))
    assert "erika" not in exported and "2345678" not in exported and "a@b.de" not in exported
    assert record.body == "failed for [email]" and finished.status.status_code == trace.StatusCode.ERROR
    assert "ValueError" in record.attributes["exception.stacktrace"]


def test_conversations_written_to_the_global_logger_provider_are_not_exported(telemetry) -> None:
    """LiveKit emits every turn of a call as an OpenTelemetry log record through the global logger provider when the
    session ends. Ours must not be reachable that way, or transcripts end up in Loki."""
    from livekit.agents.telemetry import traces as livekit_traces
    from opentelemetry._logs import LogRecord, get_logger_provider

    provider = livekit_traces._cloud.logger_provider or get_logger_provider()  # exactly how LiveKit picks it
    assert provider is not telemetry.state.logger_provider
    provider.get_logger("chat_history").emit(
        LogRecord(body="chat item", attributes={"chat_item.message.content": "my name is Erika Muster"})
    )
    assert not [r for r in telemetry.log_records() if r.body == "chat item"]
    assert redact_attributes({"chat_item.message.content": "x", "chat_item.role": "user"}) == {}


def test_long_tracebacks_keep_the_innermost_frames() -> None:
    text = "outermost\n" + "x" * 40_000 + "\ninnermost: the cause"
    out = redact_attributes({"exception.stacktrace": text})["exception.stacktrace"]
    assert len(out) < 20_000 and out.endswith("innermost: the cause")


# ---------- AC-A2 / AC-A3: identity and series ----------


def test_livekit_metrics_lose_their_per_call_labels(telemetry) -> None:
    labels = {"job_id": "AJ_1", "room_id": "RM_1", "model_name": "nova-3"}
    meter = metrics.get_meter("livekit-agents-test")
    meter.create_counter("lk.agents.usage.test_seconds", unit="s").add(1, labels)
    meter.create_histogram("lk.agents.turn.test_latency", unit="s").record(0.4, labels)
    meter.create_histogram("gen_ai.client.token.usage", unit="{token}").record(
        12, {**labels, "gen_ai.token.type": "input"}
    )
    for name in ("lk.agents.usage.test_seconds", "lk.agents.turn.test_latency"):
        [point] = telemetry.metric_points(name)  # exactly one stream: no instrument matches two views
        assert dict(point.attributes) == {"model_name": "nova-3"}
    [point] = telemetry.metric_points("gen_ai.client.token.usage")
    assert dict(point.attributes) == {"model_name": "nova-3", "gen_ai.token.type": "input"}
    assert "job_id" not in PER_CALL_LABELS and "call" in PER_CALL_LABELS
    assert len(metric_views()) == 3


@pytest.mark.parametrize(
    ("kind", "kept"),
    [
        (trace.SpanKind.CLIENT, False),
        (trace.SpanKind.INTERNAL, True),
        (trace.SpanKind.SERVER, True),
        (trace.SpanKind.CONSUMER, True),
    ],
)
def test_background_polls_do_not_become_traces(kind, kept: bool) -> None:
    result = WorkflowRootSampler(1.0).should_sample(None, 1, "ZRANGEBYSCORE", kind)
    assert (result.decision != Decision.DROP) is kept


async def test_client_spans_inside_a_workflow_are_kept(telemetry, app) -> None:
    with trace.get_tracer("test").start_as_current_span("unit.workflow") as span:
        await app.state.redis.ping()
        trace_id = span.context.trace_id
    await app.state.redis.ping()  # outside any workflow
    pings = [s for s in telemetry.finished_spans() if s.name == "PING"]
    assert [s for s in pings if s.context.trace_id == trace_id]
    assert all(s.parent is not None for s in pings)


# ---------- AC-A6: uvicorn errors ----------


def test_only_uvicorn_errors_are_forwarded() -> None:
    seen: list[str] = []
    target = logging.Handler()
    target.emit = lambda record: seen.append(record.getMessage())  # type: ignore[method-assign]
    forward = _Forward(target)
    for level, message in (
        (logging.INFO, '1.2.3.4 - "WebSocket /ws?ticket=abc" [accepted]'),
        (logging.ERROR, "Exception in ASGI application\n"),
        (logging.ERROR, "Application startup failed. Exiting."),
    ):
        record = logging.LogRecord("uvicorn.error", level, __file__, 1, message, None, None)
        if record.levelno >= forward.level:
            forward.handle(record)
    assert seen == ["Application startup failed. Exiting."]


# ---------- AC-A7: Celery children ----------


def test_celery_child_flushes_telemetry_when_it_stops(monkeypatch) -> None:
    import app.telemetry as package
    from app.workers import celery_app

    calls = []
    monkeypatch.setattr(package, "shutdown", lambda: calls.append("shutdown"))
    celery_app.worker_process_shutdown.send(sender=None)
    assert calls == ["shutdown"]


# ---------- AC-B2: export health ----------


def test_export_health_reports_transitions_once(caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.telemetry.health")
    state = health.ExportHealth()
    assert state.state() == "starting"
    for signal, ok in (
        ("traces", True),
        ("metrics", True),
        ("metrics", False),
        ("metrics", False),
        ("logs", True),
        ("metrics", True),
        ("traces", True),
    ):
        state.record(signal, ok)
    assert state.state() == "ok"
    messages = [r.getMessage() for r in caplog.records]
    assert messages == [
        "Telemetry export working",
        "Telemetry export failing (metrics): check the collector",
        "Telemetry export recovered",
    ]


@pytest.mark.parametrize(
    ("result", "expected"),
    [(SpanExportResult.SUCCESS, "ok"), (SpanExportResult.FAILURE, "failing"), (MetricExportResult.SUCCESS, "ok")],
)
def test_export_outcome_is_taken_from_the_result(monkeypatch, result, expected: str) -> None:
    monkeypatch.setattr(health, "current", health.ExportHealth())
    assert health._observed("traces", lambda: result) is result
    assert health.current.state() == expected


def test_a_raising_exporter_counts_as_failing(monkeypatch) -> None:
    monkeypatch.setattr(health, "current", health.ExportHealth())

    def boom():
        raise OSError("no route to host")

    with pytest.raises(OSError):
        health._observed("logs", boom)
    assert health.current.state() == "failing"


def test_a_process_without_a_collector_notices() -> None:
    """End to end in a fresh process: real exporters, nothing listening, the service keeps working and says so."""
    code = """
from app.config import Settings
from app.telemetry import configure, health
state = configure("api", Settings(_env_file=None, otel_exporter_otlp_endpoint="http://127.0.0.1:9"))
from opentelemetry import trace
with trace.get_tracer("t").start_as_current_span("x"):
    pass
state.force_flush(5.0)
print(state.enabled, health.current.state(), flush=True)
import os
os._exit(0)
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["OTEL_EXPORTER_OTLP_TIMEOUT"] = "1"
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO / "backend",
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert out.stdout.split() in (["True", "failing"], ["True", "starting"])  # starting: the export is still retrying


# ---------- AC-B1 / AC-B3: heartbeats and process metrics ----------


def test_heartbeats_expose_loops_that_only_fail(telemetry) -> None:
    beats = runtime.Heartbeats()
    before = telemetry.counter("voiceai.background.errors", task="unit_loop")
    beats.failed("unit_loop")
    assert telemetry.counter("voiceai.background.errors", task="unit_loop") == before + 1
    first = beats.ages()["unit_loop"]
    beats.failed("unit_loop")
    assert beats.ages()["unit_loop"] >= first  # a failure does not reset the age
    beats.beat("unit_loop")
    assert beats.ages()["unit_loop"] < 1
    beats.stopped("unit_loop")
    assert "unit_loop" not in beats.ages()


def test_process_metrics_are_reported(telemetry) -> None:
    [memory] = telemetry.metric_points("process.memory.usage")
    assert memory.value > 10_000_000
    assert {p.attributes["cpu.mode"] for p in telemetry.metric_points("process.cpu.time")} == {"user", "system"}


async def test_event_loop_lag_sees_a_blocked_loop(telemetry) -> None:
    task = asyncio.create_task(runtime.monitor_event_loop(interval_s=0.05))
    await asyncio.sleep(0.02)
    import time

    time.sleep(0.4)  # noqa: ASYNC251 - blocking the loop is the point
    await asyncio.sleep(0.1)
    task.cancel()
    points = telemetry.metric_points("voiceai.event_loop.lag")
    assert max(p.max for p in points) >= 0.25


# ---------- AC-B1: OpenAI usage ----------


def test_openai_usage_and_errors(telemetry) -> None:
    record_usage("answer", SimpleNamespace(prompt_tokens=120, completion_tokens=30))
    record_usage("embed_query", SimpleNamespace(prompt_tokens=8, total_tokens=8))
    record_usage("embed_query", None)  # AC-B3: a provider object without usage must not raise
    assert telemetry.counter("voiceai.openai.tokens", operation="answer", kind="input") >= 120
    assert telemetry.counter("voiceai.openai.tokens", operation="answer", kind="output") >= 30
    assert telemetry.counter("voiceai.openai.tokens", operation="embed_query", kind="input") >= 8
    record_error("rerank", TimeoutError("secret text"))
    assert telemetry.counter("voiceai.openai.errors", operation="rerank", kind="TimeoutError") >= 1


# ---------- AC-B1: voice session ----------


class FakeSession:
    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}

    def on(self, event: str, handler) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def emit(self, event: str, payload) -> None:
        for handler in self.handlers[event]:
            handler(payload)


@pytest.mark.parametrize(
    ("type_", "provider", "recoverable"),
    [("stt_error", "stt", True), ("llm_error", "llm", False), ("tts_error", "tts", False), ("weird", "other", False)],
)
def test_provider_errors_are_counted_without_their_text(telemetry, type_, provider, recoverable) -> None:
    labels = {"provider": provider, "recoverable": recoverable}
    before = telemetry.counter("voiceai.voice.provider_errors", **labels)
    session = FakeSession()
    with trace.get_tracer("test").start_as_current_span(f"unit.voice.{type_}") as span:
        SessionObserver("call-1", span, 0.0).attach(session)
        cause = RuntimeError("the caller said: my name is Erika")
        session.emit("error", SimpleNamespace(error=SimpleNamespace(type=type_, recoverable=recoverable, error=cause)))
    assert telemetry.counter("voiceai.voice.provider_errors", **labels) == before + 1
    [finished] = telemetry.finished_spans(f"unit.voice.{type_}")
    [event] = [e for e in finished.events if e.name == "voice.provider_error"]
    assert event.attributes["error.type"] == "RuntimeError"
    logs = str([r.body for r in telemetry.log_records()])
    assert "Erika" not in str(dict(event.attributes)) and "my name is" not in logs


def test_session_close_on_error_is_visible(telemetry) -> None:
    before = telemetry.counter("voiceai.voice.sessions_closed", reason="error")
    session = FakeSession()
    with trace.get_tracer("test").start_as_current_span("unit.voice.close") as span:
        SessionObserver("call-2", span, 0.0).attach(session)
        session.emit("close", SimpleNamespace(reason=SimpleNamespace(value="error"), error=None))
    assert telemetry.counter("voiceai.voice.sessions_closed", reason="error") == before + 1
    [finished] = telemetry.finished_spans("unit.voice.close")
    assert finished.status.status_code == trace.StatusCode.ERROR
    assert any("caller hears nothing" in str(r.body) and r.severity_text == "ERROR" for r in telemetry.log_records())


def test_first_audio_is_recorded_once(telemetry) -> None:
    import time

    before = telemetry.histogram_count("voiceai.voice.first_audio")
    session = FakeSession()
    with trace.get_tracer("test").start_as_current_span("unit.voice.audio") as span:
        SessionObserver("call-3", span, time.perf_counter() - 2.0).attach(session)
        for state in ("listening", "speaking", "listening", "speaking"):
            session.emit("agent_state_changed", SimpleNamespace(new_state=state))
    assert telemetry.histogram_count("voiceai.voice.first_audio") == before + 1
    [finished] = telemetry.finished_spans("unit.voice.audio")
    assert finished.attributes["voice.first_audio_s"] >= 2.0


@respx.mock
async def test_api_retries_and_dropped_transcripts_are_counted(telemetry, monkeypatch) -> None:
    monkeypatch.setattr("app.workers.voice_agent.api_client.RETRY_DELAYS_S", (0, 0))
    respx.post(url__regex=r".*/transcript").mock(return_value=httpx.Response(503, json={"detail": "x"}))
    retries = telemetry.counter("voiceai.voice.api_retries", operation="transcript")
    dropped = telemetry.counter("voiceai.voice.transcript_dropped")
    api = InternalApi("http://backend.test", "secret")
    with pytest.raises(InternalApiError):
        await api.add_transcript("c", 0, "agent", "hi", None)
    assert telemetry.counter("voiceai.voice.api_retries", operation="transcript") == retries + 2

    recorder = TranscriptRecorder(api, "c")
    recorder.on_item(SimpleNamespace(item=SimpleNamespace(role="assistant", text_content="hello")))
    await recorder.flush()
    await api.aclose()
    assert telemetry.counter("voiceai.voice.transcript_dropped") == dropped + 1


# ---------- secrets file ----------


def test_prose_and_shell_exports_in_the_secrets_file_are_ignored(tmp_path) -> None:
    path = tmp_path / "secrets.txt"
    path.write_text(
        "AWS_REGION= eu-central-1\n"
        "Hey take this, https://x/otlp , glc_abc== and the variables below\n"
        'export OTEL_EXPORTER_OTLP_ENDPOINT="https://otlp-gateway"\n'
        'GRAFANA_CLOUD_INSTANCE_ID="42"\n',
        encoding="utf-8",
    )
    assert parse_secrets_file(path) == {"AWS_REGION": "eu-central-1", "GRAFANA_CLOUD_INSTANCE_ID": "42"}
