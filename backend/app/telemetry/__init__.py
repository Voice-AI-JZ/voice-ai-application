"""OpenTelemetry for every Python process (API, voice worker, ingestion, dispatcher).

    from app.telemetry import configure, instrument
    configure("api", settings)          # once per OS process; a no-op without OTEL_EXPORTER_OTLP_ENDPOINT
    instrument.instrument_process()     # SQLAlchemy / Redis / httpx / botocore patches

Spans, metrics and logs leave the process over OTLP/HTTP: locally to the `grafana/otel-lgtm` container, on
Kubernetes to the environment's private Alloy collector, which forwards to Grafana Cloud. Exported data never carries
phone numbers, transcripts, document text, tokens or query strings (see `redaction`). Domain instruments live in
`metrics`; `context` carries trace context through the outbox, LiveKit dispatch metadata and Redis pub/sub.
"""

from __future__ import annotations

import os

# The HTTP instrumentations default to the old semantic conventions (http.target, http.server.duration in ms).
# Opt in to the stable ones (url.path, http.route, http.server.request.duration in seconds) before any
# instrumentation module reads the variable. An explicit setting in the environment wins.
os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "http,database")

from app.telemetry.setup import Telemetry, configure, current, shutdown  # noqa: E402

__all__ = ["Telemetry", "configure", "current", "shutdown"]
