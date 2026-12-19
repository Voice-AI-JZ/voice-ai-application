"""Alert rules as code, applied over Grafana's HTTP API.

    python infra/grafana/alerts.py show                       # the rules, without touching anything
    python infra/grafana/alerts.py apply --email you@example.com
    python infra/grafana/alerts.py status                     # state and health of every rule

`GRAFANA_URL` and `GRAFANA_SERVICE_ACCOUNT_TOKEN` (role Editor) come from the environment or `secrets.txt`. The e-mail
address is an argument and lives only in Grafana: this repository is public. `apply` can be repeated: it creates or
updates the folder, the contact point and the rules below (uids `voiceai-…`) and touches nothing else. Each rule names
its contact point, so the stack's notification policies stay as they are. Edits made in the UI to these rules are
overwritten by the next `apply`.

Every rule must be worth an e-mail: something a caller, receptionist or owner suffers from, or a loop that silently
stopped. Expressions use `rise()` (see build_dashboards.py): a voice process lives for one call, so `increase()` would
never see its failures.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dashboards import rise

SECRETS_FILE = Path(__file__).resolve().parents[2] / "secrets.txt"
FOLDER_UID, FOLDER_TITLE = "voiceai-alerts", "Voice AI alerts"
RULE_GROUP = "voiceai"
CONTACT_UID, CONTACT_NAME = "voiceai-email", "Voice AI e-mail"
PROMETHEUS, LOKI = "prometheus", "loki"
DATASOURCE_UIDS = {  # Grafana Cloud, and the local grafana/otel-lgtm container
    "cloud": {PROMETHEUS: "grafanacloud-prom", LOKI: "grafanacloud-logs"},
    "local": {PROMETHEUS: "prometheus", LOKI: "loki"},
}
WINDOW = "5m"
SERVICES = ("api", "voice", "dispatcher", "ingestion")
FAST_LOOPS = "deadline_sweeper|realtime_subscriber|outbox_dispatcher"  # run about once a second
# ERROR lines of a healthy system. LiveKit's native library writes these when a room is deleted, i.e. after every call;
# nothing broader is excluded, so its real connection errors still alert.
ROUTINE_ERRORS = "publisher data channel .* closed unexpectedly"
SLOW_LOOPS = "call_reaper|outbox_purge|stuck_processing_check"  # run about once a minute


@dataclass(frozen=True)
class Rule:
    uid: str
    title: str
    severity: str  # critical: somebody is affected now; warning: look at it today
    expr: str  # alerts on every returned series with a value above zero
    summary: str
    description: str
    pending: str = "0s"
    datasource: str = PROMETHEUS


def rules(env: str = "production") -> list[Rule]:
    scope = f'deployment_environment="{env}"'

    def rose(metric: str, by: str, selector: str) -> str:
        return f"sum by ({by}) ({rise(metric, '{' + selector + ', ' + scope + '}', WINDOW)}) > 0"

    def named(expr: str, label: str, text: str, source: str = "") -> str:
        """Give every branch of an `or` the same label, so the message can say which one it was."""
        return f'label_replace({expr}, "{label}", "{text}", "{source}", "(.*)")'

    return [
        Rule(
            "voiceai-service-down", "A service is down or not reporting", "critical",
            " or ".join(
                f'absent_over_time(process_memory_usage_bytes{{job="voiceai/voiceai-{service}", {scope}}}[{WINDOW}])'
                for service in SERVICES
            ),
            "{{ $labels.job }} has sent no telemetry for 5 minutes",
            "The service is stopped, crash-looping or cannot reach Alloy. All four at once: Alloy or the connection to "
            "Grafana Cloud is the problem. api down = no calls or logins; voice down = callers hear ringing; dispatcher "
            "or ingestion down = uploads stay unprocessed. Check that workload in Argo CD and its pod logs "
            "(kubectl -n <env> logs deploy/voiceai-<service>).",
            pending="2m",
        ),
        Rule(
            "voiceai-caller-waiting", "A caller is waiting and no AI answers", "critical",
            f'max(voiceai_calls_active{{state="initiated", {scope}}}) > 0',
            "{{ printf \"%.0f\" $values.A.Value }} call(s) have been ringing for 2 minutes without the AI",
            "Calls are started but no voice worker registers (normally within seconds). Check the voice service: is it "
            "running, does AGENT_NAME match the api's, does LiveKit Cloud list the worker? A browser closed before "
            "joining the room looks the same until the reaper ends that call.",
            pending="2m",
        ),
        Rule(
            "voiceai-voice-session-failed", "A voice session failed", "critical",
            " or ".join([
                named(rose("voiceai_voice_jobs_total", "outcome", 'outcome=~"startup_failed|control_failed|lost"'),
                      "failure", "job outcome: $1", "outcome"),
                named(rose("voiceai_voice_sessions_closed_total", "reason", 'reason="error"'),
                      "failure", "session closed on an error, the caller heard nothing"),
                named(rose("voiceai_voice_provider_errors_total", "provider", 'recoverable="false"'),
                      "failure", "unrecoverable provider error: $1 (stt = Deepgram, llm = OpenAI, tts = ElevenLabs)",
                      "provider"),
            ]),
            "Voice: {{ $labels.failure }}",
            "A live call was affected. Find it in Tempo with { name = \"voice.call\" && status = error }, then use its "
            "call_id in Loki. For provider errors check the provider's status page, quota and API key.",
        ),
        Rule(
            "voiceai-call-start-failing", "Calls cannot start", "critical",
            rose("voiceai_calls_start_failed_total", "reason",
                 'reason=~"livekit_not_configured|redis_unavailable|error"'),
            "Starting a call fails: {{ $labels.reason }}",
            "livekit_not_configured = LIVEKIT_* variables missing on the api; redis_unavailable = the api cannot reach "
            "Redis; error = an unexpected exception (see the api's error log). Callers see an error message.",
        ),
        Rule(
            "voiceai-api-5xx", "The API returns server errors", "critical",
            rose("http_server_request_duration_seconds_count", "http_route",
                 'job="voiceai/voiceai-api", http_response_status_code=~"5.."'),
            "{{ printf \"%.0f\" $values.A.Value }} server error(s) on {{ $labels.http_route }} in 5 minutes",
            "Loki shows the traceback: {service_name=\"voiceai-api\"} |= \"Unhandled error\"; its trace_id opens the "
            "request in Tempo. /internal/* routes are called by the voice agent while a caller is waiting.",
        ),
        Rule(
            "voiceai-loop-stuck", "A background loop has stopped working", "critical",
            f'max by (job, task) (voiceai_background_last_success_age_seconds{{task=~"{FAST_LOOPS}", {scope}}}) > 60'
            f' or max by (job, task) (voiceai_background_last_success_age_seconds{{task=~"{SLOW_LOOPS}", {scope}}})'
            " > 300",
            "{{ $labels.task }} in {{ $labels.job }} has not succeeded for {{ printf \"%.0f\" $values.A.Value }} s",
            "It hangs or only fails, usually because Redis or Postgres is unreachable (the service's error log says "
            "which). deadline_sweeper: unanswered handoffs never move on. realtime_subscriber: receptionists get no "
            "rings. outbox_dispatcher: uploads are not processed. call_reaper: dead calls stay open.",
            pending="1m",
        ),
        Rule(
            "voiceai-documents-stuck", "Documents are not being processed", "critical",
            " or ".join([
                named(f"max(voiceai_outbox_oldest_pending_age_seconds{{{scope}}}) > 300",
                      "problem", "an outbox row has been waiting for more than 5 minutes (dispatcher, Redis or S3)"),
                named(f"max(min_over_time(voiceai_ingestion_queue_depth{{{scope}}}[10m])) > 0",
                      "problem", "tasks have been waiting in Celery for 10 minutes (ingestion worker)"),
                named(f"max(voiceai_outbox_failed{{{scope}}}) > 0",
                      "problem", "outbox rows were given up on (for deletions: does the IAM user have s3:DeleteObject?)"),
                named(rose("voiceai_ingestion_jobs_total", "result", 'result=~"failed|crashed|stuck"'),
                      "problem", "ingestion ended with: $1", "result"),
            ]),
            "Documents: {{ $labels.problem }}",
            "Uploads do not become searchable, or deleted files stay in S3. The dispatcher and ingestion logs name the "
            "cause; document.upload traces in Tempo show where a document waited.",
        ),
        Rule(
            "voiceai-error-logs", "Errors in the logs", "warning",
            f'sum by (service_name) (count_over_time({{service_namespace="voiceai", {scope}}} != "Unhandled error in" '
            f'!~ "{ROUTINE_ERRORS}" | severity_text=~"ERROR|FATAL" [{WINDOW}]))',
            "{{ printf \"%.0f\" $values.A.Value }} error line(s) from {{ $labels.service_name }} in 5 minutes",
            "Everything the other rules do not cover. Loki: {service_name=\"{{ $labels.service_name }}\"} "
            "| severity_text=~\"ERROR|FATAL\". Failed API requests are reported by the 5xx rule instead.",
            datasource=LOKI,
        ),
    ]


def payload(rule: Rule, datasources: dict[str, str]) -> dict:
    uid = datasources[rule.datasource]
    query = {"refId": "A", "expr": rule.expr, "instant": True, "range": False, "intervalMs": 60_000,
             "maxDataPoints": 43_200, "datasource": {"type": rule.datasource, "uid": uid}}
    if rule.datasource == LOKI:
        query["queryType"] = "instant"
    return {
        "uid": rule.uid,
        "orgID": 1,
        "title": rule.title,
        "folderUID": FOLDER_UID,
        "ruleGroup": RULE_GROUP,
        "condition": "C",
        "for": rule.pending,
        # Every expression returns nothing while all is well. A query that cannot run must not look like that.
        "noDataState": "OK",
        "execErrState": "Error",
        "data": [
            {"refId": "A", "relativeTimeRange": {"from": 600, "to": 0}, "datasourceUid": uid, "model": query},
            {"refId": "C", "relativeTimeRange": {"from": 0, "to": 0}, "datasourceUid": "__expr__",
             "model": {"refId": "C", "type": "threshold", "expression": "A",
                       "conditions": [{"evaluator": {"type": "gt", "params": [0]}}]}},
        ],
        "annotations": {"summary": rule.summary, "description": rule.description},
        "labels": {"severity": rule.severity, "app": "voiceai"},
        "notification_settings": {
            "receiver": CONTACT_NAME, "group_by": ["grafana_folder", "alertname"], "group_wait": "30s",
            "group_interval": "5m", "repeat_interval": "12h",
        },
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # the token must not follow a redirect to another host
        return None


class Grafana:
    def __init__(self, url: str, authorization: str):
        parts = urllib.parse.urlsplit(url.strip())
        local = parts.hostname in ("127.0.0.1", "localhost")
        if not parts.hostname or (parts.scheme != "https" and not local):
            raise SystemExit("GRAFANA_URL must be an https:// address")
        self.base = f"{parts.scheme}://{parts.netloc}"
        self.target = "local" if local else "cloud"
        self._authorization = authorization
        self._opener = urllib.request.build_opener(_NoRedirect)

    def call(self, method: str, path: str, body: dict | None = None, *, missing_ok: bool = False):
        request = urllib.request.Request(
            self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": self._authorization, "Content-Type": "application/json",
                     "X-Disable-Provenance": "true"},  # keeps the rules editable (and mutable) in the UI
        )
        try:
            with self._opener.open(request, timeout=60) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and missing_ok:
                return None
            raise SystemExit(f"{method} {path}: HTTP {exc.code} {exc.read()[:500].decode('utf-8', 'replace')}") from None
        return json.loads(raw) if raw.strip() else None


def setting(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    if not SECRETS_FILE.is_file():
        return None
    match = re.search(rf"^{name}\s*=\s*(.+?)\s*$", SECRETS_FILE.read_text(encoding="utf-8-sig"), re.MULTILINE)
    return match.group(1).strip("\"'") if match else None


def connect() -> Grafana:
    url, token = setting("GRAFANA_URL"), setting("GRAFANA_SERVICE_ACCOUNT_TOKEN")
    if not url or not token:
        raise SystemExit("GRAFANA_URL and GRAFANA_SERVICE_ACCOUNT_TOKEN are needed (environment or secrets.txt)")
    return Grafana(url, f"Bearer {token}")


def apply(grafana: Grafana, email: str | None, env: str = "production") -> list[str]:
    done = []
    if grafana.call("GET", f"/api/folders/{FOLDER_UID}", missing_ok=True) is None:
        grafana.call("POST", "/api/folders", {"uid": FOLDER_UID, "title": FOLDER_TITLE})
        done.append(f"folder created: {FOLDER_TITLE}")

    contacts = grafana.call("GET", "/api/v1/provisioning/contact-points") or []
    exists = any(c["uid"] == CONTACT_UID for c in contacts)
    if email:
        contact = {"uid": CONTACT_UID, "name": CONTACT_NAME, "type": "email",
                   "settings": {"addresses": email, "singleEmail": True}, "disableResolveMessage": False}
        if exists:
            grafana.call("PUT", f"/api/v1/provisioning/contact-points/{CONTACT_UID}", contact)
        else:
            grafana.call("POST", "/api/v1/provisioning/contact-points", contact)
        done.append(f"contact point {'updated' if exists else 'created'}: {CONTACT_NAME}")
    elif not exists:
        raise SystemExit("the contact point does not exist yet: run apply with --email")

    for rule in rules(env):
        body = payload(rule, DATASOURCE_UIDS[grafana.target])
        path = f"/api/v1/provisioning/alert-rules/{rule.uid}"
        if grafana.call("GET", path, missing_ok=True) is None:
            grafana.call("POST", "/api/v1/provisioning/alert-rules", body)
            done.append(f"rule created: {rule.title}")
        else:
            grafana.call("PUT", path, body)
            done.append(f"rule updated: {rule.title}")
    return done


def status(grafana: Grafana) -> list[dict]:
    """State as Grafana evaluates it: inactive | pending | firing, and the health of the last evaluation."""
    groups = grafana.call("GET", "/api/prometheus/grafana/api/v1/rules")["data"]["groups"]
    return [
        {"uid": rule.get("uid"), "title": rule["name"], "state": rule["state"], "health": rule["health"],
         "error": rule.get("lastError", ""), "evaluated": rule.get("lastEvaluation", ""),
         "firing": [a["annotations"].get("summary") for a in rule.get("alerts") or [] if a["state"] == "Alerting"]}
        for group in groups if group.get("folderUid") == FOLDER_UID or group.get("file") == FOLDER_TITLE
        for rule in group["rules"]
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["show", "apply", "status"])
    parser.add_argument("--email", help="where alerts go; needed the first time, later only to change it")
    parser.add_argument("--env", default="production", help="deployment_environment the rules watch")
    args = parser.parse_args()
    if args.command == "show":
        for rule in rules(args.env):
            print(f"[{rule.severity}] {rule.title} (for {rule.pending})\n    {rule.expr}\n")
    elif args.command == "apply":
        print("\n".join(apply(connect(), args.email, args.env)))
    else:
        for rule in status(connect()):
            print(f"{rule['state']:9} {rule['health']:6} {rule['title']}  {rule['error']} {rule['firing'] or ''}")


if __name__ == "__main__":
    main()
