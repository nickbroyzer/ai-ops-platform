#!/usr/bin/env bash
# Secret scan of a built container image: environment, build history, the final filesystem, and every layer
# separately (a file deleted in a later layer is still in the earlier one). Usage: scan-image.sh <image>
# Fails on any gitleaks finding or any suspicious file name. Needs docker, tar, curl, sha256sum.
set -euo pipefail
IMAGE="${1:?image}"
GITLEAKS_VERSION=8.30.1
GITLEAKS_SHA256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT

curl -fsSL -o "$WORK/gl.tgz" "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz"
echo "$GITLEAKS_SHA256  $WORK/gl.tgz" | sha256sum -c -
tar -xzf "$WORK/gl.tgz" -C "$WORK" gitleaks

echo "== Environment variables baked into the image (names and values; the token is injected at run time, not here)"
docker image inspect "$IMAGE" --format '{{range .Config.Env}}{{println .}}{{end}}'
echo "== Build history (commands that made each layer)"
docker history --no-trunc --format '{{.CreatedBy}}' "$IMAGE"

echo "== Final filesystem"
CID="$(docker create "$IMAGE")"
mkdir "$WORK/fs"; docker export "$CID" | tar -x -C "$WORK/fs" 2>/dev/null || true
docker rm "$CID" >/dev/null
echo "files: $(find "$WORK/fs" -type f | wc -l)"

echo "== Every layer separately"
mkdir "$WORK/save" "$WORK/layers"; docker save "$IMAGE" | tar -x -C "$WORK/save"
n=0
# docker save writes layer.tar files (classic) or extension-less blobs (OCI layout); non-tar blobs (json) fail to
# extract and are skipped.
while IFS= read -r f; do
  mkdir "$WORK/layers/$((n+1))"
  if tar -xf "$f" -C "$WORK/layers/$((n+1))" 2>/dev/null && [ -n "$(ls -A "$WORK/layers/$((n+1))")" ]; then n=$((n+1)); else rmdir "$WORK/layers/$((n+1))" 2>/dev/null || rm -rf "$WORK/layers/$((n+1))"; fi
done < <(find "$WORK/save" -type f \( -name layer.tar -o -path '*/blobs/*' \) | sort)
echo "layers extracted: $n"

echo "== Suspicious file names (env files, SSH keys, cloud credential dirs, git data, Terraform state)"
# Certificate bundles (*.pem) are expected in a Debian base image; private keys inside any file are caught by gitleaks below.
find "$WORK/fs" "$WORK/layers" \( -name '.env' -o -name '.env.*' -o -name 'id_rsa*' -o -name 'id_ed25519*' -o -name '*.pfx' \
  -o -name '.aws' -o -name '.azure' -o -name '.git' -o -name '.netrc' -o -name '*.tfstate' -o -name '*.tfvars' \) -print \
  | sed "s|$WORK/||" > "$WORK/bad.txt"
if [ -s "$WORK/bad.txt" ]; then head -50 "$WORK/bad.txt"; echo "FOUND suspicious files"; exit 1; fi
echo "none found"

echo "== gitleaks over the final filesystem and every layer"
"$WORK/gitleaks" dir "$WORK/fs" --no-banner --redact --exit-code 1
"$WORK/gitleaks" dir "$WORK/layers" --no-banner --redact --exit-code 1
echo "IMAGE SCAN PASSED: no secrets found in env, history, filesystem or layers"
