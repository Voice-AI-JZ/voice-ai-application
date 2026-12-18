"""releasectl: immutable releases, atomic environment updates, promotion and rollback guards.

    python -m pytest scripts/tests      (from the GitOps repository root; needs pytest only)
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "releasectl.py"
spec = importlib.util.spec_from_file_location("releasectl", SCRIPT)
rc = importlib.util.module_from_spec(spec)
sys.modules["releasectl"] = rc
spec.loader.exec_module(rc)

SHA = "0123456789abcdef0123456789abcdef01234567"
SHA2 = "89abcdef0123456789abcdef0123456789abcdef"


def manifest(seq: int, sha: str = SHA, backend: str = "1", frontend: str = "2") -> dict:
    return {
        "schema": 1,
        "release": f"r{seq}-{sha[:7]}",
        "sequence": seq,
        "git_sha": sha,
        "chart": {"name": "voiceai", "version": f"0.1.0-r{seq}-{sha[:7]}", "source_revision": sha},
        "images": {
            "backend": {"repository": "111111111111.dkr.ecr.eu-central-1.amazonaws.com/voiceai/backend", "tag": sha,
                        "digest": "sha256:" + backend * 64},
            "frontend": {"repository": "111111111111.dkr.ecr.eu-central-1.amazonaws.com/voiceai/frontend", "tag": sha,
                         "digest": "sha256:" + frontend * 64},
            "alloy": {"repository": "grafana/alloy", "tag": "v1.23.0", "digest": "sha256:" + "3" * 64},
        },
        "build": {"workflow_run_id": "1"},
    }


@pytest.fixture
def repo(tmp_path: Path) -> rc.Repo:
    for env in ("dev", "qa", "staging"):
        (tmp_path / "environments" / env).mkdir(parents=True)
        (tmp_path / "environments" / env / "values.yaml").write_text(f"environment: {env}\n")
    return rc.Repo(tmp_path)


@pytest.fixture
def chart(tmp_path: Path) -> Path:
    path = tmp_path / "src-chart"
    (path / "templates").mkdir(parents=True)
    (path / "Chart.yaml").write_text("apiVersion: v2\nname: voiceai\nversion: 0.1.0\n")
    (path / "templates" / "x.yaml").write_text("kind: ConfigMap\n")
    (path / "tests").mkdir()
    (path / "tests" / "test_chart.py").write_text("# not part of the snapshot\n")
    return path


def publish(repo: rc.Repo, chart: Path, m: dict) -> dict:
    path = repo.root / f"m-{m['release']}.json"
    path.write_text(json.dumps(m))
    return rc.publish(repo, path, chart)


def test_publish_records_an_immutable_release_and_deploys_atomically(repo, chart) -> None:
    published = publish(repo, chart, manifest(5))
    assert published["chart"]["tree_sha256"] and not (repo.releases / "r5-0123456" / "chart" / "tests").exists()
    result = rc.deploy(repo, "r5-0123456", "dev")
    assert result["changed"] and rc.deployed_release(repo, "dev") == "r5-0123456"
    values = (repo.root / "environments" / "dev" / "release.values.yaml").read_text()
    assert values.startswith("# Generated") and '"digest": "sha256:' + "1" * 64 in values
    assert rc.check(repo, ["dev", "qa"]) == []


def test_retried_publish_is_idempotent_but_a_different_artifact_is_refused(repo, chart) -> None:
    publish(repo, chart, manifest(5))
    assert publish(repo, chart, manifest(5))["release"] == "r5-0123456"  # workflow retry
    with pytest.raises(rc.ReleaseError, match="different content"):
        publish(repo, chart, manifest(5, backend="9"))


def test_manifest_validation(repo, chart) -> None:
    bad = manifest(5)
    bad["images"]["backend"]["digest"] = "latest"
    with pytest.raises(rc.ReleaseError, match="digest"):
        publish(repo, chart, bad)
    bad = manifest(5)
    bad["git_sha"] = SHA2
    with pytest.raises(rc.ReleaseError, match="git_sha"):
        publish(repo, chart, bad)
    bad = manifest(5)
    bad["images"]["frontend"]["repository"] += ":latest"
    with pytest.raises(rc.ReleaseError, match="repository"):
        publish(repo, chart, bad)


def test_promotion_requires_verification_in_the_source_environment(repo, chart) -> None:
    publish(repo, chart, manifest(5))
    rc.deploy(repo, "r5-0123456", "dev")
    with pytest.raises(rc.ReleaseError, match="no verification record in dev"):
        rc.deploy(repo, "r5-0123456", "qa", require_verified="dev")
    rc.record_verification(repo, "dev", "abc", "argocd/voiceai-dev", "r5-0123456")
    assert rc.deploy(repo, "r5-0123456", "qa", require_verified="dev")["changed"]


def test_stale_promotion_of_an_older_release_is_refused(repo, chart) -> None:
    publish(repo, chart, manifest(5))
    publish(repo, chart, manifest(7, sha=SHA2, backend="7"))
    rc.deploy(repo, "r7-89abcde", "dev")
    with pytest.raises(rc.ReleaseError, match="newer than r5"):
        rc.deploy(repo, "r5-0123456", "dev")


def test_rollback_only_to_a_release_verified_in_that_environment(repo, chart) -> None:
    publish(repo, chart, manifest(5))
    publish(repo, chart, manifest(7, sha=SHA2, backend="7"))
    rc.deploy(repo, "r5-0123456", "staging")
    rc.deploy(repo, "r7-89abcde", "staging")
    with pytest.raises(rc.ReleaseError, match="never verified"):
        rc.deploy(repo, "r5-0123456", "staging", allow_rollback=True)
    rc.record_verification(repo, "staging", "c1", "argocd/voiceai-staging", "r5-0123456")
    result = rc.deploy(repo, "r5-0123456", "staging", allow_rollback=True)
    assert result["previous"] == "r7-89abcde" and rc.deployed_release(repo, "staging") == "r5-0123456"
    history = (repo.root / "environments" / "staging" / "HISTORY.md").read_text()
    assert "rollback from r7-89abcde" in history


def test_check_detects_hand_edits(repo, chart) -> None:
    publish(repo, chart, manifest(5))
    rc.deploy(repo, "r5-0123456", "dev")
    (repo.root / "environments" / "dev" / "chart" / "templates" / "x.yaml").write_text("kind: Secret\n")
    assert "differs from releases/r5-0123456/chart" in rc.check(repo, ["dev"])[0]
    (repo.releases / "r5-0123456" / "chart" / "templates" / "x.yaml").write_text("kind: Secret\n")
    assert "modified" in rc.check(repo, ["dev"])[0]


def test_import_into_production_keeps_digests_and_rewrites_registries(repo, chart, tmp_path) -> None:
    publish(repo, chart, manifest(5))
    prod_root = tmp_path / "prod"
    (prod_root / "environments" / "production").mkdir(parents=True)
    (prod_root / "environments" / "production" / "values.yaml").write_text("environment: production\n")
    prod = rc.Repo(prod_root)
    registries = {"backend": "222222222222.dkr.ecr.eu-central-1.amazonaws.com/voiceai/backend",
                  "frontend": "222222222222.dkr.ecr.eu-central-1.amazonaws.com/voiceai/frontend"}
    imported = rc.import_release(prod, repo, "r5-0123456", registries)
    assert imported["images"]["backend"]["repository"].startswith("222222222222")
    assert imported["images"]["backend"]["digest"] == "sha256:" + "1" * 64
    assert imported["images"]["backend"]["source_repository"].startswith("111111111111")
    rc.deploy(prod, "r5-0123456", "production")
    assert rc.check(prod, ["production"]) == []


def test_cli_reports_refusals_with_exit_code_2(repo, chart, capsys) -> None:
    publish(repo, chart, manifest(5))
    code = rc.main(["--repo", str(repo.root), "deploy", "--release", "r5-0123456", "--to", "qa", "--require-verified", "dev"])
    assert code == 2 and "refused:" in capsys.readouterr().err
    assert rc.main(["--repo", str(repo.root), "deploy", "--release", "r5-0123456", "--to", "dev"]) == 0
    assert rc.main(["--repo", str(repo.root), "current", "--env", "dev"]) == 0
    assert capsys.readouterr().out.strip().endswith("r5-0123456")
