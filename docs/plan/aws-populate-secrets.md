# Plan: populate Secrets Manager from one administrator-held file (2026-12-19)

## Goal
An administrator who is signed in with the AWS CLI (Identity Center profile of one account) fills one local file
with the externally issued credentials and runs one Python script from `voice-ai-infrastructure/scripts/` that writes
them into the Secrets Manager secrets Terraform created. The script and a reference file with every secret and key
(values empty) are committed to the public infrastructure repository; the filled file never leaves the
administrator's workstation. Replaces `scripts/populate-secrets.sh` (one call per secret and `.env` file).

## Design
- **File**: TOML (comments, multi-line strings for PEM keys, `tomllib` in the standard library). One table per
  account (`[nonprod]`, `[production]`) with `account_id` and optional `region`, and one sub-table per secret ID
  (`[nonprod."voiceai/dev/providers"]`) holding `KEY = "value"`. A `KEY_FILE = "path"` reads that key's value from a
  file (GitHub App `.pem`).
- **Schema in the script**: only the externally issued secrets — `voiceai/platform/{argocd-repository,
  argocd-notifications, grafana-cloud}` and `voiceai/<env>/{livekit, providers, grafana-cloud}` of the account's
  environments — with their keys. Terraform-generated secrets (`app`, `database-*`, `redis`, `smoke`, `endpoints`)
  are refused.
- **Merge**: empty values mean "leave as it is": the script reads the current JSON value and overwrites only the keys
  that have a value in the file; a new version is written only when something changed.
- **Run**: `python3 scripts/populate_secrets.py <file> --account nonprod [--profile …] [--dry-run] [--yes]`. Order:
  validate the whole file → STS account check → read current state → print the plan (key names only) → confirm →
  write. Secrets whose containers do not exist yet (layer not applied) are skipped and reported, so the same command
  can be repeated after each layer.
- **Dependencies**: Python ≥ 3.11 and boto3 (apt `python3-boto3`, or `uv run` with the inline script metadata).

## Acceptance criteria (frozen)
| AC | Criterion |
|---|---|
| AC-1 | The script reads a TOML file with an account table (`nonprod` or `production`) holding `account_id`, optional `region`, and one sub-table per secret ID with `KEY = "value"` entries. |
| AC-2 | Empty or whitespace-only values are ignored: keys without a value keep their current value in AWS; a secret without any value in the file is not touched. |
| AC-3 | Only externally issued secret IDs of the selected account and their known keys are accepted; any other ID or key (typo, generated secret, an environment of the other account) is rejected before any AWS call. |
| AC-4 | The script refuses to run when the caller's AWS account differs from the table's `account_id` (checked with STS before any Secrets Manager call). |
| AC-5 | The script never creates secrets: a secret that does not exist is reported as skipped and the others proceed. |
| AC-6 | A new secret version is written only when the merged value differs from the current one (re-runs are idempotent). |
| AC-7 | No secret value is ever printed, logged or passed on a command line; messages name secret IDs and keys only. |
| AC-8 | The plan (secret, keys new/changed, keys still missing) is shown before writing; writing needs an interactive `yes` or `--yes`; `--dry-run` writes nothing; without a terminal and without `--yes` the script refuses. |
| AC-9 | `KEY_FILE = "path"` reads that key from a file; setting both `KEY` and `KEY_FILE` is an error. |
| AC-10 | Values are checked for shape where it is known: OTLP endpoint `https://…`, numeric GitHub App id, installation id and Grafana instance id, PEM private key. |
| AC-11 | The committed reference file lists every accepted secret ID and key of both accounts with empty values; tests fail if it diverges from the script's schema or from the secrets Terraform defines. |
| AC-12 | The script and the reference file contain no secret; filled files matching the documented names are git-ignored; the script warns when the input file is readable by other users (POSIX). |
| AC-13 | The documentation (setup guide, secrets, operator guide, ownership, runbooks, ADR) and code comments refer to the new script; `populate-secrets.sh` is removed. |
| AC-14 | The infrastructure repository's CI runs the script's tests. |

## Test plan
Unit tests (`scripts/tests/test_populate_secrets.py`, `unittest`, botocore `Stubber` so every request is validated
against the real Secrets Manager and STS API models; no AWS account): one or more tests per AC-1…AC-12, including a
test that parses the Terraform `external_secrets` / `platform_secrets` maps and the reference file. Run locally and
in `terraform-checks` (AC-14). AC-13 by review and `grep`.
