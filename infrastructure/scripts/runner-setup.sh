#!/usr/bin/env bash
# Register the GitHub Actions self-hosted runner. Run ON the runner instance inside an SSM session
# (aws ssm start-session --target <ci_runner_instance_id>), as root:
#
#   sudo bash runner-setup.sh <owner>/<repository> <runner-version> <sha256 of actions-runner-linux-x64-<version>.tar.gz>
#
# The registration token is read from the terminal (never from arguments, files or user data), the runner runs as
# the unprivileged user "runner" with the label "voiceai-vpc", and is registered to ONE repository: the
# infrastructure repository (platform layer) or a GitOps repository (verification). Register one instance per
# repository. Workflows on pull requests must never use this label (see docs/aws/github.md).
set -euo pipefail

repo="${1:?usage: runner-setup.sh <owner>/<repo> <runner-version> <sha256>}"
version="${2:?missing runner version, e.g. 2.330.0}"
sha256="${3:?missing the sha256 from the GitHub release page of the runner}"
label="voiceai-vpc"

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
