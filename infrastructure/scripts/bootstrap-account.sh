#!/usr/bin/env bash
# First-time bootstrap of one AWS account (run once per account by an administrator with that account's credentials):
#   1. apply live/<group>/bootstrap with LOCAL state (the state bucket does not exist yet)
#   2. write live/<group>/backend.hcl for the new bucket
#   3. migrate the bootstrap state into the bucket (terraform init -migrate-state) and remove the local copy
#
#   scripts/bootstrap-account.sh nonprod|production <account-id> [region]
#
# Prerequisite: live/<group>/bootstrap/terraform.tfvars (from terraform.tfvars.example).
set -euo pipefail

group="${1:?usage: bootstrap-account.sh nonprod|production <account-id>}"
account="${2:?usage: bootstrap-account.sh nonprod|production <account-id> [region]}"
region="${3:-eu-central-1}"
case "$group" in nonprod|production) ;; *) echo "group must be nonprod or production" >&2; exit 2 ;; esac

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$here/../live/$group/bootstrap"
"$here/check-account.sh" "$account"

cd "$root"
if [[ -f ../backend.hcl ]]; then
  echo "live/$group/backend.hcl exists: this account is bootstrapped already. Use a normal plan/apply." >&2
  exit 1
fi

echo "== 1/3 apply with local state"
mv backend.tf backend.tf.remote
trap 'if [[ -f backend.tf.remote ]]; then mv backend.tf.remote backend.tf; fi' EXIT
terraform init -input=false
terraform apply

bucket="$(terraform output -raw state_bucket)"

echo "== 2/3 write ../backend.hcl (git-ignored)"
cat > ../backend.hcl <<EOF
bucket       = "$bucket"
region       = "$region"
encrypt      = true
use_lockfile = true
EOF

echo "== 3/3 migrate local state into s3://$bucket/$group/bootstrap/terraform.tfstate"
mv backend.tf.remote backend.tf
terraform init -input=false -migrate-state -force-copy -backend-config=../backend.hcl
terraform plan -detailed-exitcode -input=false >/dev/null && echo "Remote state verified: no changes."
rm -f terraform.tfstate terraform.tfstate.backup
echo "Done. Outputs (put the role ARNs into the GitHub environments, see docs/aws/github.md):"
terraform output
