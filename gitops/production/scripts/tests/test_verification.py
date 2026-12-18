"""verification.py: a release counts as verified only by a successful status on a commit that deployed it."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "verification.py"
spec = importlib.util.spec_from_file_location("verification", SCRIPT)
vf = importlib.util.module_from_spec(spec)
sys.modules["verification"] = vf
spec.loader.exec_module(vf)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def deploy(repo: Path, env: str, release: str) -> str:
    path = repo / "environments" / env / "release.values.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Generated\n" + json.dumps({"release": {"id": release}}, indent=2) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"deploy {release} to {env}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "ci@example.com")
    git(tmp_path, "config", "user.name", "ci")
    return tmp_path


def test_record_uses_the_status_of_the_commit_that_deployed_the_release(repo, monkeypatch) -> None:
    first = deploy(repo, "staging", "r5-aaaaaaa")
    second = deploy(repo, "staging", "r7-bbbbbbb")
    statuses = {first: [{"context": "argocd/voiceai-staging", "state": "success"}],
                second: [{"context": "argocd/voiceai-staging", "state": "failure"}]}
    monkeypatch.setattr(vf, "combined_statuses", lambda repo_name, sha: statuses.get(sha, []))

    assert vf.record("o/r", "staging", "r5-aaaaaaa", repo, None) == 0
    evidence = json.loads((repo / "verifications" / "staging" / "r5-aaaaaaa.json").read_text())
    assert evidence["gitops_commit"] == first
    # The newer release failed its sync: it is not verified, even though the environment may look Synced/Healthy.
    assert vf.record("o/r", "staging", "r7-bbbbbbb", repo, None) == 1
    assert vf.record("o/r", "staging", "r9-ccccccc", repo, None) == 1


def test_latest_status_of_a_context_wins() -> None:
    statuses = [{"context": "argocd/voiceai-dev", "state": "failure"}, {"context": "argocd/voiceai-dev", "state": "success"}]
    assert vf.state_of(statuses, "argocd/voiceai-dev") == "failure"
    assert vf.state_of(statuses, "argocd/voiceai-qa") is None


def test_wait_returns_on_success_failure_or_timeout(monkeypatch) -> None:
    answers = iter([[], [{"context": "argocd/voiceai-dev", "state": "pending"}],
                    [{"context": "argocd/voiceai-dev", "state": "success"}]])
    monkeypatch.setattr(vf, "combined_statuses", lambda repo_name, sha: next(answers))
    assert vf.wait("o/r", "abc", "dev", timeout_s=60, poll_s=0) == 0
    monkeypatch.setattr(vf, "combined_statuses", lambda repo_name, sha: [{"context": "argocd/voiceai-dev", "state": "failure"}])
    assert vf.wait("o/r", "abc", "dev", timeout_s=60, poll_s=0) == 1
    monkeypatch.setattr(vf, "combined_statuses", lambda repo_name, sha: [])
    assert vf.wait("o/r", "abc", "dev", timeout_s=0, poll_s=0) == 1
