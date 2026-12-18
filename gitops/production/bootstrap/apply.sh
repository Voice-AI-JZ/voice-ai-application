#!/usr/bin/env bash
# Apply the Argo CD AppProject, the locked default project and the Applications of this repository. Run by an
# administrator on the admin host (kubectl context of the PRODUCTION cluster):
#   bootstrap/apply.sh https://github.com/<owner>/voiceai-gitops-production.git
# Shows a server-side diff first and asks for confirmation.
set -euo pipefail

repo_url="${1:?usage: apply.sh <https URL of this GitOps repository>}"
[[ "$repo_url" =~ ^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git$ ]] || { echo "not a GitHub HTTPS URL: $repo_url" >&2; exit 2; }
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
rendered="$(mktemp -d)"
trap 'rm -rf "$rendered"' EXIT

for file in "$here"/*.yaml "$here"/applications/*.yaml; do
  sed "s#https://github.com/OWNER/[A-Za-z0-9_.-]*\.git#${repo_url}#g" "$file" > "$rendered/$(basename "$file")"
done
if grep -q "OWNER" "$rendered"/*.yaml; then
  echo "placeholder OWNER left in a manifest" >&2
  exit 1
fi

echo "Context: $(kubectl config current-context)"
kubectl diff --server-side -f "$rendered" || true
read -r -p "Apply these Argo CD projects and applications? [y/N] " answer
[[ "$answer" == y || "$answer" == Y ]] || { echo "aborted"; exit 1; }
kubectl apply --server-side -f "$rendered"
