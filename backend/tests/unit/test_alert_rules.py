"""infra/grafana/alerts.py: the rules name metrics and label values the code really exports, and applying them is safe."""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
GRAFANA_DIR = REPO / "infra" / "grafana"


@pytest.fixture(scope="module")
def alerts():
    sys.path.insert(0, str(GRAFANA_DIR))
    try:
        spec = importlib.util.spec_from_file_location("grafana_alerts", GRAFANA_DIR / "alerts.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["grafana_alerts"] = module
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.path.remove(str(GRAFANA_DIR))
        sys.modules.pop("grafana_alerts", None)


def exported_names() -> set[str]:
    """Prometheus names of every instrument created in app/telemetry (parsed, so nothing has to be recorded)."""
    names = set()
    for module in ("metrics.py", "runtime.py"):
        tree = ast.parse((REPO / "backend" / "app" / "telemetry" / module).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "").startswith("create_")):
                continue
            unit = next((k.value.value for k in node.keywords if k.arg == "unit"), "")
            name = node.args[0].value.replace(".", "_") + {"s": "_seconds", "By": "_bytes"}.get(unit, "")
            names.add(name + ("_total" if node.func.attr in ("create_counter", "create_observable_counter") else ""))
    return names


def test_rules_are_complete_and_unique(alerts) -> None:
    rules = alerts.rules()
    assert len({r.uid for r in rules}) == len({r.title for r in rules}) == len(rules) == 8
    for rule in rules:
        assert rule.uid.startswith("voiceai-") and len(rule.uid) <= 40  # Grafana's uid limit; also what `apply` owns
        assert rule.severity in ("critical", "warning") and rule.summary and len(rule.description) > 60


def test_rules_only_use_metrics_the_code_exports(alerts) -> None:
    known = exported_names()
    assert "voiceai_voice_jobs_total" in known and "voiceai_background_last_success_age_seconds" in known
    used = {m for r in alerts.rules() for m in re.findall(r"\b(?:voiceai|process)_[a-z_]+(?=\{)", r.expr)}
    assert len(used) >= 9 and used <= known, used - known


def test_rules_only_name_loops_and_services_that_exist(alerts) -> None:
    source = "".join(p.read_text(encoding="utf-8") for p in (REPO / "backend" / "app").rglob("*.py"))
    for task in f"{alerts.FAST_LOOPS}|{alerts.SLOW_LOOPS}".split("|"):
        assert f'heartbeats.beat("{task}")' in source, task
    for service in alerts.SERVICES:
        assert re.search(rf'configure(_telemetry)?\("{service}"', source), service


@pytest.mark.parametrize("env", ["production", "staging"])
def test_every_selector_is_limited_to_the_environment(alerts, env: str) -> None:
    for rule in alerts.rules(env):
        selectors = re.findall(r"\b[a-z_]+\{([^}]*)\}|\((?=\{)\{([^}]*)\}", rule.expr)
        for selector in selectors:
            assert f'deployment_environment="{env}"' in "".join(selector), (rule.uid, selector)
        assert selectors, rule.uid


def test_counters_are_never_read_with_increase_or_rate(alerts) -> None:
    for rule in alerts.rules():
        assert not re.search(r"\b(increase|rate)\(", rule.expr), rule.uid


def test_the_log_rule_ignores_only_what_every_call_logs(alerts) -> None:
    """Seen on production: six of these lines at the end of an ordinary call would mean an e-mail after every call."""
    [rule] = [r for r in alerts.rules() if r.datasource == "loki"]
    assert f'!~ "{alerts.ROUTINE_ERRORS}"' in rule.expr
    line = "livekit::rtc_engine::rtc_session - publisher data channel '_reliable' closed unexpectedly"
    assert re.search(alerts.ROUTINE_ERRORS, line)
    for real in (
        "livekit::signal_client - failed to connect",
        "Call 1: control loop failed; leaving the call",
        "the voice session closed on an unrecoverable error",
    ):
        assert not re.search(alerts.ROUTINE_ERRORS, real)


def test_payload_routes_directly_and_reports_broken_queries(alerts) -> None:
    for rule in alerts.rules():
        body = alerts.payload(rule, alerts.DATASOURCE_UIDS["cloud"])
        assert body["notification_settings"]["receiver"] == alerts.CONTACT_NAME  # no change to notification policies
        assert body["noDataState"] == "OK" and body["execErrState"] == "Error"
        assert body["data"][0]["datasourceUid"] == f"grafanacloud-{'logs' if rule.datasource == 'loki' else 'prom'}"


def test_the_token_never_leaves_over_plain_http_or_a_redirect(alerts) -> None:
    with pytest.raises(SystemExit):
        alerts.Grafana("http://example.grafana.net", "Bearer x")
    assert alerts.Grafana("https://example.grafana.net/some/path", "Bearer x").base == "https://example.grafana.net"
    assert alerts._NoRedirect().redirect_request(None, None, 302, "", {}, "https://elsewhere.example") is None


def test_no_address_or_stack_is_committed() -> None:
    """The repository is public: recipients and the stack's URL live in Grafana and secrets.txt only."""
    for path in [*GRAFANA_DIR.rglob("*.py"), REPO / "docs" / "deployment.md"]:
        text = path.read_text(encoding="utf-8")
        for address in re.findall(r"[\w.+-]+@[\w-]+\.[a-z.]+", text):
            assert address.endswith(("@example.com", "@guptagu.demo", "@mueller-haustechnik.demo")), (
                path.name,
                address,
            )
        assert "glsa_" not in text.replace("`glsa_", "") and not re.search(
            r"https://(?!<)[\w-]+\.grafana\.net(?!work)", text.replace("otlp-gateway-", "<otlp-gateway-")
        ), path.name
