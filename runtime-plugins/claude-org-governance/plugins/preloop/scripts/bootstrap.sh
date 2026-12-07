#!/bin/sh
# Bootstrap starter. Runs only when the server's report response says
# `start` (or `remove`). It verifies the CLI download against the manifest the
# instance serves, installs it for this user and hands over to
# `preloop agents bootstrap`. It refuses to run without that manifest.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib.sh"
configured || exit 0
D=$(data_dir)
B=$(bootstrap_dir)
ACTION=${1:-start}
FS_ROOT=${PRELOOP_BOOTSTRAP_FS_ROOT:-}

if [ "$(os_name)" = windows ]; then
	TARGET="${LOCALAPPDATA:-$HOME/AppData/Local}/Preloop/bin/preloop.exe"
else
	TARGET="$HOME/.local/bin/preloop"
fi

# status state reason [cli_version]: tells the server and keeps a copy in the
# plugin data dir for the next report.
status() {
	printf '%s' "$1" >"$D/bootstrap-state" 2>/dev/null
	printf '%s' "$2" >"$D/bootstrap-reason" 2>/dev/null
	http POST /api/v1/claude-org/devices/status \
		"$(printf '{"bootstrap":{"state":"%s","reason":%s,"cli_version":%s}}' \
			"$1" "$(json_str "$2")" "$(json_str "${3:-}")")"
}

# skip reason: reported, nothing written outside the plugin data dir. A skip
# is posted once per reason, plugin version and block revision; the server
# also stops answering `start` after a skip that does not pass on its own,
# which is what keeps a stateless device from posting it again.
skip() {
	_skey="$1:$PRELOOP_PLUGIN_VERSION:$(opt_rev)"
	[ "$(cat "$D/bootstrap-skip" 2>/dev/null)" = "$_skey" ] && exit 0
	status skipped "$1"
	[ "$HTTP_STATUS" = 200 ] && printf '%s' "$_skey" >"$D/bootstrap-skip" 2>/dev/null
	exit 0
}

if [ "$ACTION" = remove ]; then
	if [ -x "$TARGET" ]; then
		if ! "$TARGET" agents bootstrap --remove --quiet </dev/null >/dev/null 2>&1; then
			status failed remove_failed
			exit 0
		fi
	else
		[ -e "$B/installed-by-bootstrap" ] && rm -f "$TARGET"
		rm -rf "$B"
	fi
	status offboarded ""
	exit 0
fi

# --- step 1: eligibility (no file outside the data dir yet) -------------------
if [ -e "$B/opt-out" ] || [ -e "$D/opt-out" ]; then
	status opted_out ""
	exit 0
fi
[ "${CLAUDE_CODE_REMOTE:-}" = true ] && skip container
for _m in "$FS_ROOT/.dockerenv" "$FS_ROOT/run/.containerenv"; do
	[ -e "$_m" ] && skip container
done
[ -n "${KUBERNETES_SERVICE_HOST:-}" ] || [ -n "${CI:-}" ] || [ -n "${CODESPACES:-}" ] &&
	skip container
if [ -d "$HOME/.preloop" ]; then
	[ -w "$HOME/.preloop" ] || skip read_only
else
	[ -w "$HOME" ] || skip read_only
fi
# A read-only plugin data directory holds no device token for the CLI to
# exchange, and the environment is not one a resident service belongs in.
stateless && skip read_only
sha_tool >/dev/null || skip no_sha_tool
case "$(os_name)" in
darwin) command -v launchctl >/dev/null 2>&1 || skip no_service_manager ;;
linux) command -v systemctl >/dev/null 2>&1 || skip no_service_manager ;;
windows) command -v schtasks >/dev/null 2>&1 || command -v schtasks.exe >/dev/null 2>&1 ||
	skip no_service_manager ;;
*) skip unsupported_platform ;;
esac
[ -e "$HOME/.preloop/runner.json" ] && [ -e "$HOME/.preloop/config.yaml" ] &&
	skip already_onboarded

# Retry window: 6 h after a failure; checksum and guard failures wait for a
# different manifest.
_now=$(now_s)
if [ -r "$D/bootstrap-failed" ]; then
	IFS="$TAB" read -r _fat _freason _fmanifest <"$D/bootstrap-failed"
	case "$_freason" in
	checksum_mismatch | binary_guarded) _hold=1 ;;
	*) [ $((_now - ${_fat:-0})) -lt 21600 ] && exit 0 ;;
	esac
fi

http GET /api/v1/claude-org/devices/cli-manifest
MANIFEST=$HTTP_BODY
MSTATUS=$HTTP_STATUS
MDUMP=$(printf '%s' "$MANIFEST" | json_dump fields)
mget() { printf '%s\n' "$MDUMP" | awk -F '\t' -v p="$1" '$1 == p { sub(/^[^\t]*\t/, ""); print; exit }'; }
MHASH=$(printf '%s' "$MANIFEST" | sha256_stdin)

fail() {
	printf '%s\t%s\t%s\n' "$(now_s)" "$1" "$MHASH" >"$D/bootstrap-failed"
	log_jsonl "${2:-bootstrap}" failed "$1"
	status failed "$1"
	rm -rf "$B/lock"
	exit 0
}

if [ "${_hold:-}" = 1 ] && [ "$_fmanifest" = "$MHASH" ]; then exit 0; fi

if [ "$MSTATUS" != 200 ] || [ "$(mget schema)" != preloop.cli-manifest.v1 ]; then
	# No manifest, no download: nothing outside the data dir is written.
	printf '%s\t%s\t%s\n' "$_now" no_manifest "" >"$D/bootstrap-failed"
	status failed no_manifest
	exit 0
fi
PLATFORM="$(os_name)-$(arch_name)"
ASSET_URL=$(mget "assets.$PLATFORM.url")
ASSET_SHA=$(mget "assets.$PLATFORM.sha256" | tr 'A-F' 'a-f')
MIN_VERSION=$(mget min_version)
if [ -z "$ASSET_URL" ] || [ "${#ASSET_SHA}" -ne 64 ]; then
  skip unsupported_platform
fi
allowed_url "$ASSET_URL" || skip unsupported_platform

# --- step 2: lock ------------------------------------------------------------
mkdir -p "$B" 2>/dev/null || skip read_only
if ! mkdir "$B/lock" 2>/dev/null; then
	_at=$(cat "$B/lock/at" 2>/dev/null)
	_unstamped=0
	case "$_at" in
	'' | *[!0-9]*)
		# A lock without a stamp may still be getting initialized.
		_at=$(stat -f %m "$B/lock" 2>/dev/null) ||
			_at=$(stat -c %Y "$B/lock" 2>/dev/null) || exit 0
		_unstamped=1
		;;
	esac
	[ $((_now - _at)) -gt 900 ] || exit 0
	_retired="$B/retired-locks/$_at"
	mkdir -p "$_retired" || exit 0
	if [ "$_unstamped" -eq 1 ]; then
		# Keep even an uninitialized lock nonempty once retired.
		mkdir "$B/lock/retiring" 2>/dev/null || [ -d "$B/lock/retiring" ] || exit 0
	fi
	# All contenders that read this stamp rename to the same destination.
	# Keep the retired directory so a delayed contender cannot move a new lock.
	mv "$B/lock" "$_retired/" 2>/dev/null || exit 0
	mkdir "$B/lock" 2>/dev/null || exit 0
	_took_over=1
fi
printf '%s' "$(now_s)" >"$B/lock/at"
printf '%s' "$$" >"$B/lock/pid"
[ "${_took_over:-0}" -eq 0 ] || log_jsonl lock taken_over ""
status running ""

# --- steps 4 to 6: download, verify, install, hand over ----------------------
TMP="$B/preloop.download.$$"
log_jsonl download started ""
if ! curl -fsSL -m 600 -o "$TMP" "$ASSET_URL" 2>/dev/null; then
	rm -f "$TMP"
	fail download_failed download
fi
if [ "$(sha256_file "$TMP")" != "$ASSET_SHA" ]; then
	rm -f "$TMP"
	fail checksum_mismatch verify
fi
# An optional platform signature (#2867): where the platform tool exists, an
# asset that fails it is refused like a hash mismatch. codesign is macOS only;
# an authenticode signature is checked by the PowerShell starter.
SIG_KIND=$(mget "assets.$PLATFORM.signature.kind")
SIG_ID=$(mget "assets.$PLATFORM.signature.identity")
_codesign=$(command -v codesign 2>/dev/null) || _codesign=/usr/bin/codesign
if [ "$SIG_KIND" = apple-notarized ] && [ -x "$_codesign" ]; then
	_team=$("$_codesign" -dv --verbose=2 "$TMP" 2>&1 | sed -n 's/^TeamIdentifier=//p')
	if ! "$_codesign" --verify --strict "$TMP" >/dev/null 2>&1 || [ -z "$SIG_ID" ] || [ "$_team" != "$SIG_ID" ]; then
		rm -f "$TMP"
		fail checksum_mismatch verify
	fi
fi
log_jsonl verify ok ""

# version_ge a b: a >= b for dotted versions (a leading v is ignored).
version_ge() {
	awk -v a="${1#v}" -v b="${2#v}" 'BEGIN {
		n = split(a, x, /[.-]/); m = split(b, y, /[.-]/)
		for (i = 1; i <= (n > m ? n : m); i++) {
			if (x[i] + 0 > y[i] + 0) exit 0
			if (x[i] + 0 < y[i] + 0) exit 1
		}
		exit 0 }'
}

if [ -e "$TARGET" ]; then
	# `preloop version` (the CLI has no --version flag).
	_have=$("$TARGET" version </dev/null 2>/dev/null | awk '{ for (i = 1; i <= NF; i++) if ($i ~ /^v?[0-9]+\.[0-9]+/) { print $i; exit } }')
	if [ -n "$_have" ] && [ -n "$MIN_VERSION" ] && version_ge "$_have" "$MIN_VERSION"; then
		rm -f "$TMP"
		log_jsonl install kept_existing ""
	elif [ ! -w "$TARGET" ]; then
		rm -f "$TMP"
		fail binary_guarded install
	else
		install -m 755 "$TMP" "$TARGET" || fail service_install_failed install
		rm -f "$TMP"
		log_jsonl install replaced ""
	fi
else
	if ! mkdir -p "$(dirname "$TARGET")" || ! install -m 755 "$TMP" "$TARGET"; then
		rm -f "$TMP"
		fail service_install_failed install
	fi
	rm -f "$TMP"
	: >"$B/installed-by-bootstrap"
	log_jsonl install installed ""
fi

"$TARGET" agents bootstrap --url "$(opt_url)" --device-token-file "$D/device.json" \
	--quiet </dev/null >/dev/null 2>&1
_rc=$?
if [ "$_rc" -ne 0 ]; then
	fail exchange_failed exchange
fi
rm -f "$D/bootstrap-failed"
# The CLI reported enrolled to the server; keep the local copy in step.
printf '%s' enrolled >"$D/bootstrap-state" 2>/dev/null
: >"$D/bootstrap-reason" 2>/dev/null
log_jsonl exchange ok ""
rm -rf "$B/lock"
exit 0
