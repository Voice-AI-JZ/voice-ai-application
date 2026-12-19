#!/usr/bin/env bash
# Register the GitHub Actions self-hosted runner. Run ON the runner instance inside an SSM session
# (aws ssm start-session --target <ci_runner_instance_id>), as root:
#
#   sudo bash runner-setup.sh <nonprod|production> <owner>/voiceai-infrastructure <runner-version> \
#     <sha256 of actions-runner-linux-x64-<version>.tar.gz>
#
# The registration token is read from the terminal (never from arguments, files or user data). The runner runs as
# the unprivileged user "runner" with exactly one label, "voiceai-vpc-<account>" (no default labels such as
# "self-hosted"), so only jobs that ask for this account's runner by name land on it: terraform-deploy's platform
# layer of this account. It is registered to ONE repository, the infrastructure repository. Workflows on pull
# requests must never use this label (see docs/aws/github.md).
#
# Unregister before the runner instance is destroyed (teardown), with a removal token from the same settings page:
#   cd /home/runner/actions-runner && ./svc.sh stop && ./svc.sh uninstall && sudo -u runner ./config.sh remove
set -euo pipefail

usage="usage: runner-setup.sh <nonprod|production> <owner>/<repo> <runner-version> <sha256>"
account="${1:?$usage}"
repo="${2:?$usage}"
version="${3:?missing runner version, e.g. 2.330.0}"
sha256="${4:?missing the sha256 from the GitHub release page of the runner}"
case "$account" in
  nonprod|production) ;;
  *) echo "$usage" >&2; exit 2 ;;
esac
label="voiceai-vpc-${account}"

read -r -s -p "Registration token (Settings → Actions → Runners → New self-hosted runner): " token
echo

dir="/home/runner/actions-runner"
install -d -o runner -g runner "$dir"
cd "$dir"
archive="actions-runner-linux-x64-${version}.tar.gz"
curl -fsSL -o "$archive" "https://github.com/actions/runner/releases/download/v${version}/${archive}"
echo "${sha256}  ${archive}" | sha256sum --check
sudo -u runner tar xzf "$archive"
rm -f "$archive"
./bin/installdependencies.sh

sudo -u runner ./config.sh --unattended --url "https://github.com/${repo}" --token "$token" \
  --name "$(hostname)-$(basename "$repo")" --labels "$label" --no-default-labels --replace
./svc.sh install runner
./svc.sh start
echo "Runner registered for ${repo} with label ${label}."
