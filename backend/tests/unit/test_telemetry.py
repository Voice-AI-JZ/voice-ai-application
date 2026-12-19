"""Telemetry building blocks (AC-T1, AC-T3): resource identity, redaction, log correlation, context carriers."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from opentelemetry import trace

from app.config import Settings
from app.telemetry import context as tctx
from app.telemetry.redaction import redact_attributes, strip_query
from app.telemetry.setup import TraceFormatter, build_resource, metric_views, parse_headers

BACKEND_DIR = Path(__file__).resolve().parents[2]


def test_resource_identifies_service_process_and_environment(monkeypatch) -> None:
    monkeypatch.setenv("K8S_POD_NAME", "voiceai-api-7c9-x2")
    monkeypatch.setenv("K8S_NAMESPACE", "staging")
    monkeypatch.setenv("K8S_NODE_NAME", "ip-10-20-1-5.eu-central-1.compute.internal")
    monkeypatch.setenv("APP_GIT_SHA", "0123456789abcdef0123")
    settings = Settings(
        _env_file=None, app_env="production", deployment_environment="staging", app_release="r42-0123456"
    )
    attrs = dict(build_resource("voiceai-api", settings).attributes)
    assert attrs["service.name"] == "voiceai-api" and attrs["service.namespace"] == "voiceai"
    assert attrs["service.version"] == "r42-0123456" and attrs["vcs.ref.head.revision"] == "0123456789abcdef0123"
    instance = attrs["service.instance.id"]
    assert instance.startswith(f"voiceai-api-7c9-x2:{os.getpid()}:")  # several processes share one pod
    again = build_resource("voiceai-api", settings).attributes["service.instance.id"]
    assert again != instance  # AC-A2: pids repeat after a container restart, the identity must not
    assert attrs["deployment.environment"] == "staging" and attrs["cloud.platform"] == "aws_eks"
    assert attrs["k8s.namespace.name"] == "staging" and attrs["k8s.node.name"].startswith("ip-10-20-1-5")


def test_resource_without_kubernetes_or_release(monkeypatch) -> None:
    for name in ("K8S_POD_NAME", "K8S_NAMESPACE", "K8S_NODE_NAME", "APP_GIT_SHA"):
        monkeypatch.delenv(name, raising=False)
    local = dict(build_resource("voiceai-api", Settings(_env_file=None, deployment_environment="local")).attributes)
    assert local["deployment.environment"] == "local" and "k8s.namespace.name" not in local
    assert local["service.version"] and "vcs.ref.head.revision" not in local


def test_otlp_headers_follow_the_env_syntax() -> None:
    assert parse_headers("Authorization=Basic%20abc,X-Scope-OrgID=1") == {
        "Authorization": "Basic abc",
        "X-Scope-OrgID": "1",
    }
    assert parse_headers("") is None and parse_headers("garbage") is None


def test_seconds_histograms_get_second_buckets() -> None:
    view = metric_views()[0]
    assert (
        view._instrument_unit == "s"
        and 0.005 in view._aggregation._boundaries
        and 1800.0 in view._aggregation._boundaries
    )


def test_redaction_drops_pii_and_secrets_but_keeps_ids() -> None:
    redacted = redact_attributes(
        {
            "call_id": "abc",
            "url.full": "http://api/ws?ticket=SECRET",
            "url.query": "ticket=SECRET",
            "http.target": "/ws?ticket=SECRET",
            "lk.pii.room_name": "call-1",
            "gen_ai.input.messages": "[...]",
            "enduser.id": "u1",
            "x_internal_token": "tok",
            "customer_phone": "+49...",
            "http.request.header.authorization": "Bearer x",
            "db.query.text": "SELECT 1",
            "chunks.count": 3,
        }
    )
    assert redacted == {
        "call_id": "abc",
        "url.full": "http://api/ws",
        "http.target": "/ws",
        "x_internal_token": "[redacted]",
        "customer_phone": "[redacted]",
        "db.query.text": "SELECT 1",
        "chunks.count": 3,
    }
    assert redact_attributes({"call_id": "abc", "url.full": "http://api/x"}) is None  # nothing to change
    assert strip_query("http://h/p?a=1#f") == "http://h/p" and strip_query("http://h/p") == "http://h/p"
    long = redact_attributes({"db.query.text": "x" * 5000})
    assert len(long["db.query.text"]) == 2049


def test_spans_and_logs_are_redacted_and_correlated(telemetry) -> None:
    tracer = trace.get_tracer("test")
    with tracer.start_as_current_span("unit.redaction", attributes={"url.query": "ticket=1", "lk.pii.x": "y"}) as s:
        logging.getLogger("voiceai.test").warning("hello %s", "world", extra={"call_id": "c-1", "api_key": "k"})
        trace_id, span_id = s.context.trace_id, s.context.span_id
    [span] = telemetry.finished_spans("unit.redaction")
    assert "url.query" not in span.attributes and "lk.pii.x" not in span.attributes
    [record] = [r for r in telemetry.log_records() if r.body == "hello world"]
    assert record.trace_id == trace_id and record.span_id == span_id  # AC-T3: log ↔ trace correlation
    assert record.attributes["call_id"] == "c-1" and record.attributes["api_key"] == "[redacted]"
    assert record.severity_text == "WARN"  # OpenTelemetry severity names (WARN / ERROR / FATAL), used by the dashboards


def test_console_lines_carry_the_trace_id() -> None:
    formatter = TraceFormatter("%(levelname)s %(message)s")
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "msg", None, None)
    assert formatter.format(record) == "INFO msg"
    with trace.get_tracer("test").start_as_current_span("fmt") as span:
        line = formatter.format(record)
    assert line == f"INFO msg trace_id={span.context.trace_id:032x} span_id={span.context.span_id:016x}"


def test_context_carrier_round_trip() -> None:
    assert tctx.with_trace({"a": 1}) == {"a": 1}  # no active span: payload unchanged
    assert tctx.extract_context({"a": 1}) is None and tctx.link_from(None) == []
    with trace.get_tracer("test").start_as_current_span("carrier") as span:
        payload = tctx.with_trace({"a": 1})
    assert payload["a"] == 1 and payload["trace"]["traceparent"].startswith("00-")
    ctx = tctx.extract_context(payload)
    remote = trace.get_current_span(ctx).get_span_context()
    assert remote.trace_id == span.context.trace_id and remote.span_id == span.context.span_id and remote.is_remote
    [link] = tctx.link_from(payload, kind="test")
    assert link.context.trace_id == span.context.trace_id and link.attributes == {"kind": "test"}
    assert tctx.extract_context({"trace": {"traceparent": "garbage"}}) is None


def test_without_an_endpoint_telemetry_is_a_no_op(tmp_path) -> None:
    """AC-T1: a fresh process without OTEL_EXPORTER_OTLP_ENDPOINT installs no providers and makes no connections."""
    code = """
import json, logging
from opentelemetry import trace, metrics
from app.config import Settings
from app.telemetry import configure, instrument
from app.telemetry import metrics as tm
state = configure("api", Settings(_env_file=None))
instrument.instrument_process()
with trace.get_tracer("t").start_as_current_span("x") as span:
    tm.calls_started.add(1)
    logging.getLogger("voiceai").info("still logs to the console")
print(json.dumps({
    "enabled": state.enabled,
    "service": state.service_name,
    "recording": span.is_recording(),
    "tracer_provider": type(trace.get_tracer_provider()).__name__,
    "meter_provider": type(metrics.get_meter_provider()).__name__,
}))
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["SECRETS_FILE"] = str(tmp_path / "none.txt")
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND_DIR, env=env, capture_output=True, text=True, check=True
    )
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result == {
        "enabled": False,
        "service": "voiceai-api",
        "recording": False,
        "tracer_provider": "ProxyTracerProvider",
        "meter_provider": "_ProxyMeterProvider",
    }
    assert "still logs to the console" in out.stderr and "Telemetry disabled" in out.stderr
