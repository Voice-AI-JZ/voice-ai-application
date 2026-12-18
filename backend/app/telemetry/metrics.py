"""Domain instruments (see docs/plan/telemetry.md for the catalogue and the questions each one answers).

Instruments are created from the global meter at import time; the API hands out proxies that start recording
once `configure` installs the real MeterProvider. Labels are bounded enumerations: never put ids, numbers or
free text in them (Prometheus/Mimir series explode) — ids belong on spans and logs.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from opentelemetry import metrics

meter = metrics.get_meter("voiceai")

# ---------- calls ----------
calls_started = meter.create_counter("voiceai.calls.started", unit="{call}", description="Calls created")
calls_ended = meter.create_counter(
    "voiceai.calls.ended", unit="{call}", description="Calls ended, by reason and the state they were in"
)
call_duration = meter.create_histogram("voiceai.call.duration", unit="s", description="Call start → end")
call_ai_connect_latency = meter.create_histogram(
    "voiceai.call.ai_connect_latency", unit="s", description="Call start → voice worker registered (worker-ready)"
)
calls_reaped = meter.create_counter(
    "voiceai.calls.reaped", unit="{call}", description="Calls ended by the stale-call reaper, by reason"
)

calls_start_failed = meter.create_counter(
    "voiceai.calls.start_failed", unit="{call}", description="Call starts that were refused or failed, by reason"
)

# ---------- sign-in ----------
auth_logins = meter.create_counter(
    "voiceai.auth.logins", unit="{login}", description="Sign-in attempts by role and result (ok/invalid/locked_out)"
)

# ---------- bookings ----------
bookings = meter.create_counter(
    "voiceai.bookings", unit="{booking}", description="Booking and cancellation attempts, by actor and outcome"
)

# ---------- handoff ----------
handoff_requests = meter.create_counter(
    "voiceai.handoff.requests", unit="{request}", description="Handoff requests by immediate result"
)
handoff_offers = meter.create_counter(
    "voiceai.handoff.offers", unit="{offer}", description="Receptionist offers by outcome"
)
handoff_completed = meter.create_counter(
    "voiceai.handoff.completed", unit="{handoff}", description="Calls that reached human_active, by how"
)
handoff_failed = meter.create_counter(
    "voiceai.handoff.failed", unit="{handoff}", description="Handoffs that found nobody, by reason"
)
handoff_time_to_human = meter.create_histogram(
    "voiceai.handoff.time_to_human", unit="s", description="Handoff requested → human on the line"
)
handoff_deadlines_expired = meter.create_counter(
    "voiceai.handoff.deadlines_expired", unit="{deadline}", description="Expired waiting states handled by the sweeper"
)

handoff_offer_response = meter.create_histogram(
    "voiceai.handoff.offer_response", unit="s", description="Receptionist rung → accepted / declined / timeout"
)
handoff_rejected = meter.create_counter(
    "voiceai.handoff.rejected",
    unit="{request}",
    description="Handoff steps refused because the call had moved on, by transition",
)

# ---------- api / realtime ----------
webhooks_livekit = meter.create_counter(
    "voiceai.webhooks.livekit", unit="{event}", description="LiveKit webhook deliveries by event and outcome"
)
ws_connections = meter.create_up_down_counter(
    "voiceai.ws.connections", unit="{connection}", description="Open WebSockets in this process, by role"
)

ws_rejected = meter.create_counter(
    "voiceai.ws.rejected", unit="{connection}", description="WebSocket connections refused, by reason"
)
ws_closed = meter.create_counter(
    "voiceai.ws.closed", unit="{connection}", description="WebSockets closed, by role and reason"
)
realtime_deliveries = meter.create_counter(
    "voiceai.realtime.deliveries",
    unit="{message}",
    description="Events sent to a user's browser: delivered to the owning process, or lost on the way",
)

# ---------- knowledge search ----------
rag_searches = meter.create_counter(
    "voiceai.rag.searches", unit="{search}", description="Knowledge searches by caller and outcome (hit/empty/error)"
)
rag_search_duration = meter.create_histogram(
    "voiceai.rag.search_duration", unit="s", description="Knowledge search, query to result, by caller"
)
rag_llm_failures = meter.create_counter(
    "voiceai.rag.llm_failures",
    unit="{failure}",
    description="Rerank / answer LLM calls that failed and fell back silently",
)

# ---------- OpenAI outside the voice agent ----------
openai_tokens = meter.create_counter(
    "voiceai.openai.tokens", unit="{token}", description="Tokens by operation (embed/rerank/answer) and kind"
)
openai_errors = meter.create_counter(
    "voiceai.openai.errors", unit="{error}", description="Failed OpenAI requests by operation and error class"
)

# ---------- documents ----------
document_uploads = meter.create_counter(
    "voiceai.documents.uploads", unit="{document}", description="Upload attempts by outcome"
)
documents_deleted = meter.create_counter(
    "voiceai.documents.deleted", unit="{document}", description="Documents deleted by their owner"
)

# ---------- outbox / ingestion ----------
outbox_dispatched = meter.create_counter(
    "voiceai.outbox.dispatched", unit="{event}", description="Outbox rows handled, by event type and result"
)
outbox_wait = meter.create_histogram(
    "voiceai.outbox.wait", unit="s", description="Outbox row created → dispatched (dispatcher lag)"
)
ingestion_queue_wait = meter.create_histogram(
    "voiceai.ingestion.queue_wait", unit="s", description="Celery publish → task start (queue lag)"
)
ingestion_stage_duration = meter.create_histogram(
    "voiceai.ingestion.stage_duration", unit="s", description="Ingestion stage durations"
)
ingestion_jobs = meter.create_counter("voiceai.ingestion.jobs", unit="{job}", description="Ingestion task outcomes")
ingestion_chunks = meter.create_histogram(
    "voiceai.ingestion.chunks", unit="{chunk}", description="Chunks produced per document"
)

# ---------- voice worker ----------
voice_jobs = meter.create_counter("voiceai.voice.jobs", unit="{job}", description="Voice jobs by outcome")
voice_startup = meter.create_histogram(
    "voiceai.voice.startup", unit="s", description="Job entrypoint → agent session started"
)
voice_tool_calls = meter.create_counter(
    "voiceai.voice.tool_calls", unit="{call}", description="AI tool calls by tool and outcome"
)
voice_tool_latency = meter.create_histogram(
    "voiceai.voice.tool_latency", unit="s", description="AI tool call round trip to the API"
)
voice_control_transitions = meter.create_counter(
    "voiceai.voice.control.transitions",
    unit="{transition}",
    description="Control-loop transitions and whether pub/sub or the periodic reconcile delivered them",
)
voice_control_redis_errors = meter.create_counter(
    "voiceai.voice.control.redis_errors", unit="{error}", description="Redis failures in the call control loop"
)

voice_provider_errors = meter.create_counter(
    "voiceai.voice.provider_errors",
    unit="{error}",
    description="Speech/LLM provider errors inside a voice session, by provider and whether the session survives",
)
voice_sessions_closed = meter.create_counter(
    "voiceai.voice.sessions_closed", unit="{session}", description="Voice sessions closed, by reason"
)
voice_first_audio = meter.create_histogram(
    "voiceai.voice.first_audio", unit="s", description="Job entrypoint → the caller first hears the AI"
)
voice_transcript_dropped = meter.create_counter(
    "voiceai.voice.transcript_dropped", unit="{line}", description="Transcript lines lost after all retries"
)
voice_api_retries = meter.create_counter(
    "voiceai.voice.api_retries", unit="{retry}", description="Retried voice → API requests, by operation"
)

# ---------- gauges registered by the dispatcher ----------


@dataclass
class SystemReaders:
    """One small query each, run on the metric export thread; None means "unknown right now" and reports nothing."""

    outbox_pending: Callable[[], int | None]
    outbox_oldest_age_s: Callable[[], float | None]
    outbox_failed: Callable[[], int | None]
    calls_by_state: Callable[[], Mapping[str, int] | None]
    queue_depth: Callable[[], int | None]
    receptionists_by_state: Callable[[], Mapping[str, int] | None]


def register_system_gauges(read: SystemReaders) -> None:
    """The state of the whole system, reported by the dispatcher only: exactly one process must own these gauges."""

    def single(reader: Callable[[], float | None]):
        def observe(_options):
            value = reader()
            if value is not None:
                yield metrics.Observation(value)

        return [observe]

    def by_state(reader: Callable[[], Mapping[str, int] | None]):
        def observe(_options):
            for state, value in (reader() or {}).items():
                yield metrics.Observation(value, {"state": state})

        return [observe]

    meter.create_observable_gauge(
        "voiceai.outbox.pending",
        callbacks=single(read.outbox_pending),
        unit="{event}",
        description="Pending outbox rows",
    )
    meter.create_observable_gauge(
        "voiceai.outbox.oldest_pending_age",
        callbacks=single(read.outbox_oldest_age_s),
        unit="s",
        description="Age of the oldest pending outbox row (0 when none): a growing value means nothing dispatches",
    )
    meter.create_observable_gauge(
        "voiceai.outbox.failed",
        callbacks=single(read.outbox_failed),
        unit="{event}",
        description="Outbox rows given up on: their documents or S3 purges need a human",
    )
    meter.create_observable_gauge(
        "voiceai.calls.active",
        callbacks=by_state(read.calls_by_state),
        unit="{call}",
        description="Calls that have not ended, by state",
    )
    meter.create_observable_gauge(
        "voiceai.ingestion.queue_depth",
        callbacks=single(read.queue_depth),
        unit="{task}",
        description="Ingestion tasks waiting in Redis: growing means no worker is consuming",
    )
    meter.create_observable_gauge(
        "voiceai.receptionists",
        callbacks=by_state(read.receptionists_by_state),
        unit="{receptionist}",
        description="Receptionists online (reachable for an offer) and busy (reserved by a call)",
    )


@contextmanager
def timed(histogram: metrics.Histogram, **attributes: Any):
    """Record the block's wall time in seconds."""
    start = time.perf_counter()
    try:
        yield
    finally:
        histogram.record(time.perf_counter() - start, attributes=attributes or None)
