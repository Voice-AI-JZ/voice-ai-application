"""Second line of defence for sensitive data: strip it from spans and logs before any exporter sees them.

The first line is not recording it at all (no transcripts, phone numbers or document text in attributes; LiveKit's
provider runs with `allow_pii=False`). This processor catches what instrumentations add on their own: query
strings (`/ws?ticket=…`), `lk.pii.*` attributes, GenAI message payloads, anything whose key looks like a credential.
Free text (log bodies, exception messages and tracebacks, span status) is scrubbed too: a database error repeats the
statement's parameters and Postgres' `DETAIL: Key (email)=(…)`, i.e. a caller's data, whatever the attribute is called.
Alloy applies the key rules once more on the way to Grafana Cloud.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from opentelemetry.context import Context
from opentelemetry.sdk._logs import LogRecordProcessor
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from opentelemetry.trace import Status

REDACTED = "[redacted]"

# Attribute keys dropped outright. "data." is Celery's task-trace log extra (args, kwargs, return value), "chat_item."
# LiveKit's conversation records.
DROP_PREFIXES = (
    "lk.pii.",
    "enduser.",
    "user.",
    "gen_ai.input.",
    "gen_ai.output.",
    "gen_ai.tool.call.",
    "data.",
    "chat_item.",
)
DROP_KEYS = frozenset(
    {
        "gen_ai.system_instructions",
        "gen_ai.prompt",
        "gen_ai.completion",
        "url.query",
        "http.request.header.authorization",
        "http.request.header.cookie",
        "http.request.header.x-internal-token",
        "http.response.header.set-cookie",
    }
)
# Keys whose values are a credential or personal data. "token" only counts as the last word of a key
# (`x_internal_token`, `http.request.header.x-internal-token`): `gen_ai.usage.input_tokens` and `gen_ai.token.type` are
# counts and labels. infra/alloy/config.alloy uses the same expression; a label deleted there would merge series.
SECRET_KEY = re.compile(
    r"(?i)(authorization|password|passwd|secret|api[_-]?key|cookie|credential|(^|[._-])phone|(^|[._-])token$)"
)
# URL-valued attributes: the query string is removed, the rest stays.
URL_KEYS = frozenset({"url.full", "http.url", "http.target", "http.request.url", "server.address.url"})
MAX_VALUE_LENGTH = 2048
# Tracebacks are worth more than other long values; this keeps the innermost frames (the end of the text).
TEXT_KEYS = frozenset({"exception.message", "exception.stacktrace"})
MAX_STACKTRACE_LENGTH = 16_384

# Order matters: whole structures (parameter lists, DETAIL values, URLs) before the patterns inside them.
_SCRUBBERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\[parameters: .*?\](?=\s*(?:\n|$|\(Background))", re.S), f"[parameters: {REDACTED}]"),
    (
        re.compile(
            r"(Key \([^\n]*?\)=)\([^\n]*?\)(?= (?:already exists|is not present|is still referenced|conflicts))"
        ),
        rf"\1({REDACTED})",
    ),
    (re.compile(r"(conflicts with existing key \([^\n]*?\)=)\([^\n]*\)"), rf"\1({REDACTED})"),
    (re.compile(r"(Failing row contains )\([^\n]*\)"), rf"\1({REDACTED})"),
    (re.compile(r"(://)[^\s/@:]+:[^\s/@]+@"), rf"\1{REDACTED}@"),
    (re.compile(r"(\b(?:https?|wss?)://[^\s?#\"'<>]+)\?[^\s\"'<>]*"), r"\1"),  # query strings
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]+\.[\w-]*"), REDACTED),  # JWT (access, LiveKit and webhook tokens)
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), rf"\1 {REDACTED}"),
    (re.compile(r"\b(?:sk-|glc_|glsa_|AKIA)[\w=-]{8,}"), REDACTED),
    (
        re.compile(r"(?i)\b(ticket|access_token|token|api[_-]?key|password|passwd|secret)=[^\s&'\")]+"),
        rf"\1={REDACTED}",
    ),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*\w"), "[email]"),
    (re.compile(r"\+\d[\d ()/-]{6,}\d"), "[phone]"),
)


def scrub_text(text: str) -> str:
    """Remove personal data and credentials from free text, keeping the message readable."""
    for pattern, replacement in _SCRUBBERS:
        text = pattern.sub(replacement, text)
    return text


def strip_query(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return REDACTED
    if not parts.query and not parts.fragment:
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def redact_attributes(attributes: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Returns a redacted copy, or None when nothing had to change (so callers can skip rebinding)."""
    if not attributes:
        return None
    changed = False
    out: dict[str, Any] = {}
    for key, value in attributes.items():
        if key.startswith(DROP_PREFIXES) or key in DROP_KEYS:
            changed = True
            continue
        if key in URL_KEYS and isinstance(value, str):
            stripped = strip_query(value)
            if stripped != value:
                changed = True
            out[key] = stripped
            continue
        if SECRET_KEY.search(key) and not key.endswith((".count", ".length", "_count")):
            out[key] = REDACTED
            changed = True
            continue
        if key in TEXT_KEYS and isinstance(value, str):
            text = scrub_text(value)
            if len(text) > MAX_STACKTRACE_LENGTH:
                text = "…" + text[-MAX_STACKTRACE_LENGTH:]
            changed = changed or text != value
            out[key] = text
            continue
        if isinstance(value, str) and len(value) > MAX_VALUE_LENGTH:
            out[key] = value[:MAX_VALUE_LENGTH] + "…"
            changed = True
            continue
        out[key] = value
    return out if changed else None


def scrub_strings(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Log attributes come from `extra=` and can hold anything: scrub every string value."""
    return {k: scrub_text(v) if isinstance(v, str) else v for k, v in attributes.items()}


class RedactingSpanProcessor(SpanProcessor):
    """Registered before the exporting processor: `on_end` rewrites the shared snapshot that the exporter then
    serialises. Attributes are rebound, not mutated (the snapshot's mapping is frozen once the span ends)."""

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        pass

    def on_end(self, span: ReadableSpan) -> None:
        redacted = redact_attributes(span.attributes)
        if redacted is not None:
            span._attributes = redacted  # noqa: SLF001 - the SDK offers no public rebind
        events = span.events
        if events and any(redact_attributes(e.attributes) is not None for e in events):
            from opentelemetry.sdk.trace import Event

            span._events = [  # noqa: SLF001
                Event(name=e.name, attributes=redact_attributes(e.attributes) or e.attributes, timestamp=e.timestamp)
                for e in events
            ]
        status = span.status
        if status is not None and status.description:
            scrubbed = scrub_text(status.description)
            if scrubbed != status.description:  # e.g. the SQLAlchemy instrumentation stores str(exception) here
                span._status = Status(status.status_code, scrubbed)  # noqa: SLF001

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


class RedactingLogProcessor(LogRecordProcessor):
    def on_emit(self, log_data) -> None:  # ReadWriteLogRecord in SDK ≥ 1.35, LogData before
        record = getattr(log_data, "log_record", log_data)
        if isinstance(record.body, str):
            record.body = scrub_text(record.body)
        original = record.attributes
        redacted = redact_attributes(original)
        if original:
            scrubbed = scrub_strings(redacted if redacted is not None else original)
            redacted = scrubbed if redacted is not None or scrubbed != dict(original) else None
        if redacted is not None:
            try:
                record.attributes.clear()
                record.attributes.update(redacted)
            except (AttributeError, TypeError):  # immutable container: rebind
                record.attributes = redacted

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True
