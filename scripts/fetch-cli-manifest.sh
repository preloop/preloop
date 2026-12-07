#!/bin/sh
# Render the CLI manifest of a published release (preloop.cli-manifest.v1).
#
#   fetch-cli-manifest.sh VERSION OUT
#
# For an image built outside this repository's release workflow (a downstream
# build from a checkout of the release tag), which otherwise ships no
# manifest: the instance then answers 404 at /install/cli-manifest.json and
# organization devices report failed: no_manifest. It downloads the release's
# SHA256SUMS and the six CLI binaries, and renders with render-cli-manifest.sh,
# which checks every binary against SHA256SUMS. The result is byte-identical
# to the manifest the release workflow bakes into its own image.
#
# PRELOOP_RELEASE_DOWNLOAD_BASE overrides the download base (tests, mirrors).
set -eu

[ $# -eq 2 ] || {
	printf 'usage: %s VERSION OUT\n' "$0" >&2
	exit 1
}
version=${1#v}
out=$2
here=$(cd "$(dirname "$0")" && pwd)
base=${PRELOOP_RELEASE_DOWNLOAD_BASE:-https://github.com/preloop/preloop/releases/download}
work=$(mktemp -d "${TMPDIR:-/tmp}/cli-manifest.XXXXXX")
trap 'rm -rf "$work"' EXIT INT TERM

fetch() {
	curl -fsSL --retry 3 -o "$work/$1" "$base/v$version/$1" || {
		printf 'fetch-cli-manifest: cannot download %s for v%s\n' "$1" "$version" >&2
		exit 1
	}
}

fetch SHA256SUMS
for name in preloop-darwin-arm64 preloop-darwin-amd64 preloop-linux-amd64 \
	preloop-linux-arm64 preloop-windows-amd64.exe preloop-windows-arm64.exe; do
	fetch "$name"
done
sh "$here/render-cli-manifest.sh" "$work/SHA256SUMS" "$version" "$work" "$out"
