#!/usr/bin/env bash
# Create the infrastructure and GitOps repositories as independent local Git repositories (initial commit each) from
# the directories of this workspace. Nothing is pushed: add a remote and push yourself after reviewing.
#
#   scripts/publish-repos.sh <target-dir> <github-owner>
#
# Result: <target-dir>/voiceai-infrastructure, voiceai-gitops-nonprod, voiceai-gitops-production. The OWNER
# placeholders in the GitOps bootstrap manifests and CODEOWNERS are replaced with <github-owner>.
set -euo pipefail

target="${1:?usage: publish-repos.sh <target-dir> <github-owner>}"
owner="${2:?usage: publish-repos.sh <target-dir> <github-owner>}"
[[ "$owner" =~ ^[A-Za-z0-9][A-Za-z0-9-]*$ ]] || { echo "invalid GitHub owner: $owner" >&2; exit 2; }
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
