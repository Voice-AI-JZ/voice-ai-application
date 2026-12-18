#!/usr/bin/env bash
# Validate this GitOps repository (CI on every pull request and push; runnable locally):
#   1. releasectl check: every environment points at a recorded, untouched release (chart snapshot + digests)
#   2. every environment with a release renders with its values (helm lint + helm template)
#   3. kubeconform (strict, CRD schemas) on the rendered manifests and on the Argo CD bootstrap manifests
#   4. Checkov on the rendered manifests
# Requires python3 and helm; kubeconform and checkov are used when installed (CI installs both).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
KUBERNETES_VERSION="${KUBERNETES_VERSION:-1.33.0}"
CRD_SCHEMAS='https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'

python3 scripts/releasectl.py check

rendered=0
for dir in environments/*/; do
  env="$(basename "$dir")"
  if [[ ! -f "$dir/release.values.yaml" ]]; then
    echo "== $env: no release deployed yet (skipped)"
    continue
  fi
  echo "== $env: helm lint + template"
  helm lint "$dir/chart" -f "$dir/values.yaml" -f "$dir/release.values.yaml" --quiet
  helm template voiceai "$dir/chart" --namespace "$env" -f "$dir/values.yaml" -f "$dir/release.values.yaml" > "$out/$env.yaml"
  grep -q "^  name: voiceai-api$" "$out/$env.yaml" || { echo "$env: rendered output has no API Deployment" >&2; exit 1; }
  rendered=$((rendered + 1))
done

manifests=(bootstrap/*.yaml bootstrap/applications/*.yaml)
if ((rendered > 0)); then manifests+=("$out"/*.yaml); fi
if command -v kubeconform >/dev/null 2>&1; then
  echo "== kubeconform"
  kubeconform -strict -summary -kubernetes-version "$KUBERNETES_VERSION" \
    -schema-location default -schema-location "$CRD_SCHEMAS" "${manifests[@]}"
else
  echo "WARNING: kubeconform not installed; schema validation skipped" >&2
fi
if ((rendered > 0)) && command -v checkov >/dev/null 2>&1; then
  echo "== checkov"
  for file in "$out"/*.yaml; do checkov -f "$file" --framework kubernetes --compact --quiet; done
fi

# Argo CD may only deploy through the restricted project, from this repository, into these namespaces.
for app in bootstrap/applications/*.yaml; do
  grep -q "project: voiceai-" "$app" || { echo "$app: must use a voiceai-* project" >&2; exit 1; }
  grep -q "targetRevision: main" "$app" || { echo "$app: must track main" >&2; exit 1; }
done
echo "GitOps repository valid ($rendered environment(s) rendered)"
