"""Post-deployment smoke test: does the release that was just deployed actually work end to end?

    python -m app.scripts.smoke --base-url https://dev.voiceai.example.com --expect-release r42-abc1234

Runs as an Argo CD PostSync hook Job (deploy/helm/voiceai/templates/smoke-job.yaml) after every workload is healthy;
a failure fails the sync, so the deployment gate (Argo CD Notifications → GitHub commit status) never reports the
release as verified. Every option has an environment variable (SMOKE_*), which is how the Job configures it.

Checks (SMOKE_CHECKS, comma-separated; `all` = every one):

  rollout     Kubernetes API (read-only ServiceAccount): every Deployment/StatefulSet of this release finished rolling
              out and every running pod runs the expected image digest (SMOKE_EXPECT_IMAGES, JSON component→digest)
  health      /api/health through the public URL, SMOKE_HEALTH_ROUNDS times: 200, database/redis/realtime ok and
              `release` = the expected release on every answer (old pods behind the load balancer would fail this)
  frontend    / serves the SPA, /runtime-config.js carries the expected release
  auth        sign-in with the synthetic monitoring account (SMOKE_ACCOUNT_EMAIL/PASSWORD) and /api/auth/me
  websocket   one-time ticket, /ws connects and receives connection.ready
  telemetry   /api/health reports telemetry "ok" (OTLP export to the Alloy collector works)
  documents   upload a tiny synthetic document → outbox → Celery ingestion → "ready" → knowledge search finds it →
              delete it (uses the embedding provider: costs a fraction of a cent)
  call        start a simulated call on SMOKE_CALL_LINE and wait until a voice worker took it (state ai_active):
              LiveKit dispatch, worker registration and voice → API internal calls; then hang up

Not covered here (needs a person speaking and a receptionist answering): live audio quality and the human handoff.
Those stay with the live scenarios (`tests/live/scenarios.py`) run against staging; see docs/aws/verification.md.

Exit status 0 = every selected check passed; 1 = at least one failed. Output never contains secrets or tokens.
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ALL_CHECKS = ("rollout", "health", "frontend", "auth", "websocket", "telemetry", "documents", "call")
DEFAULT_CHECKS = ("rollout", "health", "frontend", "auth", "websocket", "telemetry")
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


class CheckFailed(Exception):
    pass


@dataclass
class Options:
    base_url: str
    expect_release: str | None = None
    checks: tuple[str, ...] = DEFAULT_CHECKS
    health_rounds: int = 10
    account_email: str | None = None
    account_password: str | None = None
    expect_images: dict[str, str] = field(default_factory=dict)
    instance: str | None = None  # app.kubernetes.io/instance of this release
    call_line: str | None = None
    call_caller: str = "+4915100000000"
    timeout_s: float = 180.0
    verify_tls: bool = True


@dataclass
class Result:
    name: str
    status: str  # pass | fail | skip
    detail: str
    seconds: float


def _env_list(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name, "")
    items = tuple(x.strip() for x in raw.split(",") if x.strip())
    if items == ("all",):
        return ALL_CHECKS
    return items or default


def parse_options(argv: list[str] | None = None) -> Options:
    env = os.environ.get
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=env("SMOKE_BASE_URL"), help="public URL, e.g. https://app.example.com")
    parser.add_argument("--expect-release", default=env("SMOKE_EXPECT_RELEASE"))
    parser.add_argument("--checks", default=None, help=f"comma list of {', '.join(ALL_CHECKS)} or 'all'")
    parser.add_argument("--health-rounds", type=int, default=int(env("SMOKE_HEALTH_ROUNDS", "10")))
    parser.add_argument("--timeout", type=float, default=float(env("SMOKE_TIMEOUT_S", "180")))
    parser.add_argument("--call-line", default=env("SMOKE_CALL_LINE"))
    parser.add_argument("--instance", default=env("SMOKE_INSTANCE"))
    parser.add_argument("--insecure", action="store_true", help="skip TLS verification (local clusters only)")
    args = parser.parse_args(argv)
    if not args.base_url:
        parser.error("--base-url or SMOKE_BASE_URL is required")
    checks = (
        tuple(c.strip() for c in args.checks.split(",") if c.strip())
        if args.checks
        else _env_list("SMOKE_CHECKS", DEFAULT_CHECKS)
    )
    if checks == ("all",):
        checks = ALL_CHECKS
    unknown = set(checks) - set(ALL_CHECKS)
    if unknown:
        parser.error(f"unknown checks: {', '.join(sorted(unknown))}")
    images = json.loads(env("SMOKE_EXPECT_IMAGES") or "{}")
    return Options(
        base_url=args.base_url.rstrip("/"),
        expect_release=args.expect_release or None,
        checks=checks,
        health_rounds=max(1, args.health_rounds),
        account_email=env("SMOKE_ACCOUNT_EMAIL"),
        account_password=env("SMOKE_ACCOUNT_PASSWORD"),
        expect_images=images,
        instance=args.instance,
        call_line=args.call_line,
        call_caller=env("SMOKE_CALL_CALLER", "+4915100000000"),
        timeout_s=args.timeout,
        verify_tls=not (args.insecure or env("SMOKE_INSECURE_TLS", "").lower() in ("1", "true")),
    )


def ws_url(base_url: str) -> str:
    parts = urlsplit(base_url)
    scheme = "wss" if parts.scheme == "https" else "ws"
    return f"{scheme}://{parts.netloc}"


def image_matches(image_id: str, digest: str) -> bool:
    """containerStatuses[].imageID is `<registry>/<repo>@sha256:…` (containerd) or `docker-pullable://…@sha256:…`."""
    return bool(digest) and image_id.endswith("@" + digest)


class Smoke:
    def __init__(self, options: Options, client: httpx.Client | None = None, kube: KubeReader | None = None) -> None:
        self.o = options
        self.http = client or httpx.Client(timeout=15.0, verify=options.verify_tls, follow_redirects=False)
        self.kube = kube
        self.token: str | None = None

    # ---------- helpers ----------
    def _url(self, path: str) -> str:
        return f"{self.o.base_url}{path}"

    def _auth_headers(self) -> dict[str, str]:
        if self.token is None:
            self._login()
        return {"Authorization": f"Bearer {self.token}"}

    def _login(self) -> None:
        if not (self.o.account_email and self.o.account_password):
            raise CheckFailed("SMOKE_ACCOUNT_EMAIL / SMOKE_ACCOUNT_PASSWORD are not set")
        response = self.http.post(
            self._url("/api/auth/login"),
            json={"email": self.o.account_email, "password": self.o.account_password, "role": "business"},
        )
        if response.status_code != 200:
            raise CheckFailed(f"sign-in returned {response.status_code}")
        self.token = response.json()["access_token"]

    def _health(self) -> dict:
        response = self.http.get(self._url("/api/health"))
        try:
            body = response.json()
        except ValueError as exc:
            raise CheckFailed(f"/api/health returned {response.status_code} without JSON") from exc
        body["_status"] = response.status_code
        return body

    # ---------- checks ----------
    def check_rollout(self) -> str:
        if self.kube is None:
            raise CheckFailed("not running in Kubernetes (no ServiceAccount token)")
        if not self.o.expect_images:
            raise CheckFailed("SMOKE_EXPECT_IMAGES is empty")
        selector = (
            f"app.kubernetes.io/instance={self.o.instance}" if self.o.instance else "app.kubernetes.io/name=voiceai"
        )
        problems: list[str] = []
        checked = 0
        for kind in ("deployments", "statefulsets"):
            for workload in self.kube.list("apps/v1", kind, selector):
                component = workload["metadata"].get("labels", {}).get("app.kubernetes.io/component", "")
                spec_replicas = workload.get("spec", {}).get("replicas", 1)
                status = workload.get("status", {})
                name = workload["metadata"]["name"]
                if spec_replicas == 0:
                    continue
                if status.get("observedGeneration", 0) < workload["metadata"].get("generation", 0):
                    problems.append(f"{name}: controller has not observed the latest spec")
                if status.get("updatedReplicas", 0) != spec_replicas:
                    problems.append(f"{name}: {status.get('updatedReplicas', 0)}/{spec_replicas} updated")
                if status.get("readyReplicas", 0) < spec_replicas:
                    problems.append(f"{name}: {status.get('readyReplicas', 0)}/{spec_replicas} ready")
                digest = self.o.expect_images.get(component)
                if not digest:
                    continue
                pod_selector = f"{selector},app.kubernetes.io/component={component}"
                for pod in self.kube.list("v1", "pods", pod_selector):
                    if pod["metadata"].get("deletionTimestamp"):
                        continue  # an old pod still draining (e.g. a voice worker finishing a call)
                    statuses = pod.get("status", {}).get("containerStatuses", [])
                    main = [s for s in statuses if s.get("name") == component] or statuses[:1]
                    for status_ in main:
                        checked += 1
                        if not image_matches(status_.get("imageID", ""), digest):
                            problems.append(f"{pod['metadata']['name']}: runs {status_.get('imageID') or '?'}")
                        if not status_.get("ready"):
                            problems.append(f"{pod['metadata']['name']}: not ready")
        if problems:
            raise CheckFailed("; ".join(problems[:8]))
        if checked == 0:
            raise CheckFailed("no running pods matched the expected components")
        return f"{checked} containers on the expected digests"

    def check_health(self) -> str:
        processes = set()
        for _ in range(self.o.health_rounds):
            body = self._health()
            if body["_status"] != 200 or body.get("status") != "ok":
                parts = ", ".join(f"{k}={body.get(k)}" for k in ("database", "redis", "realtime"))
                raise CheckFailed(f"health {body['_status']}: {parts}")
            if self.o.expect_release and body.get("release") != self.o.expect_release:
                raise CheckFailed(f"answered by release {body.get('release')!r}, expected {self.o.expect_release!r}")
            processes.add(body.get("process_id"))
        return f"{self.o.health_rounds} answers from {len(processes)} API processes"

    def check_frontend(self) -> str:
        page = self.http.get(self._url("/"))
        if page.status_code != 200 or 'id="root"' not in page.text:
            raise CheckFailed(f"/ returned {page.status_code} without the application shell")
        config = self.http.get(self._url("/runtime-config.js"))
        if config.status_code != 200 or "__VOICEAI_CONFIG__" not in config.text:
            raise CheckFailed(f"/runtime-config.js returned {config.status_code}")
        if self.o.expect_release and self.o.expect_release not in config.text:
            raise CheckFailed("runtime-config.js does not name the expected release")
        return "SPA shell and runtime configuration served"

    def check_auth(self) -> str:
        self._login()
        me = self.http.get(self._url("/api/auth/me"), headers=self._auth_headers())
        if me.status_code != 200 or me.json().get("role") != "business":
            raise CheckFailed(f"/api/auth/me returned {me.status_code}")
        return "signed in as the synthetic monitoring account"

    def check_websocket(self) -> str:
        from websockets.sync.client import connect

        ticket = self.http.post(self._url("/api/realtime/ticket"), headers=self._auth_headers())
        if ticket.status_code != 200:
            raise CheckFailed(f"ticket request returned {ticket.status_code}")
        url = f"{ws_url(self.o.base_url)}/ws?ticket={ticket.json()['ticket']}"
        context = None
        if url.startswith("wss://") and not self.o.verify_tls:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        with connect(url, open_timeout=10, ssl=context, origin=_origin(self.o.base_url)) as socket:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                message = json.loads(socket.recv(timeout=max(0.1, deadline - time.monotonic())))
                if message.get("type") == "connection.ready":
                    return "connection.ready received"
        raise CheckFailed("no connection.ready within 10 s")

    def check_telemetry(self, poll_s: float = 3.0) -> str:
        """`failing` is transient (e.g. a signal's last export happened before the collector was up and nothing was
        sent since): keep generating traced traffic until every signal exported successfully. Only `off` is final."""
        deadline = time.monotonic() + min(self.o.timeout_s, 120)
        seen = "?"
        while time.monotonic() < deadline:
            seen = self._health().get("telemetry", "?")
            if seen == "ok":
                return "OTLP export to the collector works"
            if seen == "off":
                break
            self.http.get(self._url("/api/simulation/lines"))  # a traced, logged request: spans and logs to export
            time.sleep(poll_s)
        raise CheckFailed(f"telemetry state is {seen!r}")

    def check_documents(self) -> str:
        marker = f"smoke-{uuid.uuid4().hex[:12]}"
        body = (
            f"# Synthetic monitoring document {marker}\n\n"
            f"The verification phrase for this deployment check is {marker}. It contains no customer data.\n"
        ).encode()
        headers = self._auth_headers()
        upload = self.http.post(
            self._url("/api/business/documents"),
            headers=headers,
            files={"file": (f"{marker}.md", body, "text/markdown")},
        )
        if upload.status_code != 201:
            raise CheckFailed(f"upload returned {upload.status_code}")
        document_id = upload.json()["id"]
        try:
            status = self._wait_document(document_id, headers)
            if status != "ready":
                raise CheckFailed(f"ingestion ended in status {status!r}")
            search = self.http.post(
                self._url("/api/business/knowledge/search"), headers=headers, json={"query": marker, "top_k": 3}
            )
            if search.status_code != 200:
                raise CheckFailed(f"knowledge search returned {search.status_code}")
            if not any(p.get("document_id") == document_id for p in search.json().get("passages", [])):
                raise CheckFailed("knowledge search did not return the new document")
        finally:
            self.http.delete(self._url(f"/api/business/documents/{document_id}"), headers=headers)
        return "upload → outbox → ingestion → search → delete"

    def _wait_document(self, document_id: str, headers: dict[str, str]) -> str:
        deadline = time.monotonic() + self.o.timeout_s
        status = "?"
        while time.monotonic() < deadline:
            listing = self.http.get(self._url("/api/business/documents"), headers=headers)
            for doc in listing.json() if listing.status_code == 200 else []:
                if doc["id"] == document_id:
                    status = doc["status"]
            if status in ("ready", "failed"):
                return status
            time.sleep(2)
        raise CheckFailed(f"document still {status!r} after {self.o.timeout_s:.0f} s")

    def check_call(self, poll_s: float = 1.0) -> str:
        """The voice agent is dispatched through the caller's access token (RoomAgentDispatch): only joining the room
        as the caller makes LiveKit hand the job to a worker. The check joins without publishing audio, waits until a
        worker registered for the call (state ai_active), then leaves and hangs up."""
        if not self.o.call_line:
            raise CheckFailed("SMOKE_CALL_LINE is not set")
        start = self.http.post(
            self._url("/api/calls/start"),
            json={"customerPhoneNumber": self.o.call_caller, "businessPhoneNumber": self.o.call_line},
        )
        if start.status_code != 201:
            raise CheckFailed(f"call start returned {start.status_code}")
        call = start.json()
        headers = {"X-Call-Token": call["customerAccessToken"]}
        room = self.join_room(call["serverUrl"], call["participantToken"])
        try:
            deadline = time.monotonic() + 60
            state = "?"
            while time.monotonic() < deadline:
                state = self.http.get(self._url(f"/api/calls/{call['callId']}/status"), headers=headers).json()["state"]
                if state != "initiated":
                    break
                time.sleep(poll_s)
            if state != "ai_active":
                raise CheckFailed(f"no voice worker took the call (state {state!r})")
        finally:
            room.close()
            self.http.post(self._url(f"/api/calls/{call['callId']}/hangup"), headers=headers)
        return "a voice worker answered the synthetic call"

    @staticmethod
    def join_room(server_url: str, token: str) -> _JoinedRoom:
        return _JoinedRoom(server_url, token)

    def run(self) -> list[Result]:
        results = []
        for name in self.o.checks:
            check: Callable[[], str] = getattr(self, f"check_{name}")
            started = time.monotonic()
            try:
                detail, status = check(), "pass"
            except CheckFailed as exc:
                detail, status = str(exc), "fail"
            except (httpx.HTTPError, OSError, TimeoutError, KeyError, ValueError) as exc:
                detail, status = f"{type(exc).__name__}: {exc}", "fail"
            results.append(Result(name, status, detail, round(time.monotonic() - started, 2)))
        return results


class _JoinedRoom:
    """The caller's LiveKit connection, kept open on a background event loop while the check polls the API."""

    def __init__(self, server_url: str, token: str) -> None:
        import asyncio
        import threading

        from livekit import rtc

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._room = rtc.Room(loop=self._loop)
        asyncio.run_coroutine_threadsafe(self._room.connect(server_url, token), self._loop).result(timeout=30)

    def close(self) -> None:
        import asyncio

        try:
            asyncio.run_coroutine_threadsafe(self._room.disconnect(), self._loop).result(timeout=15)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5)


def _origin(base_url: str) -> str:
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


class KubeReader:
    """Minimal read-only client for the in-cluster API (the Job's ServiceAccount may only get/list in its namespace)."""

    def __init__(self, directory: Path = SA_DIR) -> None:
        self.namespace = (directory / "namespace").read_text().strip()
        token = (directory / "token").read_text().strip()
        host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        self.client = httpx.Client(
            base_url=f"https://{host}:{port}",
            headers={"Authorization": f"Bearer {token}"},
            verify=str(directory / "ca.crt"),
            timeout=10,
        )

    @classmethod
    def from_environment(cls) -> KubeReader | None:
        return cls() if (SA_DIR / "token").is_file() else None

    def list(self, api: str, kind: str, selector: str) -> list[dict]:
        prefix = "/api/v1" if api == "v1" else f"/apis/{api}"
        response = self.client.get(f"{prefix}/namespaces/{self.namespace}/{kind}", params={"labelSelector": selector})
        response.raise_for_status()
        return response.json().get("items", [])


def main(argv: list[str] | None = None) -> int:
    options = parse_options(argv)
    kube = KubeReader.from_environment() if "rollout" in options.checks else None
    results = Smoke(options, kube=kube).run()
    for r in results:
        print(f"{r.status.upper():4}  {r.name:10} {r.seconds:7.2f}s  {r.detail}", flush=True)
    failed = [r.name for r in results if r.status == "fail"]
    summary = {
        "release": options.expect_release,
        "passed": [r.name for r in results if r.status == "pass"],
        "failed": failed,
    }
    print("SMOKE_RESULT " + json.dumps(summary), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
