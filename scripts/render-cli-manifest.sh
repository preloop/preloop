#!/bin/sh
# Render the CLI manifest an instance pins (preloop.cli-manifest.v1, #2867).
#
#   render-cli-manifest.sh SUMS VERSION ASSET_DIR OUT
#   render-cli-manifest.sh --check MANIFEST SUMS VERSION ASSET_DIR
#
# SUMS is a SHA256SUMS file ("<hex>  <name>" lines), ASSET_DIR holds the six
# CLI binaries it names. Every one of the six release platforms must have an
# entry in SUMS and a file in ASSET_DIR whose SHA-256 equals that entry; a
# missing or different asset fails the run, so a release never ships an image
# that pins a hash it did not publish. --check renders again and fails unless
# MANIFEST is byte-identical.
set -eu

PLATFORMS="darwin-arm64 darwin-amd64 linux-amd64 linux-arm64 windows-amd64 windows-arm64"
BASE_URL=${PRELOOP_RELEASE_DOWNLOAD_BASE:-https://github.com/preloop/preloop/releases/download}

die() {
	printf 'render-cli-manifest: %s\n' "$1" >&2
	exit 1
}

sha256_of() {
	if command -v sha256sum >/dev/null 2>&1; then
		sha256sum "$1" | awk '{print $1}'
	elif command -v shasum >/dev/null 2>&1; then
		shasum -a 256 "$1" | awk '{print $1}'
	else
		die "no sha256sum or shasum"
	fi
}

render() {
	sums=$1 version=$2 dir=$3
	[ -r "$sums" ] || die "cannot read $sums"
	printf '%s' "$version" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$' ||
		die "version $version is not a release version"
	printf '{\n  "schema": "preloop.cli-manifest.v1",\n  "version": "%s",\n  "min_version": "%s",\n  "assets": {' \
		"$version" "$version"
	sep=""
	for platform in $PLATFORMS; do
		name="preloop-$platform"
		case "$platform" in windows-*) name="$name.exe" ;; esac
		# "<hex>  <name>" or "<hex> *<name>" (binary mode).
		want=$(awk -v n="$name" '$2 == n || $2 == "*" n { print tolower($1); exit }' "$sums")
		printf '%s' "$want" | grep -Eq '^[0-9a-f]{64}$' || die "SHA256SUMS has no entry for $name"
		[ -f "$dir/$name" ] || die "missing asset $name"
		have=$(sha256_of "$dir/$name")
		[ "$have" = "$want" ] || die "$name does not match its SHA256SUMS entry"
		size=$(wc -c <"$dir/$name" | tr -d ' \t')
		[ "$size" -gt 0 ] || die "$name is empty"
		printf '%s\n    "%s": {\n      "url": "%s/v%s/%s",\n      "sha256": "%s",\n      "size": %s\n    }' \
			"$sep" "$platform" "$BASE_URL" "$version" "$name" "$want" "$size"
		sep=","
	done
	printf '\n  }\n}\n'
}

if [ "${1:-}" = --check ]; then
	[ $# -eq 5 ] || die "usage: $0 --check MANIFEST SUMS VERSION ASSET_DIR"
	expected=$(render "$3" "$4" "$5") || exit 1
	printf '%s\n' "$expected" | cmp -s - "$2" || die "$2 differs from SHA256SUMS"
	exit 0
fi
[ $# -eq 4 ] || die "usage: $0 SUMS VERSION ASSET_DIR OUT"
out=$4
tmp="$out.tmp.$$"
render "$1" "$2" "$3" >"$tmp" || {
	rm -f "$tmp"
	exit 1
}
mv -f "$tmp" "$out"
