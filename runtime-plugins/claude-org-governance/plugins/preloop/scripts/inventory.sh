#!/bin/sh
# Background job: claim a device token if needed, list Claude Code extensions,
# post the report, refresh policy.json and decisions.tsv, start or remove the
# bootstrap when the server says so. Sends names, scopes and hashes only: no
# file content, hook command, environment value or home path leaves the device.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib.sh"
configured || exit 0
STATELESS=false
if stateless; then
	# Read-only plugin data: claim for this run only, keep the cache (if any
	# temp directory is writable) in cache_dir, and say so in the report.
	STATELESS=true
	HTTP_TIMEOUT=4
	export HTTP_TIMEOUT
fi
ensure_device || exit 0
# D holds policy.json and decisions.tsv; empty when there is nowhere to keep
# them, and the report still goes out.
D=$(cache_dir) || D=""
TRIGGER=${1:-session_start}

LOCK=""
if [ -n "$D" ]; then
	# One run at a time per cache directory.
	mkdir "$D/inventory.lock" 2>/dev/null || {
		_age=$(($(now_s) - $(cat "$D/inventory.lock/at" 2>/dev/null || echo 0)))
		[ "$_age" -gt 300 ] || exit 0
	}
	now_s >"$D/inventory.lock/at"
	LOCK="$D/inventory.lock"
fi

EXT=$(mktemp "${TMPDIR:-/tmp}/preloop-ext.XXXXXX" 2>/dev/null) || {
	[ -z "$LOCK" ] || rm -rf "$LOCK"
	exit 0
}
trap 'rm -rf ${LOCK:+"$LOCK"} "$EXT"' EXIT INT TERM
COUNT=0
SKILL=complete COMMAND=complete SUBAGENT=complete PLUGIN=complete

partial() {
	case "$1" in
	skill) SKILL=partial ;;
	command) COMMAND=partial ;;
	subagent) SUBAGENT=partial ;;
	plugin) PLUGIN=partial ;;
	esac
}

# add kind id scope project_ref version hash status
add() {
	if [ "$COUNT" -ge 200 ] || [ "$(printf '%s' "$2" | wc -c)" -gt 128 ]; then
		partial "$1"
		return
	fi
	case "$2" in
	'' | *[[:cntrl:]]*) partial "$1"; return ;;
	esac
	[ "$COUNT" -eq 0 ] || printf ',' >>"$EXT"
	printf '{"kind":"%s","id":%s,"scope":"%s","project_ref":%s,"version":%s,"content_hash":%s,"content_hash_status":"%s"}' \
		"$1" "$(json_str "$2")" "$3" "$(json_str "$4")" "$(json_str "$5")" \
		"$(json_str "$6")" "$7" >>"$EXT"
	COUNT=$((COUNT + 1))
}

# front_name file fallback: the front matter name of a subagent definition.
front_name() {
	_n=$(awk 'NR == 1 { sub(/\r$/, ""); if ($0 != "---") exit; next }
		{ sub(/\r$/, "") }
		/^---$/ { exit }
		/^name:[ \t]*/ { sub(/^name:[ \t]*/, ""); gsub(/^["'\'']|["'\'']$/, ""); print; exit }' "$1" 2>/dev/null)
	if [ -n "$_n" ]; then printf '%s' "$_n"; else printf '%s' "$2"; fi
}

# scan_config dir scope project_ref root
scan_config() {
	_c=$1 _s=$2 _p=$3 _scan_root=$4
	for _kind in skill command subagent; do
		case "$_kind" in
		skill) _base="$_c/skills" ;;
		command) _base="$_c/commands" ;;
		subagent) _base="$_c/agents" ;;
		esac
		if [ -L "$_base" ]; then
			partial "$_kind"
			continue
		fi
		[ -e "$_base" ] || continue
		if [ ! -d "$_base" ] || [ ! -r "$_base" ] || [ ! -x "$_base" ]; then
			partial "$_kind"
			continue
		fi
		_base=$(canon_dir "$_base") || { partial "$_kind"; continue; }
		for _e in "$_base"/* "$_base"/.[!.]* "$_base"/..?*; do
			[ -e "$_e" ] || [ -L "$_e" ] || continue
			_id=${_e##*/}
			if [ "$_kind" != skill ]; then
				case "$_id" in *.[mM][dD]) _id=${_id%.*} ;; *) continue ;; esac
			else
				# Housekeeping folders (.trash, synced) are not skills; the
				# CLI skips the same names (tests/skill-exclusions/cases.json).
				case "$_id" in .* | synced) continue ;; esac
			fi
			_full=$_e _bound=$_base
			if [ -L "$_e" ]; then
				if [ "$_kind" = subagent ] || [ ! -e "$_e" ]; then
					partial "$_kind"
					continue
				fi
				if ! _full=$(resolve_entry_link "$_e" "$_base" "$_c" "$_scan_root"); then
					partial "$_kind"
					add "$_kind" "$_id" "$_s" "$_p" "" "" unreadable
					continue
				fi
			fi
			case "$_kind" in
			skill)
				[ -d "$_full" ] || continue
				case "$_full" in "$_base"/*) ;; *) _bound=$_full ;; esac
				_r=$(tree_hash "$_full" "$_bound")
				;;
			command | subagent)
				[ -f "$_full" ] || continue
				case "$_full" in *.[mM][dD]) ;; *) continue ;; esac
				[ "$_kind" != subagent ] || _id=$(front_name "$_full" "$_id")
				_r=$(file_hash "$_full")
				;;
			esac
			add "$_kind" "$_id" "$_s" "$_p" "" "${_r%%"$TAB"*}" "${_r#*"$TAB"}"
		done
	done
}

CFG=$(claude_config_dir)
scan_config "$CFG" user "" "$HOME"
if [ -n "${CLAUDE_PROJECT_DIR:-}" ] && [ -d "$CLAUDE_PROJECT_DIR/.claude" ]; then
	_abs=$(canon_dir "$CLAUDE_PROJECT_DIR")
	scan_config "$CLAUDE_PROJECT_DIR/.claude" project "$(project_ref "$_abs")" "$_abs"
fi

# Report the first installation of each plugin, marking skipped records partial.
INSTALLED="$CFG/plugins/installed_plugins.json"
if [ -e "$INSTALLED" ] || [ -L "$INSTALLED" ]; then
	if PLUGINS=$(json_dump plugins 2>/dev/null <"$INSTALLED"); then
		while IFS= read -r _record; do
			[ -n "$_record" ] || continue
			if [ "$_record" = partial ]; then
				partial plugin
				continue
			fi
			_id=${_record%%"$TAB"*}
			_record=${_record#*"$TAB"}
			_ver=${_record%%"$TAB"*}
			_path=${_record#*"$TAB"}
			_h="" _st=unreadable
			if [ -n "$_path" ] && [ -d "$_path" ]; then
				_mv=$(json_get version 2>/dev/null <"$_path/.claude-plugin/plugin.json")
				[ -n "$_mv" ] && _ver=$_mv
				_r=$(tree_hash "$_path" "$_path")
				_h=${_r%%"$TAB"*} _st=${_r#*"$TAB"}
			fi
			add plugin "$_id" user "" "$_ver" "$_h" "$_st"
		done <<EOF
$PLUGINS
EOF
	else
		partial plugin
	fi
fi

CC_VERSION=""
command -v claude >/dev/null 2>&1 &&
	CC_VERSION=$(claude --version 2>/dev/null | awk '{print $1; exit}')

# Only a stateless device sends the flag: a server from before it rejects
# unknown report fields, so a normal device's report stays as it was.
STATELESS_FIELD=""
[ "$STATELESS" = true ] && STATELESS_FIELD=',"stateless":true'
BOOT_STATE=$(cat "$(data_dir)/bootstrap-state" 2>/dev/null)
BOOT_REASON=$(cat "$(data_dir)/bootstrap-reason" 2>/dev/null)
BODY=$(printf '{"schema":"preloop.plugin-report.v1","session_id":%s,"rev":%s,"plugin_version":"%s","claude_code_version":%s,"trigger":"%s","kind_completeness":{"skill":"%s","command":"%s","subagent":"%s","plugin":"%s","hook":"failed","mcp_server":"failed"},"extensions":[%s],"bootstrap":{"state":"%s","reason":%s,"cli_version":null}%s}' \
	"$(json_str "${CLAUDE_CODE_SESSION_ID:-}")" "$(json_str "$(opt_rev)")" \
	"$PRELOOP_PLUGIN_VERSION" "$(json_str "$CC_VERSION")" "$TRIGGER" \
	"$SKILL" "$COMMAND" "$SUBAGENT" "$PLUGIN" \
	"$(cat "$EXT")" "${BOOT_STATE:-none}" "$(json_str "$BOOT_REASON")" "$STATELESS_FIELD")
# Tests read the exact body that left the device.
[ -n "${PRELOOP_PLUGIN_TEST_CAPTURE:-}" ] && printf '%s' "$BODY" >"$PRELOOP_PLUGIN_TEST_CAPTURE"

http POST /api/v1/claude-org/devices/report "$BODY"
if [ "$HTTP_STATUS" = 422 ] && [ -n "$STATELESS_FIELD" ]; then
	# An older server: send the same report without the flag.
	http POST /api/v1/claude-org/devices/report "$(printf '%s' "$BODY" | sed 's/,"stateless":true}$/}/')"
fi
RESP=$HTTP_BODY
[ "$HTTP_STATUS" = 200 ] || exit 0
DUMP=$(printf '%s' "$RESP" | json_dump fields)
get() { printf '%s\n' "$DUMP" | awk -F '\t' -v p="$1" '$1 == p { sub(/^[^\t]*\t/, ""); print; exit }'; }

case "$(get bootstrap.action)" in
start | remove) BOOT_ACTION=$(get bootstrap.action) ;;
*) BOOT_ACTION="" ;;
esac
if [ -z "$D" ]; then
	# Nowhere to cache the policy or decision set: PreToolUse follows the
	# built-in fail mode. The bootstrap starter still reports its skip.
	[ -z "$BOOT_ACTION" ] || sh "$SCRIPT_DIR/bootstrap.sh" "$BOOT_ACTION"
	exit 0
fi

REV=$(get decisions.revision)
OLD_REV=$(policy_get revision 2>/dev/null)
DEC_AT=$(policy_get decisions_at 2>/dev/null)
if [ "$(get policy.discovery)" = false ]; then
	rm -f "$D/decisions.tsv"
	REV="" DEC_AT=""
elif [ -n "$REV" ] && { [ "$REV" != "$OLD_REV" ] || [ ! -r "$D/decisions.tsv" ]; }; then
	_tmp="$D/decisions.tsv.tmp.$$"
	_code=$(curl -sS -m "${HTTP_TIMEOUT:-10}" -o "$_tmp" -w '%{http_code}' \
		-H "Authorization: Bearer $(device_token)" \
		-H 'Accept: text/tab-separated-values' \
		"$(opt_url)/api/v1/claude-org/devices/decisions" 2>/dev/null)
	if [ "$_code" = 200 ] && head -n 1 "$_tmp" | grep -q '^#preloop.decisions.v1'; then
		mv -f "$_tmp" "$D/decisions.tsv"
		DEC_AT=$(now_s)
	else
		rm -f "$_tmp"
		REV=$OLD_REV
	fi
else
	# Same revision: the cached set is confirmed current.
	[ -r "$D/decisions.tsv" ] && DEC_AT=$(now_s)
fi

printf '{"discovery":%s,"fail_mode":%s,"decision_max_age_s":%s,"unknown_policy":%s,"allow_opt_out":%s,"notice_pending":%s,"org_name":%s,"notice_mode":%s,"revision":%s,"decisions_at":%s,"bootstrap_action":%s,"bootstrap_mode":%s}\n' \
	"$(get policy.discovery | grep -x false || echo true)" \
	"$(json_str "$(get policy.fail_mode)")" \
	"$(get policy.decision_max_age_s | grep -x '[0-9][0-9]*' || echo 86400)" \
	"$(json_str "$(get policy.unknown_policy)")" \
	"$(get policy.allow_opt_out | grep -x false || echo true)" \
	"$(get policy.notice.pending | grep -x true || echo false)" \
	"$(json_str "$(get policy.notice.org_name)")" \
	"$(json_str "$(get policy.notice.mode)")" \
	"$(json_str "$REV")" "${DEC_AT:-null}" \
	"$(json_str "$(get bootstrap.action)")" "$(json_str "$(get bootstrap.mode)")" |
	write_atomic "$D/policy.json"

[ -z "$BOOT_ACTION" ] || sh "$SCRIPT_DIR/bootstrap.sh" "$BOOT_ACTION"
exit 0
