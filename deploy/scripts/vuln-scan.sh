#!/usr/bin/env bash
# Vulnerability scan of a built container image with Grype, pinned and checksum-verified (the same pattern as the
# gitleaks download in scan-image.sh). Fails on any HIGH or CRITICAL finding that has a fix available.
# Findings with no fix yet are listed but do not fail the build: nothing can be done about them except a different base image.
# Usage: vuln-scan.sh <image>   (the image must be in the local docker daemon). Needs docker, curl, sha256sum, tar.
set -euo pipefail
IMAGE="${1:?image}"
GRYPE_VERSION=0.124.0
GRYPE_SHA256=eac3d7bfde660dcf286c32da3e470e1dd957fe5fe31bf4b32967587b35fb28fe
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT

curl -fsSL -o "$WORK/grype.tgz" "https://github.com/anchore/grype/releases/download/v${GRYPE_VERSION}/grype_${GRYPE_VERSION}_linux_amd64.tar.gz"
echo "$GRYPE_SHA256  $WORK/grype.tgz" | sha256sum -c -
tar -xzf "$WORK/grype.tgz" -C "$WORK" grype

export GRYPE_DB_AUTO_UPDATE=true GRYPE_CHECK_FOR_APP_UPDATE=false
echo "== Every finding (informational), including ones with no fix yet"
"$WORK/grype" "docker:$IMAGE" -o table | tee "${VULN_REPORT:-/dev/null}" || true
echo "== Gate: fail on HIGH or CRITICAL with a fix available"
"$WORK/grype" "docker:$IMAGE" --only-fixed --fail-on high -o table
echo "IMAGE VULNERABILITY SCAN PASSED"
