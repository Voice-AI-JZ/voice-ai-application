#!/usr/bin/env bash
# Create/refresh the application database roles and extensions of one environment. Run on the admin host (SSM
# session; it has network access to the database subnets and read access to the needed secrets):
#
#   scripts/db-bootstrap.sh <account-id> <env> [app-connection-limit]
#
# Idempotent: run it after the data-<env> layer created the database, after restoring data from the old database,
# and after rotating database_app/database_migrator (secret_versions in Terraform). Passwords are passed to psql
# through stdin variables, never on the command line or in logs.
set -euo pipefail

account="${1:?usage: db-bootstrap.sh <account-id> <env> [app-connection-limit]}"
env="${2:?usage: db-bootstrap.sh <account-id> <env> [app-connection-limit]}"
app_limit="${3:-80}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$here/check-account.sh" "$account"

secret() { aws secretsmanager get-secret-value --secret-id "$1" --query SecretString --output text; }

endpoints="$(secret "voiceai/$env/endpoints")"
host="$(jq -r .db_host <<< "$endpoints")"
port="$(jq -r .db_port <<< "$endpoints")"
dbname="$(jq -r .db_name <<< "$endpoints")"

master_arn="$(aws rds describe-db-instances --db-instance-identifier "voiceai-$env" \
  --query 'DBInstances[0].MasterUserSecret.SecretArn' --output text)"
master="$(secret "$master_arn")"
app="$(secret "voiceai/$env/database-app")"
migrator="$(secret "voiceai/$env/database-migrator")"

# The RDS CA bundle, checked against the checksum pinned in backend/Dockerfile.
ca="$(mktemp)"
trap 'rm -f "$ca"' EXIT
curl -fsSL https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem -o "$ca"
echo "90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b  $ca" | sha256sum --check --quiet

export PGPASSWORD
PGPASSWORD="$(jq -r .password <<< "$master")"
master_user="$(jq -r .username <<< "$master")"

{
  printf '\\set app_password %s\n' "$(jq -r '.password | @sh' <<< "$app")"
  printf '\\set migrator_password %s\n' "$(jq -r '.password | @sh' <<< "$migrator")"
  printf '\\set app_connection_limit %d\n' "$app_limit"
  printf '\\set dbname %s\n' "$dbname"
  printf '\\set master_user %s\n' "$master_user"
  cat "$here/db-bootstrap.sql"
} | psql "host=$host port=$port dbname=$dbname user=$master_user sslmode=verify-full sslrootcert=$ca" \
  --no-psqlrc --quiet --set ON_ERROR_STOP=1 --file=-

unset PGPASSWORD
echo "Database roles of $env are in place (app connection limit $app_limit)."
