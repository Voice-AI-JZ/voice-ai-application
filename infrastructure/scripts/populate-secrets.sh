#!/usr/bin/env bash
# Write externally issued credentials into Secrets Manager (values never pass through Terraform, Git or the shell
# history). Terraform creates the secret containers; this script adds a new version with the given keys.
#
#   scripts/populate-secrets.sh <account-id> <env|platform> <secret-name> <input.env>
#
#   secret-name   for an environment: livekit | providers | grafana-cloud
#                 for platform:       argocd-repository | argocd-notifications | grafana-cloud
#   input.env     KEY=value lines (git-ignored, e.g. secrets.dev.env); only the keys the secret expects are read.
#                 A GitHub App private key may be given as GITHUB_APP_PRIVATE_KEY_FILE=<path to .pem>.
#
# Example: scripts/populate-secrets.sh 111111111111 dev providers ~/secure/secrets.dev.env
set -euo pipefail

account="${1:?usage: populate-secrets.sh <account-id> <env|platform> <secret-name> <input.env>}"
scope="${2:?missing env|platform}"
name="${3:?missing secret name}"
input="${4:?missing input file}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

case "$name" in
  livekit) keys=(LIVEKIT_API_KEY LIVEKIT_API_SECRET) ;;
  providers) keys=(OPENAI_API_KEY DEEPGRAM_API_KEY ELEVEN_API_KEY) ;;
  grafana-cloud) keys=(GRAFANA_CLOUD_OTLP_ENDPOINT GRAFANA_CLOUD_INSTANCE_ID GRAFANA_CLOUD_API_TOKEN) ;;
  argocd-repository|argocd-notifications) keys=(GITHUB_APP_ID GITHUB_APP_INSTALLATION_ID GITHUB_APP_PRIVATE_KEY) ;;
  *) echo "unknown secret '$name'" >&2; exit 2 ;;
esac
case "$scope" in
  dev|qa|staging|production)
    [[ "$name" == livekit || "$name" == providers || "$name" == grafana-cloud ]] || { echo "$name is a platform secret" >&2; exit 2; } ;;
  platform)
    [[ "$name" == argocd-* || "$name" == grafana-cloud ]] || { echo "$name is an environment secret" >&2; exit 2; } ;;
  *) echo "scope must be dev, qa, staging, production or platform" >&2; exit 2 ;;
esac
[[ -r "$input" ]] || { echo "cannot read $input" >&2; exit 2; }

"$here/check-account.sh" "$account" >/dev/null

# Read KEY=value lines without evaluating them as shell code.
declare -A values=()
while IFS= read -r line || [[ -n "$line" ]]; do
  [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
  key="${line%%=*}"; key="${key// /}"
  value="${line#*=}"; value="${value#"${value%%[![:space:]]*}"}"; value="${value%"${value##*[![:space:]]}"}"
  values["$key"]="$value"
done < "$input"
if [[ -n "${values[GITHUB_APP_PRIVATE_KEY_FILE]:-}" ]]; then
  values[GITHUB_APP_PRIVATE_KEY]="$(cat "${values[GITHUB_APP_PRIVATE_KEY_FILE]}")"
fi

json="{}"
for key in "${keys[@]}"; do
  if [[ -z "${values[$key]:-}" ]]; then
    echo "error: $key missing in $input" >&2
    exit 1
  fi
  json="$(jq --arg k "$key" --arg v "${values[$key]}" '. + {($k): $v}' <<< "$json")"
done
if [[ "$name" == grafana-cloud && "${values[GRAFANA_CLOUD_OTLP_ENDPOINT]}" != https://* ]]; then
  echo "error: GRAFANA_CLOUD_OTLP_ENDPOINT must start with https://" >&2
  exit 1
fi

secret_id="voiceai/$scope/$name"
version="$(aws secretsmanager put-secret-value --secret-id "$secret_id" --secret-string file:///dev/stdin \
  --query VersionId --output text <<< "$json")"
echo "Stored ${#keys[@]} keys in $secret_id (version $version). External Secrets picks them up within its refresh"
echo "interval; restart the affected pods to use them now (docs/aws/runbooks.md, secret rotation)."
