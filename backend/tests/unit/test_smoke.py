"""app.scripts.smoke: the post-deployment checks pass only for the expected release and report failures precisely."""

from __future__ import annotations

import json

import httpx
import pytest

from app.scripts import smoke
from app.scripts.smoke import Options, Smoke, image_matches, parse_options, ws_url

BASE = "https://dev.voiceai.example.com"
DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), base_url=BASE)


def _health(release: str | None = "r7-abc", status: int = 200, **overrides) -> httpx.Response:
    body = {
        "status": "ok",
        "database": "ok",
        "redis": "ok",
        "realtime": "ok",
        "telemetry": "ok",
        "process_id": "p1",
        "release": release,
        **overrides,
    }
    return httpx.Response(status, json=body)


def test_health_passes_only_when_every_answer_comes_from_the_expected_release() -> None:
    answers = iter([_health(), _health(), _health(release="r6-old")])
    check = Smoke(Options(BASE, expect_release="r7-abc", health_rounds=3), client=_client(lambda r: next(answers)))
    with pytest.raises(smoke.CheckFailed, match="r6-old"):
        check.check_health()

    ok = Smoke(Options(BASE, expect_release="r7-abc", health_rounds=3), client=_client(lambda r: _health()))
    assert "3 answers" in ok.check_health()


def test_health_reports_which_dependency_is_down() -> None:
    degraded = {"status": "degraded", "database": "ok", "redis": "error", "realtime": "ok"}
    check = Smoke(Options(BASE), client=_client(lambda r: httpx.Response(503, json=degraded)))
    with pytest.raises(smoke.CheckFailed, match="redis=error"):
        check.check_health()


def test_frontend_requires_the_release_in_the_runtime_config() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text='<div id="root"></div>')
        return httpx.Response(200, text='window.__VOICEAI_CONFIG__ = {"release": "r6-old"};')

    with pytest.raises(smoke.CheckFailed, match="expected release"):
        Smoke(Options(BASE, expect_release="r7-abc"), client=_client(handler)).check_frontend()


def test_auth_signs_in_with_the_synthetic_account_and_never_prints_it() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            seen["login"] = json.loads(request.content)
            return httpx.Response(200, json={"access_token": "tok", "user": {}})
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx.Response(200, json={"role": "business"})

    options = Options(BASE, account_email="monitor@example.com", account_password="S3cret-pass")
    detail = Smoke(options, client=_client(handler)).check_auth()
    assert seen["login"]["role"] == "business" and "S3cret" not in detail and "monitor@" not in detail


def test_auth_without_credentials_fails_clearly() -> None:
    with pytest.raises(smoke.CheckFailed, match="SMOKE_ACCOUNT_EMAIL"):
        Smoke(Options(BASE), client=_client(lambda r: httpx.Response(500))).check_auth()


class FakeKube:
    def __init__(self, workloads: list[dict], pods: list[dict]) -> None:
        self.workloads, self.pods = workloads, pods

    def list(self, api: str, kind: str, selector: str) -> list[dict]:
        if kind == "pods":
            component = selector.rsplit("=", 1)[1]
            return [p for p in self.pods if p["component"] == component]
        return self.workloads if kind == "deployments" else []


def _deployment(component: str, replicas: int = 2, updated: int = 2, ready: int = 2) -> dict:
    return {
        "metadata": {
            "name": f"voiceai-{component}",
            "generation": 3,
            "labels": {"app.kubernetes.io/component": component},
        },
        "spec": {"replicas": replicas},
        "status": {"observedGeneration": 3, "updatedReplicas": updated, "readyReplicas": ready},
    }


def _pod(component: str, digest: str, *, terminating: bool = False, ready: bool = True) -> dict:
    meta = {"name": f"{component}-{digest[7:11]}"}
    if terminating:
        meta["deletionTimestamp"] = "2026-12-18T10:00:00Z"
    return {
        "component": component,
        "metadata": meta,
        "status": {
            "containerStatuses": [
                {
                    "name": component,
                    "ready": ready,
                    "imageID": f"123.dkr.ecr.eu-central-1.amazonaws.com/voiceai-backend@{digest}",
                }
            ]
        },
    }


def test_rollout_accepts_new_digests_and_ignores_draining_old_pods() -> None:
    kube = FakeKube(
        [_deployment("api"), _deployment("voice", replicas=1, updated=1, ready=1)],
        [_pod("api", DIGEST), _pod("api", DIGEST), _pod("voice", DIGEST), _pod("voice", OTHER, terminating=True)],
    )
    options = Options(BASE, expect_images={"api": DIGEST, "voice": DIGEST}, instance="voiceai-dev")
    assert "3 containers" in Smoke(options, client=_client(lambda r: httpx.Response(500)), kube=kube).check_rollout()


def test_rollout_fails_on_an_old_digest_or_an_unfinished_rollout() -> None:
    kube = FakeKube([_deployment("api", updated=1)], [_pod("api", DIGEST), _pod("api", OTHER)])
    options = Options(BASE, expect_images={"api": DIGEST})
    with pytest.raises(smoke.CheckFailed) as failure:
        Smoke(options, client=_client(lambda r: httpx.Response(500)), kube=kube).check_rollout()
    assert "1/2 updated" in str(failure.value) and OTHER in str(failure.value)


def test_image_ids_compare_by_digest() -> None:
    assert image_matches(f"docker-pullable://repo@{DIGEST}", DIGEST)
    assert not image_matches(f"repo@{OTHER}", DIGEST) and not image_matches("repo:tag", "")


def test_documents_check_cleans_up_even_when_search_misses() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"access_token": "tok"})
        if request.method == "POST" and request.url.path == "/api/business/documents":
            return httpx.Response(201, json={"id": "d1"})
        if request.method == "GET" and request.url.path == "/api/business/documents":
            return httpx.Response(200, json=[{"id": "d1", "status": "ready"}])
        if request.url.path == "/api/business/knowledge/search":
            return httpx.Response(200, json={"passages": [{"document_id": "other"}]})
        return httpx.Response(204)

    options = Options(BASE, account_email="m@example.com", account_password="S3cret-pass")
    with pytest.raises(smoke.CheckFailed, match="did not return"):
        Smoke(options, client=_client(handler)).check_documents()
    assert ("DELETE", "/api/business/documents/d1") in calls


class FakeRoom:
    def __init__(self, url: str, token: str, log: list) -> None:
        log.append(("join", url, token))
        self.log = log

    def close(self) -> None:
        self.log.append(("leave",))


def test_call_check_joins_as_the_caller_hangs_up_and_requires_a_voice_worker(monkeypatch) -> None:
    calls, room_log = [], []
    states = iter(["initiated", "ai_active"])

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/calls/start":
            return httpx.Response(
                201,
                json={"callId": "c1", "customerAccessToken": "t", "serverUrl": "wss://lk", "participantToken": "jwt"},
            )
        if request.url.path.endswith("/status"):
            assert request.headers["X-Call-Token"] == "t"
            return httpx.Response(200, json={"state": next(states)})
        return httpx.Response(200, json={"status": "ended"})

    monkeypatch.setattr(Smoke, "join_room", staticmethod(lambda url, token: FakeRoom(url, token, room_log)))
    options = Options(BASE, call_line="+493023125100")
    assert "voice worker" in Smoke(options, client=_client(handler)).check_call(poll_s=0)
    assert room_log == [("join", "wss://lk", "jwt"), ("leave",)]  # joining dispatches the agent
    assert calls[-1] == "/api/calls/c1/hangup"


def test_call_check_fails_and_cleans_up_without_a_worker(monkeypatch) -> None:
    room_log = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/calls/start":
            return httpx.Response(
                201,
                json={"callId": "c1", "customerAccessToken": "t", "serverUrl": "wss://lk", "participantToken": "jwt"},
            )
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"state": "ended"})
        return httpx.Response(200, json={})

    monkeypatch.setattr(Smoke, "join_room", staticmethod(lambda url, token: FakeRoom(url, token, room_log)))
    with pytest.raises(smoke.CheckFailed, match="no voice worker"):
        Smoke(Options(BASE, call_line="+493023125100"), client=_client(handler)).check_call(poll_s=0)
    assert room_log[-1] == ("leave",)


def test_run_turns_exceptions_into_failures_and_main_exits_nonzero(monkeypatch, capsys) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    results = Smoke(Options(BASE, checks=("health", "frontend")), client=_client(handler)).run()
    assert [r.status for r in results] == ["fail", "fail"]

    monkeypatch.setattr(smoke, "Smoke", lambda options, kube=None: Smoke(options, client=_client(handler)))
    assert smoke.main(["--base-url", BASE, "--checks", "health"]) == 1
    assert 'SMOKE_RESULT {"release": null, "passed": [], "failed": ["health"]}' in capsys.readouterr().out


def test_options_come_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("SMOKE_BASE_URL", BASE + "/")
    monkeypatch.setenv("SMOKE_CHECKS", "all")
    monkeypatch.setenv("SMOKE_EXPECT_IMAGES", json.dumps({"api": DIGEST}))
    options = parse_options([])
    assert options.base_url == BASE and options.checks == smoke.ALL_CHECKS and options.expect_images == {"api": DIGEST}
    with pytest.raises(SystemExit):
        parse_options(["--checks", "health,bogus"])


def test_websocket_url_follows_the_scheme() -> None:
    assert ws_url("https://a.example.com") == "wss://a.example.com"
    assert ws_url("http://voiceai-api:8000") == "ws://voiceai-api:8000"


def test_telemetry_waits_through_transient_failures_but_not_when_off() -> None:
    states = iter(["failing", "starting", "ok"])
    seen_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path == "/api/health":
            return _health(telemetry=next(states))
        return httpx.Response(200, json=[])

    assert "works" in Smoke(Options(BASE), client=_client(handler)).check_telemetry(poll_s=0)
    assert "/api/simulation/lines" in seen_paths  # traffic generated while waiting

    off = Smoke(Options(BASE), client=_client(lambda r: _health(telemetry="off")))
    with pytest.raises(smoke.CheckFailed, match="'off'"):
        off.check_telemetry(poll_s=0)
    stuck = Smoke(Options(BASE, timeout_s=0.2), client=_client(lambda r: _health(telemetry="failing")))
    with pytest.raises(smoke.CheckFailed, match="'failing'"):
        stuck.check_telemetry(poll_s=0.05)
