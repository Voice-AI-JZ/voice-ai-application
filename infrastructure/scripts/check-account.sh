#!/usr/bin/env bash
# Refuse to continue unless the current AWS credentials belong to the expected account.
#   scripts/check-account.sh <expected-account-id>
# Terraform also enforces this (allowed_account_ids); scripts that call the AWS CLI directly use this guard.
set -euo pipefail

expected="${1:?usage: check-account.sh <expected-account-id>}"
if ! [[ "$expected" =~ ^[0-9]{12}$ ]]; then
  echo "error: '$expected' is not a 12-digit account id" >&2
  exit 2
fi
actual="$(aws sts get-caller-identity --query Account --output text)"
if [[ "$actual" != "$expected" ]]; then
  echo "error: credentials are for account $actual, expected $expected — refusing to continue" >&2
  exit 1
fi
echo "AWS account $actual confirmed ($(aws sts get-caller-identity --query Arn --output text))"
