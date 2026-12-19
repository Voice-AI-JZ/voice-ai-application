#!/usr/bin/env bash
# Create the infrastructure and GitOps repositories as independent local Git repositories (initial commit each) from
# the directories of this workspace. Nothing is pushed: add a remote and push yourself after reviewing.
#
#   scripts/publish-repos.sh <target-dir> <github-owner> [<code-owner>]
#
# Result: <target-dir>/voiceai-infrastructure, voiceai-gitops-nonprod, voiceai-gitops-production. The OWNER
# placeholders in the GitOps bootstrap manifests are replaced with <github-owner>. CODEOWNERS names the teams
# @<github-owner>/voiceai-platform and …/voiceai-release-managers, which exist only in an organisation: for a personal
# account (or other owners) give <code-owner>, e.g. @your-user, and every CODEOWNERS entry names it instead.
set -euo pipefail

usage="usage: publish-repos.sh <target-dir> <github-owner> [<code-owner>]"
target="${1:?$usage}"
owner="${2:?$usage}"
codeowner="${3:-}"
[[ "$owner" =~ ^[A-Za-z0-9][A-Za-z0-9-]*$ ]] || { echo "invalid GitHub owner: $owner" >&2; exit 2; }
if [[ -n "$codeowner" && ! "$codeowner" =~ ^@[A-Za-z0-9][A-Za-z0-9-]*(/[A-Za-z0-9._-]+)?$ ]]; then
  echo "invalid code owner (expected @user or @org/team): $codeowner" >&2
  exit 2
fi
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source_commit="$(git -C "$root" rev-parse HEAD)"
mkdir -p "$target"

publish() {
  local src="$1" name="$2"
  local dst="$target/$name"
  if [[ -e "$dst" ]]; then
    echo "$dst exists; refusing to overwrite" >&2
    exit 1
  fi
  mkdir -p "$dst"
  # Tracked files only: no local state, plugins, tfvars or caches.
  git -C "$root" ls-files -z -- "$src" | while IFS= read -r -d '' file; do
    rel="${file#"$src"/}"
    mkdir -p "$dst/$(dirname "$rel")"
    cp "$root/$file" "$dst/$rel"
  done
  if [[ -n "$codeowner" && -f "$dst/CODEOWNERS" ]]; then
    sed -i -E "s#@OWNER/voiceai-[a-z-]+#${codeowner}#g" "$dst/CODEOWNERS"
  fi
  find "$dst" -type f \( -name '*.yaml' -o -name 'CODEOWNERS' -o -name '*.sh' \) -exec sed -i "s#OWNER/#${owner}/#g" {} +
  git -C "$dst" init -q -b main
  git -C "$dst" add -A
  git -C "$dst" commit -q -m "Initial import from the application repository at ${source_commit}"
  echo "created $dst ($(git -C "$dst" ls-files | wc -l) files)"
}

publish infrastructure voiceai-infrastructure
publish gitops/nonprod voiceai-gitops-nonprod
publish gitops/production voiceai-gitops-production
cp -R "$root/docs/aws" "$target/voiceai-infrastructure/docs-aws" && git -C "$target/voiceai-infrastructure" add -A \
  && git -C "$target/voiceai-infrastructure" commit -q -m "Operator documentation (copy of docs/aws)"
echo "Next: create the GitHub repositories, then for each: git remote add origin <url> && git push -u origin main"
