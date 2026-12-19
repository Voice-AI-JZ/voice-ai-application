#!/usr/bin/env bash
# Validate the voiceai Helm chart for every environment: helm lint, helm template, kubeconform (strict, with CRD
# schemas), Checkov (Kubernetes security rules). Used by CI and runnable locally.
#
#   deploy/scripts/validate-chart.sh [chart-dir] [values-dir]
#
# values-dir must contain release.yaml and <env>-values.yaml for dev, qa, staging and production (the chart's ci/
# directory by default; the GitOps repositories call their own copy of this logic on their environment directories).
# Requires helm; kubeconform and checkov are used when installed (CI installs both) and skipped with a warning otherwise.
set -euo pipefail

CHART_DIR="${1:-deploy/helm/voiceai}"
VALUES_DIR="${2:-$CHART_DIR/ci}"
ENVIRONMENTS=(dev qa staging production)
KUBERNETES_VERSION="${KUBERNETES_VERSION:-1.33.0}"
CRD_SCHEMAS='https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
OUT_DIR="$(mktemp -d)"
trap 'rm -rf "$OUT_DIR"' EXIT

for env in "${ENVIRONMENTS[@]}"; do
  echo "== $env: helm lint"
  helm lint "$CHART_DIR" -f "$VALUES_DIR/release.yaml" -f "$VALUES_DIR/$env-values.yaml" --quiet
  echo "== $env: helm template"
  helm template voiceai "$CHART_DIR" --namespace "$env" \
    -f "$VALUES_DIR/release.yaml" -f "$VALUES_DIR/$env-values.yaml" > "$OUT_DIR/$env.yaml"
done

if command -v kubeconform >/dev/null 2>&1; then
  echo "== kubeconform (Kubernetes $KUBERNETES_VERSION, strict)"
  kubeconform -strict -summary -kubernetes-version "$KUBERNETES_VERSION" \
    -schema-location default -schema-location "$CRD_SCHEMAS" "$OUT_DIR"/*.yaml
else
  echo "WARNING: kubeconform not installed; schema validation skipped" >&2
fi

if command -v checkov >/dev/null 2>&1; then
  echo "== checkov (kubernetes)"
  for env in "${ENVIRONMENTS[@]}"; do
    checkov -f "$OUT_DIR/$env.yaml" --framework kubernetes --compact --quiet
  done
else
  echo "WARNING: checkov not installed; security scan skipped" >&2
fi
echo "Chart valid for: ${ENVIRONMENTS[*]}"
