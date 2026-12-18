#!/usr/bin/env python3
"""Deployment verification through GitHub commit statuses (standard library only; identical in every GitOps repo).

Argo CD Notifications sets the commit status "argocd/voiceai-<env>" on the GitOps commit it synced, and only once that
exact revision synced successfully (PreSync migration and PostSync smoke Job included) and the application is Healthy
(infrastructure/modules/eks-platform/argocd-values.yaml). So "release R is verified in env E" means: a commit on main
that set environments/E/release.values.yaml to R has a successful argocd/voiceai-E status. A Synced/Healthy state of a
previous revision can never count.

    verification.py wait   --github-repo owner/name --sha <gitops commit> --env dev [--timeout 1800]
    verification.py record --github-repo owner/name --env staging --release r42-abc1234 [--git-dir <checkout>] [--out file]

`record` writes the evidence (verifications/<env>/<release>.json) that releasectl's --require-verified checks.
GITHUB_TOKEN (or GH_TOKEN) must allow reading commit statuses of that repository.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")


def _token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise SystemExit("GITHUB_TOKEN is not set")
    return token


def combined_statuses(github_repo: str, sha: str) -> list[dict]:
    request = urllib.request.Request(
        f"{API}/repos/{github_repo}/commits/{sha}/statuses?per_page=100",
        headers={"Authorization": f"Bearer {_token()}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 (fixed https API URL)
        return json.load(response)


def state_of(statuses: list[dict], context: str) -> str | None:
    """Most recent state of one context (the API lists newest first)."""
    for status in statuses:
        if status.get("context") == context:
            return status.get("state")
    return None


def deploy_commits(git_dir: Path, env: str, release: str) -> list[str]:
    """Commits on HEAD's history after which environments/<env>/release.values.yaml names `release` (newest first)."""
    path = f"environments/{env}/release.values.yaml"
    log = subprocess.run(["git", "-C", str(git_dir), "log", "--format=%H", "--", path],
                         check=True, capture_output=True, text=True).stdout.split()
    found = []
    for sha in log:
        shown = subprocess.run(["git", "-C", str(git_dir), "show", f"{sha}:{path}"], capture_output=True, text=True)
        if shown.returncode == 0 and f'"id": "{release}"' in shown.stdout:
            found.append(sha)
    return found


def wait(github_repo: str, sha: str, env: str, timeout_s: int, poll_s: int = 20) -> int:
    context = f"argocd/voiceai-{env}"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        state = state_of(combined_statuses(github_repo, sha), context)
        print(f"{context} on {sha[:12]}: {state or 'not reported yet'}", flush=True)
        if state == "success":
            return 0
        if state in ("failure", "error"):
            return 1
        time.sleep(poll_s)
    print(f"timed out after {timeout_s}s waiting for {context}", file=sys.stderr)
    return 1


def record(github_repo: str, env: str, release: str, git_dir: Path, out: Path | None) -> int:
    context = f"argocd/voiceai-{env}"
    for sha in deploy_commits(git_dir, env, release):
        if state_of(combined_statuses(github_repo, sha), context) == "success":
            evidence = {"release": release, "environment": env, "gitops_repository": github_repo, "gitops_commit": sha,
                        "status_context": context, "recorded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
            target = out or git_dir / "verifications" / env / f"{release}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(evidence))
            return 0
    print(f"{release} has no successful {context} status on any commit that deployed it to {env}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("wait")
    p.add_argument("--github-repo", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--env", required=True)
    p.add_argument("--timeout", type=int, default=1800)
    p = sub.add_parser("record")
    p.add_argument("--github-repo", required=True)
    p.add_argument("--env", required=True)
    p.add_argument("--release", required=True)
    p.add_argument("--git-dir", type=Path, default=Path("."))
    p.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.command == "wait":
        return wait(args.github_repo, args.sha, args.env, args.timeout)
    return record(args.github_repo, args.env, args.release, args.git_dir, args.out)


if __name__ == "__main__":
    sys.exit(main())
