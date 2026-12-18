"""Invariants of the rendered voiceai chart, for every environment (AC-6).

    cd backend && uv run pytest ../deploy/helm/voiceai/tests        (needs `helm` on PATH)

kubeconform and Checkov cover schemas and generic security rules (deploy/scripts/validate-chart.sh); these tests cover
the properties this application depends on.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[1]
ENVIRONMENTS = ("dev", "qa", "staging", "production")
DIGEST = re.compile(r"@sha256:[a-f0-9]{64}$")

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def render(env: str, *extra: str) -> list[dict]:
    out = subprocess.run(
        ["helm", "template", "voiceai", str(CHART), "-n", env, "-f", str(CHART / "ci" / "release.yaml"),
         "-f", str(CHART / "ci" / f"{env}-values.yaml"), *extra],
        check=True, capture_output=True, text=True,
    ).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


def by_kind(docs: list[dict], kind: str) -> dict[str, dict]:
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == kind}


def pod_specs(docs: list[dict]):
    for d in docs:
        if d["kind"] in ("Deployment", "StatefulSet", "Job"):
            yield d["metadata"]["name"], d["spec"]["template"]["spec"]


@pytest.fixture(scope="module", params=ENVIRONMENTS)
def rendered(request) -> tuple[str, list[dict]]:
    return request.param, render(request.param)


def test_every_workload_is_separate_and_pinned_by_digest(rendered) -> None:
    _, docs = rendered
    names = {name for name, _ in pod_specs(docs)}
    assert {"voiceai-api", "voiceai-voice", "voiceai-ingestion", "voiceai-dispatcher", "voiceai-frontend",
            "voiceai-alloy", "voiceai-migrations", "voiceai-smoke"} <= names
    for name, spec in pod_specs(docs):
        assert len(spec["containers"]) == 1, name  # one process per pod
        for container in spec["containers"]:
            assert DIGEST.search(container["image"]), (name, container["image"])


def test_hardened_pods_with_resources(rendered) -> None:
    _, docs = rendered
    for name, spec in pod_specs(docs):
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        assert spec["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault", name
        for c in spec["containers"]:
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["readOnlyRootFilesystem"] is True, name
            assert sc["capabilities"]["drop"] == ["ALL"], name
            assert {"cpu", "memory"} <= set(c["resources"]["requests"]) and "memory" in c["resources"]["limits"], name
        assert spec.get("automountServiceAccountToken") is (name == "voiceai-smoke"), name


def test_no_secret_values_in_the_chart_output(rendered) -> None:
    _, docs = rendered
    assert not [d for d in docs if d["kind"] == "Secret"]
    text = json.dumps(docs)
    for marker in ("sk-", "BEGIN PRIVATE KEY", "AKIA"):
        assert marker not in text


def test_each_workload_gets_only_its_own_secret_keys(rendered) -> None:
    env, docs = rendered
    secrets = by_kind(docs, "ExternalSecret")
    keys = {n: set(s["spec"]["target"]["template"]["data"]) for n, s in secrets.items()}
    assert "JWT_SECRET" in keys["voiceai-api"] and all("JWT_SECRET" not in v for n, v in keys.items() if n != "voiceai-api")
    assert "DEEPGRAM_API_KEY" in keys["voiceai-voice"] and "DATABASE_URL" not in keys["voiceai-voice"]
    assert keys["voiceai-dispatcher"] <= {"DATABASE_URL", "REDIS_URL", "CELERY_BROKER_URL"}
    assert set(keys["voiceai-alloy"]) == {"GRAFANA_CLOUD_OTLP_ENDPOINT", "GRAFANA_CLOUD_INSTANCE_ID", "GRAFANA_CLOUD_API_TOKEN"}
    migrator = secrets["voiceai-migrations"]["spec"]["data"]
    assert {r["remoteRef"]["key"] for r in migrator if r["secretKey"].startswith("db_")} == {f"voiceai/{env}/database-migrator"}
    for s in secrets.values():
        assert s["spec"]["secretStoreRef"] == {"kind": "ClusterSecretStore", "name": f"voiceai-{env}"}
        assert all(r["remoteRef"]["key"].startswith(f"voiceai/{env}/") for r in s["spec"]["data"])
        assert "sslmode=verify-full" in s["spec"]["target"]["template"]["data"].get("DATABASE_URL", "sslmode=verify-full")
        assert s["spec"]["target"]["template"]["data"].get("REDIS_URL", "rediss://").startswith("rediss://")


def test_migration_hook_runs_first_with_its_prerequisites(rendered) -> None:
    _, docs = rendered
    job = by_kind(docs, "Job")["voiceai-migrations"]
    ann = job["metadata"]["annotations"]
    assert ann["argocd.argoproj.io/hook"] == "PreSync" and ann["argocd.argoproj.io/sync-wave"] == "0"
    assert job["spec"]["template"]["spec"]["containers"][0]["args"] == ["python", "-m", "app.scripts.release"]
    assert job["spec"]["activeDeadlineSeconds"] and job["spec"]["backoffLimit"] <= 3
    for kind in ("ServiceAccount", "ExternalSecret"):
        pre = by_kind(docs, kind)["voiceai-migrations"]["metadata"]["annotations"]
        assert pre["argocd.argoproj.io/hook"] == "PreSync" and int(pre["argocd.argoproj.io/sync-wave"]) < 0
    smoke = by_kind(docs, "Job")["voiceai-smoke"]
    assert smoke["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PostSync"


def test_production_never_seeds_demo_data() -> None:
    docs = render("production", "--set", "migrations.seedDemoData=true")
    env = {e["name"]: e.get("value") for e in by_kind(docs, "Job")["voiceai-migrations"]["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["SEED_DEMO_DATA"] == "false"


def test_voice_grace_period_covers_the_drain(rendered) -> None:
    _, docs = rendered
    voice = by_kind(docs, "Deployment")["voiceai-voice"]
    spec = voice["spec"]["template"]["spec"]
    env = {e["name"]: e.get("value") for e in spec["containers"][0]["env"]}
    assert spec["terminationGracePeriodSeconds"] >= int(env["VOICE_DRAIN_TIMEOUT_S"]) + 15
    assert voice["spec"]["strategy"]["rollingUpdate"] == {"maxSurge": 1, "maxUnavailable": 0}
    assert voice["spec"]["template"]["metadata"]["annotations"]["cluster-autoscaler.kubernetes.io/safe-to-evict"] == "false"
    probes = spec["containers"][0]
    assert probes["readinessProbe"]["httpGet"]["path"] == "/" and probes["livenessProbe"]["httpGet"]["path"] == "/worker"


def test_ingestion_waits_for_running_tasks(rendered) -> None:
    _, docs = rendered
    spec = by_kind(docs, "Deployment")["voiceai-ingestion"]["spec"]["template"]["spec"]
    assert spec["terminationGracePeriodSeconds"] >= 1800  # Celery hard time limit (app/workers/celery_app.py)


def test_api_shutdown_and_keepalive(rendered) -> None:
    _, docs = rendered
    api = by_kind(docs, "Deployment")["voiceai-api"]
    spec = api["spec"]["template"]["spec"]
    container = spec["containers"][0]
    args = " ".join(container["args"])
    assert "--timeout-keep-alive=75" in args and "--proxy-headers" in args  # tests/integration/test_keepalive.py
    grace = int(re.search(r"--timeout-graceful-shutdown=(\d+)", args).group(1))
    assert spec["terminationGracePeriodSeconds"] > container["lifecycle"]["preStop"]["sleep"]["seconds"] + grace
    assert container["livenessProbe"]["httpGet"]["path"] == "/api/health/live"
    assert container["readinessProbe"]["httpGet"]["path"] == "/api/health"
    assert "replicas" not in api["spec"]  # the HPA owns it
    assert api["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"] == 0


def test_ingress_routes_real_paths_and_keeps_internal_private(rendered) -> None:
    env, docs = rendered
    ingress = by_kind(docs, "Ingress")["voiceai"]
    paths = {(p["path"], p["pathType"]): p["backend"]["service"]["name"] for p in ingress["spec"]["rules"][0]["http"]["paths"]}
    assert paths == {("/api", "Prefix"): "voiceai-api", ("/ws", "Exact"): "voiceai-api",
                     ("/webhooks", "Prefix"): "voiceai-api", ("/", "Prefix"): "voiceai-frontend"}
    ann = ingress["metadata"]["annotations"]
    assert ann["alb.ingress.kubernetes.io/target-type"] == "ip" and ann["alb.ingress.kubernetes.io/ssl-redirect"] == "443"
    assert ann["alb.ingress.kubernetes.io/group.name"] == f"voiceai-{env}"  # never shared between environments
    assert "deletion_protection.enabled=" + ("true" if env == "production" else "false") in ann["alb.ingress.kubernetes.io/load-balancer-attributes"]


def test_network_policies_admit_only_the_intended_peers(rendered) -> None:
    _, docs = rendered
    policies = by_kind(docs, "NetworkPolicy")
    api_in = policies["voiceai-api-ingress"]["spec"]["ingress"]
    peers = [p for rule in api_in for p in rule["from"] if "podSelector" in p]
    components = {v for p in peers for e in p["podSelector"]["matchExpressions"] if e["key"].endswith("component") for v in e["values"]}
    assert components == {"voice", "smoke"}
    assert all("namespaceSelector" not in p for rule in api_in for p in rule["from"])  # no other namespace
    egress = policies["voiceai-api-egress"]["spec"]["egress"]
    assert any(p.get("ipBlock", {}).get("cidr") == "169.254.170.23/32" for r in egress for p in r["to"])  # Pod Identity
    assert "voiceai-migrations-egress" in policies and "voiceai-frontend-egress" in policies


def test_hpa_and_pdbs_follow_values() -> None:
    prod = render("production")
    hpa = by_kind(prod, "HorizontalPodAutoscaler")["voiceai-api"]
    assert (hpa["spec"]["minReplicas"], hpa["spec"]["maxReplicas"]) == (3, 10)
    assert set(by_kind(prod, "PodDisruptionBudget")) == {"voiceai-api", "voiceai-frontend", "voiceai-voice", "voiceai-ingestion"}
    assert not by_kind(render("dev"), "PodDisruptionBudget")


def test_alloy_keeps_its_queue_on_an_encrypted_volume(rendered) -> None:
    _, docs = rendered
    alloy = by_kind(docs, "StatefulSet")["voiceai-alloy"]
    claim = alloy["spec"]["volumeClaimTemplates"][0]["spec"]
    assert claim["storageClassName"] == "gp3-encrypted"
    env = {e["name"]: e.get("value") for e in alloy["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["ALLOY_QUEUE_DIR"].startswith("/var/lib/alloy")  # on the mounted volume, not the container layer
    mounts = {m["name"]: m["mountPath"] for m in alloy["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]}
    assert mounts["queue"] == "/var/lib/alloy"
    assert alloy["spec"]["persistentVolumeClaimRetentionPolicy"] == {"whenDeleted": "Retain", "whenScaled": "Retain"}


def test_release_identity_reaches_pods_and_runtime_config(rendered) -> None:
    _, docs = rendered
    runtime = by_kind(docs, "ConfigMap")["voiceai-frontend-runtime"]["data"]["runtime-config.js"]
    assert '"release":"r1-0123456"' in runtime
    for name, spec in pod_specs(docs):
        if name in ("voiceai-frontend", "voiceai-alloy", "voiceai-smoke"):
            continue
        env = {e["name"]: e.get("value") for e in spec["containers"][0].get("env", [])}
        assert env.get("APP_RELEASE") == "r1-0123456", name


@pytest.mark.parametrize(
    ("override", "message"),
    [
        (("--set", "images.backend.digest=latest"), "does not match pattern"),
        (("--set", "release.id="), "release/id"),
        (("--set", "environment=prod"), "environment"),
        (("--set", "ingress.certificateArn="), "certificateArn is required"),
    ],
)
def test_invalid_values_are_refused(override: tuple[str, ...], message: str) -> None:
    with pytest.raises(subprocess.CalledProcessError) as failure:
        render("dev", *override)
    assert message in failure.value.stderr
