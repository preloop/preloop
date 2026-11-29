#!/usr/bin/env bash
# Publish the packaged release chart and the Artifact Hub repository metadata.
# Run from the repository root after logging Helm and ORAS into ghcr.io.
set -euo pipefail

version=${1:?usage: publish-release-chart.sh VERSION CHART.tgz}
chart=${2:?missing release chart archive}
repo=ghcr.io/preloop/charts/preloop
metadata=helm/artifacthub-repo.yml
err=$(mktemp)
trap 'rm -f "$err"' EXIT

ensure_layer() {
  local tag=$1 file=$2 media_type=$3
  shift 3
  local manifest delay
  test -f "$file"
  # Helm uploads by digest, then reads that digest to apply the version tag.
  # GHCR can briefly return 404 between those calls. Reuse the exact archive
  # (including its mtime) so Helm retries the same manifest.
  for delay in 0 2 4 8 16; do
    sleep "$delay"
    if manifest=$(oras manifest fetch "$repo:$tag" 2>"$err"); then
      if python3 -c '
import hashlib, json, sys
with open(sys.argv[1], "rb") as f:
    digest = "sha256:" + hashlib.file_digest(f, "sha256").hexdigest()
layers = json.load(sys.stdin)["layers"]
sys.exit(not any(layer["digest"] == digest and layer["mediaType"] == sys.argv[2]
                 for layer in layers))
' "$file" "$media_type" <<<"$manifest"; then
        echo "$repo:$tag already contains $file"
        return 0
      fi
      if [[ "$tag" != artifacthub.io ]]; then
        echo "$repo:$tag already exists with different chart content" >&2
        return 1
      fi
    elif ! grep -Fq ': not found' "$err"; then
      cat "$err" >&2
      return 1
    fi
    if "$@"; then return 0; fi
  done
  echo "Could not publish $repo:$tag" >&2
  return 1
}

ensure_layer "${version//+/_}" "$chart" application/vnd.cncf.helm.chart.content.v1.tar+gzip \
  helm push "$chart" "oci://${repo%/*}"
ensure_layer artifacthub.io "$metadata" application/vnd.cncf.artifacthub.repository-metadata.layer.v1.yaml \
  oras push "$repo:artifacthub.io" \
    --config /dev/null:application/vnd.cncf.artifacthub.config.v1+yaml \
    "$metadata:application/vnd.cncf.artifacthub.repository-metadata.layer.v1.yaml"
