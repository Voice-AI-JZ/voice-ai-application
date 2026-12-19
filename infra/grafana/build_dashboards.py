"""Generate the Grafana dashboards (JSON) for the Voice-AI telemetry.

    python infra/grafana/build_dashboards.py

Writes `dashboards/*.json` for the local grafana/otel-lgtm container (datasource uids prometheus / loki / tempo,
provisioned by docker-compose) and `dashboards/cloud/*.json` for Grafana Cloud (datasources are chosen in the
import dialog). Keep the queries here, not in the UI: the JSON is the build output.

Metric names follow the OpenTelemetry → Prometheus translation both Prometheus (otel-lgtm) and Grafana Mimir
apply: dots become underscores, monotonic counters get `_total`, unit suffixes are appended (`s` → `_seconds`).
`job` is always `<service.namespace>/<service.name>` and `instance` the service.instance.id; deployment.environment
is promoted to a label (the `env` variable filters on it). Counts and percentiles use `rise()`, never `increase()` or
`rate()`: read its docstring before adding a panel.
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "dashboards"
LOCAL_DS = {"prometheus": "prometheus", "loki": "loki", "tempo": "tempo"}
CLOUD_DS = {"prometheus": "${DS_PROMETHEUS}", "loki": "${DS_LOKI}", "tempo": "${DS_TEMPO}"}
CLOUD_INPUTS = [
    {"name": "DS_PROMETHEUS", "label": "Prometheus / Mimir", "type": "datasource", "pluginId": "prometheus",
     "pluginName": "Prometheus"},
    {"name": "DS_LOKI", "label": "Loki", "type": "datasource", "pluginId": "loki", "pluginName": "Loki"},
    {"name": "DS_TEMPO", "label": "Tempo", "type": "datasource", "pluginId": "tempo", "pluginName": "Tempo"},
]

WARN_LOGS = '| severity_text=~"WARN|ERROR|FATAL"'  # OpenTelemetry severity names of Python WARNING/ERROR/CRITICAL


MIN_STEP = "1m"  # four export intervals (15 s): a narrower window holds one sample or none and shows nothing
ENV = 'deployment_environment=~"$env"'  # dashboard variable; `.*` (All) also matches series without the label


def app(selector: str = "") -> str:
    """Label selector for metrics our services export (they carry the environment)."""
    return "{" + ", ".join(part for part in (selector, ENV) if part) + "}"


def plain(selector: str = "") -> str:
    """Label selector for metrics without an environment label (Tempo span metrics, Alloy)."""
    return "{" + selector + "}" if selector else ""


def rise(metric: str, selector: str, window: str) -> str:
    """How much each series grew in the window, *including its first value*.

    `increase()` and `rate()` need two samples of a series, so they never see the value a series starts with. A voice
    process lives for one call: every counter and histogram it exports consists of that first value alone, and the
    first 500, lockout or failed handoff after a deployment is one too. A series that existed at the start of the
    window grew by max - then; one that did not grew by its max. Sound because service.instance.id is unique per
    process start, so a series never restarts at zero."""
    over = f"max_over_time({metric}{selector}[{window}])"
    return f"(({over} - ({metric}{selector} offset {window})) or {over})"


def count(metric: str, selector: str = "", *, scope=app, window: str = "$__range") -> str:
    return f"sum({rise(metric, scope(selector), window)})"


def total(metric: str, selector: str = "", **kw) -> str:
    """`count` for a stat that must read 0, not "No data", when nothing happened."""
    return count(metric, selector, **kw) + " or vector(0)"


def share(part: str, whole: str) -> str:
    """0 % when the part never happened (its series do not exist yet), no value when there is no whole."""
    return f"({part} or vector(0)) / {whole}"


def quantile(q: float, metric_bucket: str, by: str = "", selector: str = "", *, scope=app,
             window: str = "$__interval") -> str:
    group = f"le, {by}" if by else "le"
    return f"histogram_quantile({q}, sum by ({group}) ({rise(metric_bucket, scope(selector), window)}))"


def p95(metric_bucket: str, by: str = "", selector: str = "", **kw) -> str:
    return quantile(0.95, metric_bucket, by, selector, **kw)


def p50(metric_bucket: str, by: str = "", selector: str = "", **kw) -> str:
    return quantile(0.5, metric_bucket, by, selector, **kw)


def span_latency_p95(selector: str) -> str:
    """Tempo's span latency exists as classic buckets (otel-lgtm) or as a native histogram (Grafana Cloud's default,
    no `_bucket` series). `rise()` cannot read native ones, but these are long-lived series, so rate() over a fixed
    window misses nothing that matters."""
    native = f"sum by (service, span_name) (rate(traces_spanmetrics_latency{plain(selector)}[5m]))"
    return (p95("traces_spanmetrics_latency_bucket", "service, span_name", selector, scope=plain)
            + f" or histogram_quantile(0.95, {native})")


def p95_range(metric_bucket: str, by: str = "", selector: str = "") -> str:
    return p95(metric_bucket, by, selector, window="$__range")


def per_interval(metric_total: str, by: str, selector: str = "", *, scope=app) -> str:
    return f"sum by ({by}) ({rise(metric_total, scope(selector), '$__interval')})"


def gauge(metric: str, by: str = "", selector: str = "") -> str:
    """A system-wide gauge owned by one process: max per environment first, so the old and the new dispatcher are not
    added up while a deployment replaces one with the other."""
    inner = "deployment_environment" + (f", {by}" if by else "")
    outer = f"sum by ({by})" if by else "sum"
    return f"{outer} (max by ({inner}) ({metric}{app(selector)}))"


class Layout:
    def __init__(self) -> None:
        self.panels: list[dict] = []
        self.x = 0
        self.y = 0
        self.row_h = 0
        self.next_id = 1

    def add(self, panel: dict, w: int, h: int) -> None:
        if self.x + w > 24:
            self.x = 0
            self.y += self.row_h
            self.row_h = 0
        panel["gridPos"] = {"x": self.x, "y": self.y, "w": w, "h": h}
        panel["id"] = self.next_id
        self.next_id += 1
        self.x += w
        self.row_h = max(self.row_h, h)
        self.panels.append(panel)

    def row(self, title: str) -> None:
        if self.x:
            self.x = 0
            self.y += self.row_h
            self.row_h = 0
        self.panels.append({"type": "row", "title": title, "collapsed": False, "id": self.next_id,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.next_id += 1
        self.y += 1


def _ds(kind: str) -> dict:
    return {"type": kind, "uid": f"__{kind.upper()}__"}  # replaced per target (local / cloud) when writing


def timeseries(title: str, description: str, targets: list[tuple[str, str]], *, unit: str = "short",
               stack: bool = False, bars: bool = False, min_zero: bool = True) -> dict:
    # Points always visible: with one call an hour every value stands alone, and a line needs two.
    custom = {"drawStyle": "bars" if bars else "line", "lineWidth": 1, "fillOpacity": 25 if (bars or stack) else 8,
              "showPoints": "auto", "pointSize": 6, "spanNulls": False,
              "stacking": {"mode": "normal" if stack else "none", "group": "A"}}
    defaults: dict = {"unit": unit, "custom": custom}
    if min_zero:
        defaults["min"] = 0
    return {
        "type": "timeseries", "title": title, "description": description, "datasource": _ds("prometheus"),
        "interval": MIN_STEP,
        "targets": [{"refId": chr(65 + i), "expr": expr, "legendFormat": legend, "datasource": _ds("prometheus")}
                    for i, (expr, legend) in enumerate(targets)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def stat(title: str, description: str, expr: str, *, unit: str = "short", thresholds: list[tuple[str, float | None]],
         decimals: int | None = None) -> dict:
    defaults: dict = {"unit": unit, "thresholds": {"mode": "absolute",
                      "steps": [{"color": c, "value": v} for c, v in thresholds]}}
    if decimals is not None:
        defaults["decimals"] = decimals
    return {
        "type": "stat", "title": title, "description": description, "datasource": _ds("prometheus"),
        "targets": [{"refId": "A", "expr": expr, "instant": True, "range": False, "datasource": _ds("prometheus")}],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "value", "graphMode": "none", "textMode": "auto", "justifyMode": "auto"},
    }


def logs(title: str, description: str, expr: str) -> dict:
    return {
        "type": "logs", "title": title, "description": description, "datasource": _ds("loki"),
        "targets": [{"refId": "A", "expr": expr, "queryType": "range", "datasource": _ds("loki")}],
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending", "dedupStrategy": "none",
                    "enableLogDetails": True, "prettifyLogMessage": False, "showLabels": False},
    }


def traces(title: str, description: str, traceql: str, limit: int = 20) -> dict:
    return {
        "type": "table", "title": title, "description": description, "datasource": _ds("tempo"),
        "targets": [{"refId": "A", "queryType": "traceql", "query": traceql, "limit": limit, "tableType": "traces",
                     "datasource": _ds("tempo")}],
        "options": {"showHeader": True, "cellHeight": "sm"},
        "fieldConfig": {"defaults": {}, "overrides": []},
    }


# One stack can hold several environments (production, local, a verification run). "All" is the default.
ENV_VARIABLE = {
    "name": "env", "label": "Environment", "type": "query", "datasource": _ds("prometheus"),
    "query": {"query": 'label_values(target_info{job=~"voiceai/.*"}, deployment_environment)', "refId": "env"},
    "definition": 'label_values(target_info{job=~"voiceai/.*"}, deployment_environment)',
    "refresh": 2, "sort": 1, "multi": False, "includeAll": True, "allValue": ".*",
    "current": {"selected": True, "text": "All", "value": "$__all"}, "options": [], "hide": 0,
}


def dashboard(uid: str, title: str, description: str, layout: Layout, *, refresh: str = "30s") -> dict:
    return {
        "uid": uid, "title": title, "description": description, "tags": ["voiceai", "opentelemetry"],
        "timezone": "browser", "editable": True, "graphTooltip": 1, "schemaVersion": 39, "version": 1,
        "refresh": refresh, "time": {"from": "now-1h", "to": "now"}, "templating": {"list": [ENV_VARIABLE]},
        "annotations": {"list": []}, "links": [
            {"title": "Calls & handoff", "type": "link", "url": "/d/voiceai-calls"},
            {"title": "Knowledge ingestion", "type": "link", "url": "/d/voiceai-ingestion"},
            {"title": "Service health", "type": "link", "url": "/d/voiceai-services"},
        ],
        "panels": layout.panels,
    }


# ----------------------------------------------------------------------------------------------------------------
# Dashboard 1: calls and handoff
# ----------------------------------------------------------------------------------------------------------------


def calls_dashboard() -> dict:
    L = Layout()
    L.row("Calls")
    L.add(stat("Calls started", "Calls created in the selected range.",
               total("voiceai_calls_started_total"),
               thresholds=[("blue", None)], decimals=0), 4, 4)
    L.add(stat("Ended by the reaper",
               "Calls the stale-call reaper had to close (max_duration or state_lost). Anything above 0 means a call "
               "was not ended by its participants or webhooks: check the LiveKit webhook configuration and Redis.",
               total("voiceai_calls_reaped_total"),
               thresholds=[("green", None), ("red", 1)], decimals=0), 4, 4)
    L.add(stat("Voice jobs that failed to start",
               "startup_failed = the voice worker could not load the call context or register in time; "
               "control_failed = its supervision loop crashed. The caller heard ringing and then nothing.",
               total("voiceai_voice_jobs_total", 'outcome=~"startup_failed|control_failed"'),
               thresholds=[("green", None), ("red", 1)], decimals=0), 4, 4)
    L.add(stat("p95 call start → AI on the line",
               "Time the caller listened to ringing before the voice worker registered. Rising values point at slow "
               "job dispatch (LiveKit), cold worker processes or a slow /internal/calls/{id}/context.",
               p95_range("voiceai_call_ai_connect_latency_seconds_bucket"), unit="s",
               thresholds=[("green", None), ("orange", 3), ("red", 6)], decimals=1), 4, 4)
    L.add(stat("p95 reply latency (speech end → first audio)",
               "LiveKit's end-to-end turn latency. The target for a natural conversation is below ~1.5 s; the "
               "breakdown panel below shows which stage (STT, LLM, TTS) is responsible.",
               p95_range("lk_agents_turn_e2e_latency_seconds_bucket"), unit="s",
               thresholds=[("green", None), ("orange", 2), ("red", 4)], decimals=1), 4, 4)
    L.add(stat("Handoff success",
               "Share of handoff requests that were offered to a receptionist and ended with a human on the line.",
               share(count("voiceai_handoff_completed_total"),
                     count("voiceai_handoff_requests_total", 'result="offered"')),
               unit="percentunit", thresholds=[("red", None), ("orange", 0.7), ("green", 0.9)], decimals=0), 4, 4)

    L.add(stat("Live calls", "Calls that have not ended, whatever their state (from Postgres, reported by the dispatcher).",
               gauge("voiceai_calls_active"), thresholds=[("blue", None)], decimals=0), 4, 4)
    L.add(stat("Calls that could not start",
               "POST /api/calls/start refused or failed: unknown number, rate limit, LiveKit not configured, Redis down "
               "(reasons in the panel below).",
               total("voiceai_calls_start_failed_total"), thresholds=[("green", None), ("red", 1)], decimals=0), 4, 4)
    L.add(stat("Hung up before the AI answered",
               "Calls that ended while still 'initiated': the voice worker never registered. Several in a row mean "
               "no worker takes jobs (voice service down, AGENT_NAME mismatch, LiveKit trouble).",
               total("voiceai_calls_ended_total", 'previous_state="initiated"'),
               thresholds=[("green", None), ("orange", 1), ("red", 3)], decimals=0), 4, 4)
    L.add(stat("Voice sessions that died",
               "The LiveKit session closed on an unrecoverable STT / LLM / TTS error while the caller was connected: "
               "the caller hears nothing. See 'Speech and LLM provider errors'.",
               total("voiceai_voice_sessions_closed_total", 'reason="error"'),
               thresholds=[("green", None), ("red", 1)], decimals=0), 4, 4)
    L.add(stat("p95 job start → first audio",
               "From the voice job's start until the caller first hears the AI (greeting): registration, model set-up "
               "and the first ElevenLabs audio.",
               p95_range("voiceai_voice_first_audio_seconds_bucket"), unit="s",
               thresholds=[("green", None), ("orange", 4), ("red", 8)], decimals=1), 4, 4)
    L.add(stat("Transcript lines lost",
               "Lines dropped after all retries: the receptionist who takes over sees an incomplete conversation.",
               total("voiceai_voice_transcript_dropped_total"),
               thresholds=[("green", None), ("red", 1)], decimals=0), 4, 4)

    L.add(timeseries("Live calls, by state",
                     "A state that only grows is where calls get stuck: initiated = no voice worker, offered = nobody "
                     "answers, joining = receptionists do not arrive, human_connecting = the AI does not hand over.",
                     [(gauge("voiceai_calls_active", "state"), "{{state}}")], stack=True), 12, 8)
    L.add(timeseries("Calls that could not start, by reason",
                     "unknown_number = the business number is not registered; rate_limited_* = limits hit (abuse or a "
                     "popular demo); livekit_not_configured / redis_unavailable / error = outage.",
                     [(per_interval("voiceai_calls_start_failed_total", "reason"), "{{reason}}")],
                     stack=True, bars=True), 12, 8)
    L.add(timeseries("Calls ended, by reason",
                     "customer_hangup / customer_disconnected / handed-off calls ending normally are expected. "
                     "state_lost, redis_unavailable, agent_disconnected, receptionist_disconnected, max_duration and "
                     "agent_startup_failed are failures to investigate (click into the logs panel for the call id).",
                     [(per_interval("voiceai_calls_ended_total", "reason"), "{{reason}}")],
                     stack=True, bars=True), 12, 8)
    L.add(timeseries("Call start → AI on the line",
                     "Median and p95 of the time between POST /api/calls/start and the voice worker's worker-ready. "
                     "The caller hears ringing for this long.",
                     [(p50("voiceai_call_ai_connect_latency_seconds_bucket"), "p50"),
                      (p95("voiceai_call_ai_connect_latency_seconds_bucket"), "p95")], unit="s"), 12, 8)
    L.add(timeseries("Voice turn latency breakdown (p95)",
                     "Where a slow reply comes from: end_of_turn_delay (turn detection after the caller stops), "
                     "transcription_delay (Deepgram), llm_ttft (OpenAI time to first token), tts_ttfb (ElevenLabs "
                     "first audio byte). e2e is what the caller experiences.",
                     [(p95("lk_agents_turn_e2e_latency_seconds_bucket"), "e2e"),
                      (p95("lk_agents_turn_end_of_turn_delay_seconds_bucket"), "end_of_turn_delay"),
                      (p95("lk_agents_turn_transcription_delay_seconds_bucket"), "transcription_delay"),
                      (p95("lk_agents_turn_llm_ttft_seconds_bucket"), "llm_ttft"),
                      (p95("lk_agents_turn_tts_ttfb_seconds_bucket"), "tts_ttfb")], unit="s"), 12, 8)
    L.add(timeseries("AI tool calls: p95 latency by tool",
                     "Round trip of the agent's tools to the API (slots, booking, knowledge search, handoff). A slow "
                     "tool means the caller waits in silence after the filler line; search_knowledge_base includes "
                     "the embedding call to OpenAI.",
                     [(p95("voiceai_voice_tool_latency_seconds_bucket", "tool"), "{{tool}}")], unit="s"), 12, 8)
    L.add(timeseries("AI tool calls that did not succeed",
                     "backend_error = the API was unreachable or returned 5xx (the agent apologises and offers a "
                     "callback); rejected = 4xx such as a taken slot or invalid details (expected occasionally).",
                     [(per_interval("voiceai_voice_tool_calls_total", "tool, outcome", 'outcome!="ok"'),
                       "{{tool}} {{outcome}}")], stack=True, bars=True), 12, 8)
    L.add(timeseries("Voice job outcomes",
                     "How each AI session ended. handed_off and ended are normal; superseded/lost mean the routing "
                     "record in Redis vanished or another session took over; startup_failed/control_failed are bugs "
                     "or outages.",
                     [(per_interval("voiceai_voice_jobs_total", "outcome"), "{{outcome}}")],
                     stack=True, bars=True), 12, 8)

    L.add(timeseries("Speech and LLM provider errors",
                     "Errors LiveKit reported inside live sessions. stt = Deepgram, llm = OpenAI, tts = ElevenLabs; "
                     "recoverable=true was retried, false ended the turn or the session. Check the provider's status "
                     "page and quota.",
                     [(per_interval("voiceai_voice_provider_errors_total", "provider, recoverable"),
                       "{{provider}} recoverable={{recoverable}}")], stack=True, bars=True), 8, 8)
    L.add(timeseries("Voice → API retries",
                     "Requests of the voice worker that had to be repeated, by operation. A burst means the api was "
                     "restarting or unreachable; the caller waits during retries.",
                     [(per_interval("voiceai_voice_api_retries_total", "operation"), "{{operation}}")],
                     stack=True, bars=True), 8, 8)
    L.add(timeseries("Job start → first audio",
                     "p50 and p95 of the time until the caller hears the greeting.",
                     [(p50("voiceai_voice_first_audio_seconds_bucket"), "p50"),
                      (p95("voiceai_voice_first_audio_seconds_bucket"), "p95")], unit="s"), 8, 8)

    L.row("Appointments")
    L.add(timeseries("Booking attempts, by actor and outcome",
                     "by=ai is the voice agent, by=receptionist the dashboard. conflict = the slot was taken or past "
                     "(some are normal); not_found = the agent invented or reused a slot id; error = bug or outage.",
                     [(per_interval("voiceai_bookings_total", "action, by, outcome", 'action="book"'),
                       "{{by}} {{outcome}}")], stack=True, bars=True), 12, 8)
    L.add(timeseries("Cancellations",
                     "Appointments unbooked by receptionists, by outcome.",
                     [(per_interval("voiceai_bookings_total", "by, outcome", 'action="cancel"'), "{{by}} {{outcome}}")],
                     stack=True, bars=True), 12, 8)

    L.row("Handoff to a human")
    L.add(timeseries("Receptionists online and busy",
                     "online = reachable for an offer (presence in Redis), busy = reserved by a call. online = busy "
                     "means the next caller who wants a person gets nobody.",
                     [(gauge("voiceai_receptionists", "state"), "{{state}}")]), 8, 8)
    L.add(timeseries("Receptionist response time",
                     "Ring → accepted / declined / timeout. Accepting close to the ring time (20 s) means offers are "
                     "noticed late; check sound and browser notifications.",
                     [(p50("voiceai_handoff_offer_response_seconds_bucket", "outcome"), "p50 {{outcome}}"),
                      (p95("voiceai_handoff_offer_response_seconds_bucket", "outcome"), "p95 {{outcome}}")],
                     unit="s"), 8, 8)
    L.add(timeseries("Refused handoff steps and rings that reached no browser",
                     "accept / decline / receptionist_ready / ai_stopped refused = the call had moved on (stale offer); "
                     "receptionist_not_in_room = the dashboard is ready but LiveKit does not see the person (microphone "
                     "permission, network). no_process = the ring went to an API process that no longer exists.",
                     [(per_interval("voiceai_handoff_rejected_total", "transition"), "refused {{transition}}"),
                      (per_interval("voiceai_realtime_deliveries_total", "kind, result", 'result="no_process"'),
                       "{{kind}} {{result}}")], stack=True, bars=True), 8, 8)
    L.add(timeseries("Handoff requested → human on the line",
                     "How long the caller holds between asking for a person and the receptionist's microphone "
                     "opening. `how` says whether the AI confirmed it stopped (ai_stopped) or the API had to force "
                     "the line open (forced:ai_stop_timeout, forced:agent_left_room).",
                     [(p50("voiceai_handoff_time_to_human_seconds_bucket", "how"), "p50 {{how}}"),
                      (p95("voiceai_handoff_time_to_human_seconds_bucket", "how"), "p95 {{how}}")], unit="s"), 12, 8)
    L.add(timeseries("Receptionist offers, by outcome",
                     "accepted is the goal. timeout = nobody picked up within the ring time, declined = pressed "
                     "decline, join_timeout = accepted but never arrived in the LiveKit room (browser/mic problems).",
                     [(per_interval("voiceai_handoff_offers_total", "outcome"), "{{outcome}}")],
                     stack=True, bars=True), 12, 8)
    L.add(timeseries("Handoffs that found nobody, by reason",
                     "no_language_match = no assigned receptionist speaks the caller's language; "
                     "none_online_for_language = they exist but are offline or busy. Both end with the AI offering a "
                     "callback booking.",
                     [(per_interval("voiceai_handoff_failed_total", "reason"), "{{reason}}")],
                     stack=True, bars=True), 8, 8)
    L.add(timeseries("Forced transitions and expired deadlines",
                     "The safety nets firing. forced:* = the AI never acknowledged the handoff; deadline kinds: offer "
                     "(ring timeout), join, aistop, rejoin-receptionist / rejoin-agent (participant dropped out). "
                     "Frequent firing means the voice worker or receptionist clients are misbehaving.",
                     [(per_interval("voiceai_handoff_completed_total", "how", 'how=~"forced.*"'), "{{how}}"),
                      (per_interval("voiceai_handoff_deadlines_expired_total", "kind", 'acted="true"'),
                       "deadline {{kind}}")], stack=True, bars=True), 8, 8)
    L.add(timeseries("Voice control loop: how transitions were learned",
                     "The voice session reacts to API transitions (receptionist ready, call ended, handoff failed). "
                     "detected_via=pubsub is the fast path; reconcile means the Redis pub/sub message was missed and "
                     "the 2 s periodic re-read of the call hash caught it. Any reconcile is a recovered incident.",
                     [(per_interval("voiceai_voice_control_transitions_total", "transition, detected_via"),
                       "{{transition}} via {{detected_via}}")], stack=True, bars=True), 8, 8)
    L.add(logs("Warnings and errors from the api and voice services",
               "Lines carry trace_id / call_id: copy a call id into the Tempo search below.",
               '{service_name=~"voiceai-(api|voice)", deployment_environment=~"$env"} ' + WARN_LOGS), 12, 10)
    L.add(traces("Recent handoff requests (traces)",
                 "Click a trace to see offer_next, accept, receptionist_ready and ai_stopped with their timing. "
                 "Filter in Explore with { span.call_id = \"<id>\" }.",
                 '{ resource.deployment.environment =~ "$env" && name = "handoff.request" }'), 12, 10)
    return dashboard("voiceai-calls", "Voice AI — Calls & handoff",
                     "Call lifecycle, voice latency and the AI → human handoff.", L)


# ----------------------------------------------------------------------------------------------------------------
# Dashboard 2: knowledge ingestion
# ----------------------------------------------------------------------------------------------------------------


def ingestion_dashboard() -> dict:
    L = Layout()
    L.row("Pipeline: upload → outbox → Celery → ingestion")
    L.add(stat("Pending outbox rows", "Rows waiting for the dispatcher. Normally 0–1; a growing number means the "
               "dispatcher is down or cannot reach the Celery broker (Redis).",
               gauge("voiceai_outbox_pending"), thresholds=[("green", None), ("orange", 5), ("red", 50)],
               decimals=0), 4, 4)
    L.add(stat("Oldest pending row", "Age of the oldest undispatched outbox row. Above the poll interval (1 s) "
               "something is wrong with the dispatcher.",
               gauge("voiceai_outbox_oldest_pending_age_seconds"), unit="s",
               thresholds=[("green", None), ("orange", 10), ("red", 60)], decimals=0), 4, 4)
    L.add(stat("p95 queue wait", "Celery publish → task start. Rising = the ingestion worker is down, saturated or "
               "reconnecting to Redis.", p95_range("voiceai_ingestion_queue_wait_seconds_bucket"), unit="s",
               thresholds=[("green", None), ("orange", 5), ("red", 30)], decimals=1), 4, 4)
    L.add(stat("Documents ready", "Successful ingestions in the range.",
               total("voiceai_ingestion_jobs_total", 'result="ready"'),
               thresholds=[("blue", None)], decimals=0), 4, 4)
    L.add(stat("Documents failed", "Permanent failures (corrupt file, no text, S3 object gone) plus retries that gave "
               "up, crashed workers (crashed) and versions stuck in processing (stuck). The owner sees the error in "
               "the UI; the ingestion logs below have the cause.",
               total("voiceai_ingestion_jobs_total", 'result=~"failed|crashed|stuck"'),
               thresholds=[("green", None), ("red", 1)], decimals=0), 4, 4)
    L.add(stat("p95 end-to-end (upload → ready)",
               "Sum of the p95 stage durations plus waits; an estimate of what an owner waits for 'Ready'.",
               "sum(" + p95_range("voiceai_ingestion_stage_duration_seconds_bucket", "stage") + ") + "
               + p95_range("voiceai_outbox_wait_seconds_bucket", selector='event_type="document.ingest"') + " + "
               + p95_range("voiceai_ingestion_queue_wait_seconds_bucket"),
               unit="s", thresholds=[("green", None), ("orange", 30), ("red", 120)], decimals=0), 4, 4)

    L.add(stat("Tasks waiting in Celery", "Length of the ingestion queue in Redis. Growing while nothing becomes ready = "
               "the ingestion worker is down or stuck.", gauge("voiceai_ingestion_queue_depth"),
               thresholds=[("green", None), ("orange", 5), ("red", 20)], decimals=0), 4, 4)
    L.add(stat("Outbox rows given up", "Rows with status failed (10 attempts used up): a document that will never be "
               "processed or files left in S3. Needs a human; stays until the row is fixed or deleted.",
               gauge("voiceai_outbox_failed"), thresholds=[("green", None), ("red", 1)], decimals=0), 4, 4)
    L.add(stat("Uploads that failed", "Accepted files that could not be stored (S3 or database error).",
               total("voiceai_documents_uploads_total", 'outcome=~".*_failed"'),
               thresholds=[("green", None), ("red", 1)], decimals=0), 4, 4)
    L.add(stat("Uploads rejected", "Wrong type or too large: many of them suggest the UI should explain the limits.",
               total("voiceai_documents_uploads_total", 'outcome=~"rejected_.*"'),
               thresholds=[("blue", None)], decimals=0), 4, 4)
    L.add(stat("Documents deleted", "Deleted by their owners; the dispatcher purges the files (event document.purge_s3).",
               total("voiceai_documents_deleted_total"), thresholds=[("blue", None)], decimals=0), 4, 4)
    L.add(stat("Searches that found nothing", "Share of knowledge searches without a single passage: questions the "
               "documents do not answer.",
               share(count("voiceai_rag_searches_total", 'outcome="empty"'), count("voiceai_rag_searches_total")),
               unit="percentunit", thresholds=[("green", None), ("orange", 0.2), ("red", 0.5)], decimals=0), 4, 4)

    L.add(timeseries("Where a document waits (p95)",
                     "outbox wait = row written by the API → picked up by the dispatcher; queue wait = Celery publish "
                     "→ worker start. Both should be around a second. Spikes in one of them name the culprit.",
                     [(p95("voiceai_outbox_wait_seconds_bucket", "event_type"), "outbox {{event_type}}"),
                      (p95("voiceai_ingestion_queue_wait_seconds_bucket"), "celery queue")], unit="s"), 12, 8)
    L.add(timeseries("Ingestion stage durations (p95)",
                     "download = S3, extract = pypdf/python-docx, chunk = tokenisation, embed = OpenAI embeddings "
                     "(usually dominant), store = pgvector write. A slow stage tells you which dependency to look at.",
                     [(p95("voiceai_ingestion_stage_duration_seconds_bucket", "stage"), "{{stage}}")],
                     unit="s"), 12, 8)
    L.add(timeseries("Outbox dispatch results",
                     "ok is normal. retry = the Celery broker or S3 was unavailable, the row backs off "
                     "exponentially; failed = given up after 10 attempts (the document shows 'Could not schedule "
                     "processing').",
                     [(per_interval("voiceai_outbox_dispatched_total", "event_type, result"),
                       "{{event_type}} {{result}}")], stack=True, bars=True), 12, 8)
    L.add(timeseries("Ingestion task outcomes",
                     "ready / already_ready (idempotent redelivery) are fine. retry = transient S3/OpenAI error, "
                     "failed = permanent, crashed = worker died repeatedly on this file, stuck = processing never "
                     "finished and the dispatcher marked it failed, missing = deleted meanwhile.",
                     [(per_interval("voiceai_ingestion_jobs_total", "result"), "{{result}}")],
                     stack=True, bars=True), 12, 8)
    L.add(timeseries("Chunks per document",
                     "Average chunk count of processed documents; a sudden drop with the same kind of files suggests "
                     "extraction problems.",
                     [(count("voiceai_ingestion_chunks_sum", window="$__interval") + " / "
                       + count("voiceai_ingestion_chunks_count", window="$__interval"), "avg chunks")]), 8, 8)
    L.add(timeseries("OpenAI HTTP latency (p95) by service",
                     "Embedding and LLM calls as seen by httpx. Compare the ingestion worker (batch embeddings) with "
                     "the api (query embeddings for search).",
                     [(p95("http_client_request_duration_seconds_bucket", "job",
                           'server_address=~".*openai.com"'), "{{job}}")], unit="s"), 8, 8)
    L.add(timeseries("OpenAI HTTP errors and rate limits",
                     "429 = rate limited (the worker retries with backoff), 5xx = provider trouble.",
                     [(per_interval("http_client_request_duration_seconds_count", "job, http_response_status_code",
                                    'server_address=~".*openai.com", http_response_status_code!~"2.."'),
                       "{{job}} {{http_response_status_code}}")],
                     stack=True, bars=True), 8, 8)
    L.row("Knowledge search and OpenAI")
    L.add(timeseries("Knowledge searches, by caller and outcome",
                     "voice = the agent looks something up while the caller waits. empty = no passage found, error = the "
                     "embedding call or the database failed (the agent then says the knowledge base is unreachable).",
                     [(per_interval("voiceai_rag_searches_total", "caller, outcome"), "{{caller}} {{outcome}}")],
                     stack=True, bars=True), 8, 8)
    L.add(timeseries("Knowledge search duration",
                     "Query → result. voice should stay below a second; the spans rag.embed_query, rag.vector_search and "
                     "rag.keyword_search in the trace show which part is slow.",
                     [(p50("voiceai_rag_search_duration_seconds_bucket", "caller"), "p50 {{caller}}"),
                      (p95("voiceai_rag_search_duration_seconds_bucket", "caller"), "p95 {{caller}}")], unit="s"), 8, 8)
    L.add(timeseries("LLM fallbacks hidden from the user",
                     "rerank failed = results keep the fused order; answer failed = 'I could not find this'. Users cannot "
                     "tell these from normal results, so this panel is the only sign.",
                     [(per_interval("voiceai_rag_llm_failures_total", "operation"), "{{operation}}")],
                     stack=True, bars=True), 8, 8)
    L.add(timeseries("OpenAI tokens outside the voice agent",
                     "embed_documents (ingestion), embed_query (search), rerank and answer; input and output.",
                     [(per_interval("voiceai_openai_tokens_total", "operation, kind"), "{{operation}} {{kind}}")],
                     stack=True, bars=True), 12, 8)
    L.add(timeseries("OpenAI errors outside the voice agent",
                     "By operation and error class: RateLimitError (quota), AuthenticationError (key), "
                     "APITimeoutError / APIConnectionError (network or outage).",
                     [(per_interval("voiceai_openai_errors_total", "operation, kind"), "{{operation}} {{kind}}")],
                     stack=True, bars=True), 12, 8)

    L.row("Logs and traces")
    L.add(logs("Dispatcher and ingestion warnings/errors",
               "Each line carries trace_id and version_id.",
               '{service_name=~"voiceai-(dispatcher|ingestion)", deployment_environment=~"$env"} ' + WARN_LOGS), 12, 10)
    L.add(traces("Recent document uploads (one trace per document)",
                 "Each trace spans the API upload, the outbox dispatch (attribute outbox.wait_s), the Celery publish "
                 "and the ingestion task with its download / extract / chunk / embed / store children.",
                 '{ resource.deployment.environment =~ "$env" && name = "document.upload" }'), 12, 10)
    return dashboard("voiceai-ingestion", "Voice AI — Knowledge ingestion",
                     "Document upload → S3 → outbox → Celery → embeddings → pgvector.", L)


# ----------------------------------------------------------------------------------------------------------------
# Dashboard 3: service health
# ----------------------------------------------------------------------------------------------------------------


def services_dashboard() -> dict:
    L = Layout()
    L.row("Processes")
    L.add(timeseries("Processes reporting telemetry, per service",
                     "Count of distinct service instances seen in the last export interval. api should show "
                     "WEB_CONCURRENCY processes, ingestion its concurrency, voice one per idle/active job process. A "
                     "drop to 0 means the service is down or cannot reach the collector.",
                     [("count by (job) (count by (job, instance) (target_info" + app('job=~"voiceai/.*"') + "))",
                       "{{job}}")]), 12, 7)
    L.add(timeseries("Open WebSockets, by role",
                     "Receptionist sockets are what makes a receptionist 'online' for handoffs; a drop to zero during "
                     "business hours means the realtime gateway or the frontend lost connectivity.",
                     [("sum by (role) (voiceai_ws_connections" + app() + ")", "{{role}}")]), 12, 7)

    L.add(timeseries("Memory per process",
                     "Resident memory. Kubernetes kills a container at its limit (OOMKilled): a steady climb is a "
                     "leak, a saw-tooth that ends in a new process is the kill. One line per process; a voice job is one call.",
                     [("max by (job, instance) (process_memory_usage_bytes" + app() + ")", "{{job}} {{instance}}")],
                     unit="bytes"), 8, 8)
    L.add(timeseries("CPU per service",
                     "CPU seconds used per second, all processes of a service together (1 = one full core).",
                     [("sum by (job) (rate(process_cpu_time_seconds_total" + app() + "[$__rate_interval]))", "{{job}}")]),
          8, 8)
    L.add(timeseries("Event-loop lag (api, p95)",
                     "How late a 1 s timer fires. Above 0.1 s something blocks the loop (CPU work or a synchronous call in "
                     "an async handler) and every request, WebSocket and deadline of that process waits.",
                     [(p95("voiceai_event_loop_lag_seconds_bucket", "job"), "{{job}}")], unit="s"), 8, 8)
    L.add(timeseries("Background loops: time since the last success",
                     "deadline_sweeper, realtime_subscriber and outbox_dispatcher should stay around a second, call_reaper "
                     "and the housekeeping tasks around a minute. A climbing line = the loop hangs or only fails; "
                     "handoffs, live updates or document processing have silently stopped.",
                     [("max by (job, task) (voiceai_background_last_success_age_seconds" + app() + ")",
                       "{{job}} {{task}}")], unit="s"), 8, 8)
    L.add(timeseries("Background loops: failed iterations",
                     "Each failure is logged with its traceback; the loops retry.",
                     [(per_interval("voiceai_background_errors_total", "job, task"), "{{job}} {{task}}")],
                     stack=True, bars=True), 8, 8)
    L.add(timeseries("Database connections in use, per process",
                     "Checked-out pool connections. The api's limit is 15 per process (5 + 10 overflow); at the limit "
                     "requests queue and then fail. A plateau without traffic is a connection leak.",
                     [("max by (job, instance) (db_client_connections_usage" + app('state="used"') + ")",
                       "{{job}} {{instance}}")]), 8, 8)

    L.row("Sign-in and realtime")
    L.add(timeseries("Sign-in attempts, by result",
                     "invalid spikes = somebody is guessing passwords; locked_out = the limit stopped them (or a user "
                     "cannot get in).",
                     [(per_interval("voiceai_auth_logins_total", "role, result"), "{{role}} {{result}}")],
                     stack=True, bars=True), 8, 8)
    L.add(timeseries("WebSockets refused and closed",
                     "refused: missing_ticket / invalid_ticket (expired or reused). closed: client = normal, idle = no "
                     "heartbeat for 60 s (sleeping laptop, lost network), protocol / error = look at the logs.",
                     [(per_interval("voiceai_ws_rejected_total", "reason"), "refused {{reason}}"),
                      (per_interval("voiceai_ws_closed_total", "role, reason"), "closed {{role}} {{reason}}")],
                     stack=True, bars=True), 8, 8)
    L.add(timeseries("Realtime deliveries, by result",
                     "delivered = an API process owning the socket received the event; offline = the user has no socket "
                     "(normal for owners who are away); no_process = the process is gone, the event is lost.",
                     [(per_interval("voiceai_realtime_deliveries_total", "kind, result"), "{{kind}} {{result}}")],
                     stack=True, bars=True), 8, 8)

    L.row("HTTP (api)")
    L.add(timeseries("Requests, by route",
                     "Traffic shape (requests per interval). /api/health is excluded from instrumentation.",
                     [(per_interval("http_server_request_duration_seconds_count", "http_route",
                                    'job="voiceai/voiceai-api"'), "{{http_route}}")], bars=True, stack=True), 8, 8)
    L.add(timeseries("5xx responses, by route",
                     "Server errors. The logs panel at the bottom shows the traceback with the same trace_id.",
                     [(per_interval("http_server_request_duration_seconds_count", "http_route",
                                    'job="voiceai/voiceai-api", http_response_status_code=~"5.."'), "{{http_route}}")],
                     bars=True, stack=True), 8, 8)
    L.add(timeseries("p95 latency, by route",
                     "Slow routes. /internal/* are called by the voice agent while the caller waits, so they matter "
                     "most; knowledge/search includes the OpenAI embedding call.",
                     [(p95("http_server_request_duration_seconds_bucket", "http_route",
                           'job="voiceai/voiceai-api"'), "{{http_route}}")], unit="s"), 8, 8)
    L.add(timeseries("Voice → API internal calls (p95) and failures",
                     "The voice worker's httpx client talking to the api over the private network. Latency here adds "
                     "directly to the caller's wait; status 0 / 5xx means the api was unreachable.",
                     [(p95("http_client_request_duration_seconds_bucket", "http_response_status_code",
                           'job="voiceai/voiceai-voice"'), "p95 status {{http_response_status_code}}")],
                     unit="s"), 8, 8)
    L.add(timeseries("LiveKit webhooks, by event and result",
                     "recorded/ended/scheduled/noop are normal; rejected = the signing key does not match "
                     "LIVEKIT_API_KEY (check the LiveKit Cloud webhook settings); duplicate = LiveKit retried.",
                     [(per_interval("voiceai_webhooks_livekit_total", "event, result"), "{{event}} {{result}}")],
                     stack=True, bars=True), 8, 8)
    L.add(timeseries("Stale-call reaper actions",
                     "Calls ended by the periodic reaper. max_duration after 4 h; state_lost = the Redis routing "
                     "record disappeared (Redis restart / eviction) while Postgres still had the call running.",
                     [(per_interval("voiceai_calls_reaped_total", "reason"), "{{reason}}")],
                     stack=True, bars=True), 8, 8)

    L.row("Dependencies (from spans)")
    L.add(timeseries("Postgres and Redis client span latency (p95), by service",
                     "Span metrics generated by Tempo from client spans (SQLAlchemy and redis instrumentation). "
                     "Shows database/Redis slowness per service without instrumenting the servers. Needs Tempo's "
                     "metrics generator (on in otel-lgtm; in Grafana Cloud: Observability → Configuration → Traces "
                     "metrics generation → General → Activate).",
                     [(span_latency_p95('service=~"voiceai-.*", span_kind="SPAN_KIND_CLIENT", '
                                        'span_name!~"(GET|POST|PATCH|PUT|DELETE)( .*)?"'),
                       "{{service}} {{span_name}}")], unit="s"), 12, 8)
    L.add(timeseries("Errored spans, by service and operation",
                     "Any span that ended with status ERROR (exceptions recorded). Click through to Tempo with "
                     "{ status = error && resource.service.name = \"voiceai-api\" }.",
                     [(per_interval("traces_spanmetrics_calls_total", "service, span_name",
                                    'service=~"voiceai-.*", status_code="STATUS_CODE_ERROR"', scope=plain),
                       "{{service}} {{span_name}}")], bars=True, stack=True), 12, 8)

    L.row("Cost and collector")
    L.add(timeseries("LLM tokens (voice)",
                     "OpenAI usage from LiveKit's metrics. Input tokens grow with the conversation; a jump without "
                     "more calls means longer prompts (knowledge passages, tool results).",
                     [(count("lk_agents_usage_llm_input_tokens_total", window="$__interval"), "input"),
                      (count("lk_agents_usage_llm_output_tokens_total", window="$__interval"), "output")],
                     bars=True, stack=True), 8, 8)
    L.add(timeseries("Speech seconds (voice)",
                     "Deepgram audio in and ElevenLabs audio out, the two per-minute billed providers.",
                     [(count("lk_agents_usage_stt_audio_duration_seconds_total", window="$__interval"), "STT audio"),
                      (count("lk_agents_usage_tts_audio_duration_seconds_total", window="$__interval"), "TTS audio")],
                     unit="s", bars=True, stack=True), 8, 8)
    L.add(timeseries("Alloy export queue and failed sends (deployed environments)",
                     "From each environment's Alloy collector. queue_size climbing = Grafana Cloud is not accepting data "
                     "(the volume-backed queue holds it); send_failed > 0 = retries exhausted, data was dropped. "
                     "Empty locally (otel-lgtm has no Alloy).",
                     [("max(otelcol_exporter_queue_size)", "queue size"),
                      (count("otelcol_exporter_send_failed_spans_total", scope=plain, window="$__interval"),
                       "failed spans"),
                      (count("otelcol_exporter_send_failed_log_records_total", scope=plain, window="$__interval"),
                       "failed logs"),
                      (count("otelcol_exporter_send_failed_metric_points_total", scope=plain, window="$__interval"),
                       "failed metric points")]), 8, 8)
    L.add(logs("All warnings and errors",
               "Every service; each line has service_name, trace_id and span_id as structured metadata.",
               '{service_namespace="voiceai", deployment_environment=~"$env"} ' + WARN_LOGS), 24, 10)
    return dashboard("voiceai-services", "Voice AI — Service health",
                     "RED metrics per route, dependencies, webhooks, reaper, cost and the collector.", L)


def _substitute(obj, mapping: dict[str, str]):
    if isinstance(obj, dict):
        if obj.get("uid", "").startswith("__") and obj.get("uid", "").endswith("__") and "type" in obj:
            return {"type": obj["type"], "uid": mapping[obj["type"]]}
        return {k: _substitute(v, mapping) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute(v, mapping) for v in obj]
    return obj


def main() -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / "cloud").mkdir(exist_ok=True)
    for build, name in ((calls_dashboard, "calls-and-handoff"), (ingestion_dashboard, "knowledge-ingestion"),
                        (services_dashboard, "service-health")):
        raw = build()
        local = _substitute(raw, LOCAL_DS)
        (OUT / f"{name}.json").write_text(json.dumps(local, indent=1) + "\n", encoding="utf-8")
        cloud = _substitute(raw, CLOUD_DS)
        cloud = {"__inputs": CLOUD_INPUTS, "__requires": [], **cloud}
        (OUT / "cloud" / f"{name}.json").write_text(json.dumps(cloud, indent=1) + "\n", encoding="utf-8")
        print(f"{name}: {sum(1 for p in raw['panels'] if p['type'] != 'row')} panels")


if __name__ == "__main__":
    main()
