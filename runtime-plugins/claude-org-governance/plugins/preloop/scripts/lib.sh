# shellcheck shell=sh
# Shared functions for the Preloop organization plugin hooks.
#
# Every hook sources this file. It runs under `sh` with only curl, a SHA-256
# tool (shasum or sha256sum) and the POSIX utilities. No jq, python, node, git
# or openssl. The scripts never read a credential store, never write outside
# CLAUDE_PLUGIN_DATA and ~/.preloop, and never touch Claude Code settings.

PRELOOP_PLUGIN_VERSION="0.1.0"
TAB=$(printf '\t')
NL='
'

# --- options and paths ----------------------------------------------------

opt_url() { printf '%s' "${CLAUDE_PLUGIN_OPTION_URL:-}" | sed 's:/*$::'; }
opt_org() { printf '%s' "${CLAUDE_PLUGIN_OPTION_ORG:-}"; }
opt_enroll() { printf '%s' "${CLAUDE_PLUGIN_OPTION_ENROLL:-}"; }
opt_rev() { printf '%s' "${CLAUDE_PLUGIN_OPTION_REV:-}"; }

# Accept HTTPS URLs and the exact loopback hosts used by the local stack.
# Parse the authority before checking the host, without running a URL tool.
allowed_url() {
	case "$1" in
	*[[:space:][:cntrl:]]* | *\\*) return 1 ;;
	https://* | http://*) ;;
	*) return 1 ;;
	esac
	_url_authority=${1#*://}
	_url_authority=${_url_authority%%[/?#]*}
	case "$_url_authority" in
	'' | *@*) return 1 ;;
	\[*\]*)
		_url_host=${_url_authority%%]*}']'
		_url_suffix=${_url_authority#*]}
		_url_ipv6=${_url_host#[}
		_url_ipv6=${_url_ipv6%]}
		case "$_url_ipv6" in '' | *[!0-9A-Fa-f:.]*) return 1 ;; esac
		;;
	*)
		_url_host=${_url_authority%%:*}
		_url_suffix=${_url_authority#"$_url_host"}
		case "$_url_host" in '' | *[!A-Za-z0-9._-]*) return 1 ;; esac
		;;
	esac
	case "$_url_suffix" in
	'') ;;
	:*)
		_url_port=${_url_suffix#:}
		case "$_url_port" in '' | *[!0-9]* | ??????*) return 1 ;; esac
		[ "$_url_port" -le 65535 ] || return 1
		;;
	*) return 1 ;;
	esac
	case "$1" in https://*) return 0 ;; esac
	case "$_url_host" in
	localhost | 127.0.0.1 | '[::1]') return 0 ;;
	*) return 1 ;;
	esac
}

# configured succeeds when the block delivered a permitted URL and a key.
configured() {
	[ -n "$(opt_enroll)" ] && allowed_url "$(opt_url)"
}

data_dir() { printf '%s' "${CLAUDE_PLUGIN_DATA:-}"; }
preloop_home() { printf '%s/.preloop' "$HOME"; }
bootstrap_dir() { printf '%s/org-bootstrap' "$(preloop_home)"; }
claude_config_dir() { printf '%s' "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"; }

# data_writable succeeds when the plugin data directory can hold state. When it
# cannot, hooks run stateless: no cache, the fail mode decides.
data_writable() {
	_d=$(data_dir)
	[ -n "$_d" ] || return 1
	mkdir -p "$_d" 2>/dev/null || return 1
	[ -w "$_d" ]
}

now_s() { date +%s; }

# --- hashing ----------------------------------------------------------------

# sha_tool prints the command that hashes stdin, or fails when there is none.
sha_tool() {
	if command -v shasum >/dev/null 2>&1; then
		printf 'shasum -a 256'
	elif command -v sha256sum >/dev/null 2>&1; then
		printf 'sha256sum'
	else
		return 1
	fi
}

# sha256_stdin prints the lowercase hex SHA-256 of stdin.
sha256_stdin() {
	_t=$(sha_tool) || return 1
	$_t | awk '{print tolower($1)}'
}

# sha256_str prints the hex SHA-256 of its argument (no trailing newline).
sha256_str() { printf '%s' "$1" | sha256_stdin; }

# sha256_file prints the hex SHA-256 of a file's bytes.
sha256_file() { sha256_stdin <"$1"; }

file_size() { wc -c <"$1" | tr -d ' \t'; }

HASH_FILE_LIMIT=500
HASH_BYTE_LIMIT=16777216
HASH_DEPTH_LIMIT=8
HASH_SCAN_LIMIT=2000

# canon_dir prints the physical path of a directory.
canon_dir() { (cd -P "$1" 2>/dev/null && pwd -P); }

# resolve_in_bound prints the physical path a symlink resolves to when that
# path exists and lies inside bound (already physical); fails otherwise. This
# mirrors the CLI, which follows a link only into the directory the extension
# was found in.
resolve_in_bound() {
	[ -e "$1" ] || return 1
	if [ -d "$1" ]; then
		_r=$(canon_dir "$1") || return 1
	else
		_p=$(canon_dir "$(dirname "$1")") || return 1
		_t=$(readlink "$1") || return 1
		case "$_t" in
		/*) _r=$_t ;;
		*) _r="$_p/$_t" ;;
		esac
		_rd=$(canon_dir "$(dirname "$_r")") || return 1
		_r="$_rd/$(basename "$_r")"
		# A chain of links: resolve the next hop the same way.
		if [ -L "$_r" ]; then
			_hops=${_hops:-0}
			_hops=$((_hops + 1))
			[ "$_hops" -le 40 ] || return 1
			resolve_in_bound "$_r" "$2"
			return $?
		fi
	fi
	case "$_r/" in
	"$2"/*) printf '%s' "$_r" ;;
	*) return 1 ;;
	esac
}

# _tree_walk rel dir depth: appends "path<TAB>digest" lines to $_tw_out.
# Returns 0, 2 (too large) or 3 (unreadable).
_tree_walk() {
	# shellcheck disable=SC3043 # dash, bash, busybox ash and zsh all have it.
	local rel dir depth e name full child
	rel=$1 dir=$2 depth=$3
	[ -d "$dir" ] && [ -r "$dir" ] && [ -x "$dir" ] || return 3
	for e in "$dir"/* "$dir"/.[!.]* "$dir"/..?*; do
		[ -e "$e" ] || [ -L "$e" ] || continue
		_tw_scanned=$((_tw_scanned + 1))
		[ "$_tw_scanned" -le "$HASH_SCAN_LIMIT" ] || return 2
		name=${e##*/}
		case "$name" in *"$NL"* | *"$TAB"*) return 3 ;; esac
		if [ -n "$rel" ]; then child="$rel/$name"; else child=$name; fi
		full=$e
		if [ -L "$e" ]; then
			_hops=0
			if ! full=$(resolve_in_bound "$e" "$_tw_bound"); then
				[ "$_tw_files" -lt "$HASH_FILE_LIMIT" ] || return 2
				_tw_files=$((_tw_files + 1))
				printf '%s\tsymlink\n' "$child" >>"$_tw_out"
				continue
			fi
		fi
		if [ -d "$full" ]; then
			[ $((depth + 1)) -le "$HASH_DEPTH_LIMIT" ] || return 2
			_tree_walk "$child" "$full" $((depth + 1)) || return $?
		elif [ -f "$full" ]; then
			[ "$_tw_files" -lt "$HASH_FILE_LIMIT" ] || return 2
			_tw_files=$((_tw_files + 1))
			[ -r "$full" ] || return 3
			_tw_total=$((_tw_total + $(file_size "$full")))
			[ "$_tw_total" -le "$HASH_BYTE_LIMIT" ] || return 2
			printf '%s\t%s\n' "$child" "$(sha256_file "$full")" >>"$_tw_out" || return 3
		else
			return 3
		fi
	done
	return 0
}

# tree_hash base bound prints "<hash><TAB><status>": the CLI's canonical tree
# digest of a directory (status ok), or an empty hash with too_large or
# unreadable. Per entry "<relative path>\0<hex sha256>\n" (a link that is not
# followed contributes "<path>\0symlink\n"), entries sorted by path as bytes,
# result "sha256:" + sha256(concatenation).
tree_hash() {
	if [ -L "$1" ] || [ ! -d "$1" ]; then
		printf '\tunreadable\n'
		return 0
	fi
	_tw_bound=$(canon_dir "$2") || {
		printf '\tunreadable\n'
		return 0
	}
	_tw_out=$(mktemp "${TMPDIR:-/tmp}/preloop-tree.XXXXXX") || return 1
	_tw_scanned=0 _tw_files=0 _tw_total=0
	_tree_walk "" "$1" 0
	_rc=$?
	if [ "$_rc" -eq 2 ]; then
		printf '\ttoo_large\n'
	elif [ "$_rc" -ne 0 ]; then
		printf '\tunreadable\n'
	else
		_h=$(LC_ALL=C sort -t "$TAB" -k1,1 "$_tw_out" |
			while IFS="$TAB" read -r _p _d; do
				printf '%s\000%s\n' "$_p" "$_d"
			done | sha256_stdin)
		printf 'sha256:%s\tok\n' "$_h"
	fi
	rm -f "$_tw_out"
}

# file_hash path prints "<hash><TAB><status>" for one command or agent file.
file_hash() {
	if [ ! -f "$1" ] || [ ! -r "$1" ]; then
		printf '\tunreadable\n'
	elif [ "$(file_size "$1")" -gt "$HASH_BYTE_LIMIT" ]; then
		printf '\ttoo_large\n'
	else
		printf 'sha256:%s\tok\n' "$(sha256_file "$1")"
	fi
}

# --- JSON ---------------------------------------------------------------------

# json_esc prints its argument as a JSON string body (no quotes).
json_esc() {
	printf '%s' "$1" | awk 'BEGIN { ORS = "" }
	{
		if (NR > 1) printf "\\n"
		gsub(/\\/, "\\\\"); gsub(/"/, "\\\""); gsub(/\t/, "\\t"); gsub(/\r/, "\\r")
		print
	}'
}

# json_str prints a JSON string, or null for an empty argument.
json_str() {
	if [ -z "$1" ]; then printf 'null'; else printf '"%s"' "$(json_esc "$1")"; fi
}

# json_dump reads JSON on stdin and prints one "<path><TAB><value>" line per
# scalar. Object keys and array indexes are joined with ".". Strings are
# unescaped (\uXXXX above ASCII is kept as written); null prints as empty.
json_dump() {
	awk '
	function emit(v) { print path_of() "\t" v }
	function path_of(   p, i) {
		p = ""
		for (i = 1; i <= depth; i++) p = (p == "" ? "" : p ".") key[i]
		return p
	}
	function str(   out, c, h) {
		out = ""
		pos++
		while (pos <= n) {
			c = substr(s, pos, 1)
			if (c == "\"") { pos++; return out }
			if (c == "\\") {
				pos++; c = substr(s, pos, 1)
				if (c == "n") out = out "\n"
				else if (c == "t") out = out "\t"
				else if (c == "r") out = out "\r"
				else if (c == "b" || c == "f") out = out ""
				else if (c == "u") {
					h = substr(s, pos + 1, 4)
					if (h ~ /^00[2-7][0-9a-fA-F]$/) out = out sprintf("%c", hex(h))
					else out = out "\\u" h
					pos += 4
				} else out = out c
			} else out = out c
			pos++
		}
		return out
	}
	function hex(h,   i, v, d) {
		v = 0
		for (i = 1; i <= length(h); i++) {
			d = index("0123456789abcdef", tolower(substr(h, i, 1))) - 1
			v = v * 16 + d
		}
		return v
	}
	function after_value() {
		if (depth > 0 && kind[depth] == "a") key[depth] = key[depth] + 1
	}
	{ s = s $0 "\n" }
	END {
		n = length(s); pos = 1; depth = 0; expect_key = 0
		while (pos <= n) {
			c = substr(s, pos, 1)
			# index() rather than a bracket regex: BusyBox awk parses
			# escaped brackets differently.
			if (index(" \t\r\n,:", c)) {
				if (c == ",") expect_key = (depth > 0 && kind[depth] == "o")
				pos++; continue
			}
			if (c == "{") { depth++; kind[depth] = "o"; key[depth] = ""; expect_key = 1; pos++; continue }
			if (c == "[") { depth++; kind[depth] = "a"; key[depth] = 0; expect_key = 0; pos++; continue }
			if (c == "}" || c == "]") { depth--; pos++; after_value(); expect_key = 0; continue }
			if (c == "\"") {
				v = str()
				if (expect_key) { key[depth] = v; expect_key = 0; continue }
				emit(v); after_value(); continue
			}
			v = ""
			while (pos <= n) {
				c = substr(s, pos, 1)
				if (index(" \t\r\n,:]}", c)) break
				v = v c; pos++
			}
			if (v == "") { pos++; continue }
			emit(v == "null" ? "" : v); after_value()
		}
	}'
}

# json_get path reads JSON on stdin and prints the scalar at path.
json_get() {
	json_dump | awk -F '\t' -v p="$1" '$1 == p { sub(/^[^\t]*\t/, ""); print; exit }'
}

# --- identity -----------------------------------------------------------------

# machine_id prints a stable id for this machine. Order: systemd/dbus machine
# id, the macOS platform UUID, then a random id kept in the plugin data dir.
machine_id() {
	for _f in /etc/machine-id /var/lib/dbus/machine-id; do
		if [ -r "$_f" ]; then
			_m=$(tr -d ' \t\r\n' <"$_f")
			[ -n "$_m" ] && {
				printf '%s' "$_m"
				return 0
			}
		fi
	done
	if [ "$(uname -s)" = Darwin ] && command -v ioreg >/dev/null 2>&1; then
		_m=$(ioreg -rd1 -c IOPlatformExpertDevice 2>/dev/null |
			awk -F '"' '/IOPlatformUUID/ { print $4; exit }')
		[ -n "$_m" ] && {
			printf '%s' "$_m"
			return 0
		}
	fi
	_d=$(data_dir)
	if [ -n "$_d" ] && [ -r "$_d/machine-id" ]; then
		cat "$_d/machine-id"
		return 0
	fi
	_m=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
	if data_writable; then printf '%s' "$_m" >"$_d/machine-id"; fi
	printf '%s' "$_m"
}

# plugin_device_ref: sha256("preloop-plugin-device:v1:" + connection + ":" + machine id)
plugin_device_ref() { sha256_str "preloop-plugin-device:v1:$(opt_org):$(machine_id)"; }

# user_ref separates OS users on one machine (server contract):
# sha256("preloop-plugin-user:v1:" + connection + ":" + numeric uid)
user_ref() { sha256_str "preloop-plugin-user:v1:$(opt_org):$(id -u)"; }

# project_ref: sha256("preloop-plugin-project:v1:" + connection + ":" + path).
# The path itself never leaves the device.
project_ref() { sha256_str "preloop-plugin-project:v1:$(opt_org):$1"; }

os_name() {
	case "$(uname -s)" in
	Darwin) printf 'darwin' ;;
	Linux) printf 'linux' ;;
	MINGW* | MSYS* | CYGWIN*) printf 'windows' ;;
	*) uname -s | tr '[:upper:]' '[:lower:]' ;;
	esac
}

arch_name() {
	case "$(uname -m)" in
	x86_64 | amd64) printf 'amd64' ;;
	arm64 | aarch64) printf 'arm64' ;;
	*) uname -m ;;
	esac
}

# --- device token and caches --------------------------------------------------

device_token() {
	_d=$(data_dir)
	[ -r "$_d/device.json" ] || return 1
	json_get token <"$_d/device.json"
}

# write_atomic path: writes stdin to path through a rename in the same dir.
write_atomic() {
	_tmp="$1.tmp.$$"
	(umask 077 && cat >"$_tmp") && mv -f "$_tmp" "$1"
}

# policy_get key prints a value from the cached policy.json.
policy_get() {
	_d=$(data_dir)
	[ -r "$_d/policy.json" ] || return 1
	json_get "$1" <"$_d/policy.json"
}

# http method path [body] calls the instance with the device token. Sets
# HTTP_STATUS (000 when the call failed) and HTTP_BODY. Call it directly, not in
# a command substitution, or the variables are lost.
http() {
	HTTP_STATUS=000 HTTP_BODY=""
	_tok=$(device_token) || return 1
	_resp=$(mktemp "${TMPDIR:-/tmp}/preloop-http.XXXXXX") || return 1
	if [ -n "${3:-}" ]; then
		HTTP_STATUS=$(printf '%s' "$3" | curl -sS -m "${HTTP_TIMEOUT:-10}" -o "$_resp" \
			-w '%{http_code}' -X "$1" -H "Authorization: Bearer $_tok" \
			-H 'Content-Type: application/json' --data-binary @- \
			"$(opt_url)$2" 2>/dev/null) || HTTP_STATUS=000
	else
		HTTP_STATUS=$(curl -sS -m "${HTTP_TIMEOUT:-10}" -o "$_resp" -w '%{http_code}' \
			-X "$1" -H "Authorization: Bearer $_tok" "$(opt_url)$2" 2>/dev/null) ||
			HTTP_STATUS=000
	fi
	HTTP_BODY=$(cat "$_resp")
	rm -f "$_resp"
	# 401: the token was replaced, rejected or offboarded. Forget it; the next
	# session claims again.
	if [ "$HTTP_STATUS" = 401 ]; then rm -f "$(data_dir)/device.json"; fi
	export HTTP_STATUS HTTP_BODY
}

# --- shim ---------------------------------------------------------------------

# PLUGIN_HOOK_PROBE is what `preloop agents plugin-hook probe` prints when the
# binary has the hook engine (#2867).
PLUGIN_HOOK_PROBE="preloop-plugin-hook v1"

# cli_handoff event: when the CLI layer is enrolled, exec it with stdin. Does
# not return in that case. The state file names the engine version and the
# binary's size as the CLI last saw it; when either is missing or the size
# differs (the binary was replaced, for example rolled back to a build without
# the engine), the binary is asked once with `plugin-hook probe`. A binary that
# does not answer with PLUGIN_HOOK_PROBE leaves the hook to the shell layer.
cli_handoff() {
	_s="$(bootstrap_dir)/state.json"
	[ -r "$_s" ] || return 0
	_sd=$(json_dump <"$_s" 2>/dev/null)
	_sget() { printf '%s\n' "$_sd" | awk -F '\t' -v p="$1" '$1 == p { sub(/^[^\t]*\t/, ""); print; exit }'; }
	_state=$(_sget state)
	_bin=$(_sget binary)
	[ "$_state" = enrolled ] && [ -n "$_bin" ] && [ -f "$_bin" ] && [ -x "$_bin" ] || return 0
	if [ "$(_sget plugin_hook)" != v1 ] || [ "$(file_size "$_bin")" != "$(_sget binary_size)" ]; then
		[ "$("$_bin" agents plugin-hook probe </dev/null 2>/dev/null)" = "$PLUGIN_HOOK_PROBE" ] ||
			return 0
	fi
	exec "$_bin" agents plugin-hook "$1"
}

# cli_hooks_present succeeds when user or managed settings already hold a hook
# from an attended `preloop agents onboard` (its ownership marker).
cli_hooks_present() {
	for _f in "$(claude_config_dir)/settings.json" \
		"/Library/Application Support/ClaudeCode/managed-settings.json" \
		/etc/claude-code/managed-settings.json; do
		if [ -r "$_f" ] && grep -q 'agents permission-hook' "$_f" 2>/dev/null; then
			return 0
		fi
	done
	return 1
}

# detach runs a command in the background, outliving the hook, with no stdio.
detach() {
	(nohup "$@" </dev/null >/dev/null 2>&1 &) >/dev/null 2>&1
}

# log_jsonl step result reason: one line in ~/.preloop/logs/org-bootstrap.jsonl.
log_jsonl() {
	_ld="$(preloop_home)/logs"
	mkdir -p "$_ld" 2>/dev/null || return 0
	(umask 077 && printf '{"ts":%s,"step":%s,"result":%s,"reason":%s,"layer":"plugin"}\n' \
		"$(now_s)" "$(json_str "$1")" "$(json_str "$2")" "$(json_str "${3:-}")" \
		>>"$_ld/org-bootstrap.jsonl") 2>/dev/null || true
}

# --- fallback state -----------------------------------------------------------

# default_fail_mode: closed in the preloop-strict build (marker file), open
# otherwise. A cached policy overrides it.
default_fail_mode() {
	if [ -e "$SCRIPT_DIR/../strict" ]; then printf 'closed'; else printf 'open'; fi
}

fail_mode() {
	_fm=$(policy_get fail_mode 2>/dev/null)
	case "$_fm" in
	open | closed) printf '%s' "$_fm" ;;
	*) default_fail_mode ;;
	esac
}

# discovery_off succeeds when the server told this device to go quiet.
discovery_off() { [ "$(policy_get discovery 2>/dev/null)" = false ]; }

# seat_claims prints "email<TAB>org id" from `claude auth status --json`, which
# prints the signed-in account without touching the credential store.
seat_claims() {
	command -v claude >/dev/null 2>&1 || return 1
	_auth=$(claude auth status --json 2>/dev/null) || return 1
	printf '%s\t%s\n' "$(printf '%s' "$_auth" | json_get email)" \
		"$(printf '%s' "$_auth" | json_get orgId)"
}

# ensure_device claims a device token once and stores it with mode 600.
ensure_device() {
	_d=$(data_dir)
	[ -r "$_d/device.json" ] && return 0
	data_writable || return 1
	_claims=$(seat_claims) || _claims=$TAB
	_email=${_claims%%"$TAB"*}
	_corg=${_claims#*"$TAB"}
	_body=$(printf '{"org":%s,"plugin_device_ref":"%s","user_ref":"%s","seat_email":%s,"claude_org_id":%s,"session_id":%s,"os":"%s","arch":"%s","plugin_version":"%s"}' \
		"$(json_str "$(opt_org)")" "$(plugin_device_ref)" "$(user_ref)" \
		"$(json_str "$_email")" "$(json_str "$_corg")" \
		"$(json_str "${CLAUDE_CODE_SESSION_ID:-}")" "$(os_name)" "$(arch_name)" \
		"$PRELOOP_PLUGIN_VERSION")
	_resp=$(printf '%s' "$_body" | curl -sS -m 4 -f -X POST \
		-H "Authorization: Bearer $(opt_enroll)" -H 'Content-Type: application/json' \
		--data-binary @- "$(opt_url)/api/v1/claude-org/devices/claim" 2>/dev/null) || return 1
	_tok=$(printf '%s' "$_resp" | json_get token)
	_id=$(printf '%s' "$_resp" | json_get device_id)
	case "$_tok" in cod_*) ;; *) return 1 ;; esac
	printf '{"device_id":%s,"token":%s}\n' "$(json_str "$_id")" "$(json_str "$_tok")" |
		write_atomic "$_d/device.json"
	chmod 600 "$_d/device.json"
}

# decision_lookup kinds id: prints "<decision><TAB><reason>" for the first
# matching line (a deny wins over an allow), "unknown" when no line matches.
decision_lookup() {
	awk -F '\t' -v kinds=" $1 " -v id="$2" '
	NR == 1 { next }
	index(kinds, " " $1 " ") && $2 == id {
		if ($3 == "deny") { print "deny\t" $4; found = 1; exit }
		if ($3 == "allow") allowed = 1
	}
	END { if (!found) print (allowed ? "allow\t" : "unknown\t") }
	' "$(data_dir)/decisions.tsv"
}

# decisions_header key prints a field of the decision set's header line.
decisions_header() {
	head -n 1 "$(data_dir)/decisions.tsv" 2>/dev/null | tr '\t' '\n' |
		awk -F '=' -v k="$1" '$1 == k { sub(/^[^=]*=/, ""); print; exit }'
}

# cache_fresh succeeds when the decision set exists and is younger than the
# policy's decision_max_age_s.
cache_fresh() {
	_d=$(data_dir)
	[ -r "$_d/decisions.tsv" ] && [ -r "$_d/policy.json" ] || return 1
	head -n 1 "$_d/decisions.tsv" | grep -q '^#preloop.decisions.v1' || return 1
	_at=$(policy_get decisions_at) || return 1
	_max=$(policy_get decision_max_age_s) || return 1
	case "$_at$_max" in *[!0-9]* | '') return 1 ;; esac
	[ $(($(now_s) - _at)) -le "$_max" ]
}
