#!/bin/sh
# Background job: claim a device token if needed, list Claude Code extensions,
# post the report, refresh policy.json and decisions.tsv, start or remove the
# bootstrap when the server says so. Sends names, scopes and hashes only: no
# file content, hook command, environment value or home path leaves the device.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib.sh"
configured || exit 0
data_writable || exit 0
ensure_device || exit 0
D=$(data_dir)
TRIGGER=${1:-session_start}

# One run at a time per data directory.
mkdir "$D/inventory.lock" 2>/dev/null || {
	_age=$(($(now_s) - $(cat "$D/inventory.lock/at" 2>/dev/null || echo 0)))
	[ "$_age" -gt 300 ] || exit 0
}
now_s >"$D/inventory.lock/at"
trap 'rm -rf "$D/inventory.lock"' EXIT INT TERM

EXT=$(mktemp "${TMPDIR:-/tmp}/preloop-ext.XXXXXX") || exit 0
trap 'rm -rf "$D/inventory.lock" "$EXT"' EXIT INT TERM
COUNT=0

# add kind id scope project_ref version hash status
add() {
	[ "$COUNT" -lt 200 ] || return 0
	case "$2" in '' | *[[:cntrl:]]*) return 0 ;; esac
	[ "$(printf '%s' "$2" | wc -c)" -le 128 ] || return 0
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

# scan_config dir scope project_ref
scan_config() {
	_c=$1 _s=$2 _p=$3
	if [ -d "$_c/skills" ]; then
		for _e in "$_c/skills"/*; do
			[ -d "$_e" ] || continue
			_r=$(tree_hash "$_e" "$_c/skills")
			add skill "${_e##*/}" "$_s" "$_p" "" "${_r%%"$TAB"*}" "${_r#*"$TAB"}"
		done
	fi
	for _e in "$_c/commands"/*.md "$_c/commands"/*.MD; do
		[ -f "$_e" ] || [ -L "$_e" ] || continue
		_n=${_e##*/}
		_r=$(file_hash "$_e")
		add command "${_n%.*}" "$_s" "$_p" "" "${_r%%"$TAB"*}" "${_r#*"$TAB"}"
	done
	for _e in "$_c/agents"/*.md "$_c/agents"/*.MD; do
		[ -f "$_e" ] || continue
		_n=${_e##*/}
		_r=$(file_hash "$_e")
		add subagent "$(front_name "$_e" "${_n%.*}")" "$_s" "$_p" "" \
			"${_r%%"$TAB"*}" "${_r#*"$TAB"}"
	done
}

CFG=$(claude_config_dir)
scan_config "$CFG" user ""
if [ -n "${CLAUDE_PROJECT_DIR:-}" ] && [ -d "$CLAUDE_PROJECT_DIR/.claude" ]; then
	_abs=$(canon_dir "$CLAUDE_PROJECT_DIR")
	scan_config "$CLAUDE_PROJECT_DIR/.claude" project "$(project_ref "$_abs")"
fi

# Plugins: ids, versions and install paths from installed_plugins.json.
if [ -r "$CFG/plugins/installed_plugins.json" ]; then
	json_dump <"$CFG/plugins/installed_plugins.json" |
		awk -F '\t' '
		$1 ~ /^plugins\..+\.[0-9]+\.(installPath|installLocation|version)$/ {
			p = $1; sub(/^plugins\./, "", p)
			field = p; sub(/^.*\./, "", field)
			sub(/\.[^.]*$/, "", p); idx = p; sub(/^.*\./, "", idx); sub(/\.[0-9]+$/, "", p)
			k = p SUBSEP idx
			if (!(k in seen)) { seen[k] = 1; order[++n] = k }
			if (field == "version") ver[k] = $2; else if (path[k] == "") path[k] = $2
		}
		END {
			for (i = 1; i <= n; i++) {
				split(order[i], a, SUBSEP)
				if (a[2] != 0) continue
				print a[1] "\t" ver[order[i]] "\t" path[order[i]]
			}
		}' >"$EXT.plugins"
	while IFS="$TAB" read -r _id _ver _path; do
		_h="" _st=unreadable
		if [ -n "$_path" ] && [ -d "$_path" ]; then
			_mv=$(json_get version <"$_path/.claude-plugin/plugin.json" 2>/dev/null)
			[ -n "$_mv" ] && _ver=$_mv
			_r=$(tree_hash "$_path" "$_path")
			_h=${_r%%"$TAB"*} _st=${_r#*"$TAB"}
		fi
		add plugin "$_id" user "" "$_ver" "$_h" "$_st"
	done <"$EXT.plugins"
	rm -f "$EXT.plugins"
fi

CC_VERSION=""
command -v claude >/dev/null 2>&1 &&
	CC_VERSION=$(claude --version 2>/dev/null | awk '{print $1; exit}')

BOOT_STATE=$(cat "$D/bootstrap-state" 2>/dev/null)
BOOT_REASON=$(cat "$D/bootstrap-reason" 2>/dev/null)
BODY=$(printf '{"schema":"preloop.plugin-report.v1","session_id":%s,"rev":%s,"plugin_version":"%s","claude_code_version":%s,"trigger":"%s","kind_completeness":{"skill":"complete","command":"complete","subagent":"complete","plugin":"complete","hook":"failed","mcp_server":"failed"},"extensions":[%s],"bootstrap":{"state":"%s","reason":%s,"cli_version":null}}' \
	"$(json_str "${CLAUDE_CODE_SESSION_ID:-}")" "$(json_str "$(opt_rev)")" \
	"$PRELOOP_PLUGIN_VERSION" "$(json_str "$CC_VERSION")" "$TRIGGER" \
	"$(cat "$EXT")" "${BOOT_STATE:-none}" "$(json_str "$BOOT_REASON")")
# Tests read the exact body that left the device.
[ -n "${PRELOOP_PLUGIN_TEST_CAPTURE:-}" ] && printf '%s' "$BODY" >"$PRELOOP_PLUGIN_TEST_CAPTURE"

http POST /api/v1/claude-org/devices/report "$BODY"
RESP=$HTTP_BODY
[ "$HTTP_STATUS" = 200 ] || exit 0
DUMP=$(printf '%s' "$RESP" | json_dump)
get() { printf '%s\n' "$DUMP" | awk -F '\t' -v p="$1" '$1 == p { sub(/^[^\t]*\t/, ""); print; exit }'; }

REV=$(get decisions.revision)
OLD_REV=$(policy_get revision 2>/dev/null)
DEC_AT=$(policy_get decisions_at 2>/dev/null)
if [ "$(get policy.discovery)" = false ]; then
	rm -f "$D/decisions.tsv"
	REV="" DEC_AT=""
elif [ -n "$REV" ] && { [ "$REV" != "$OLD_REV" ] || [ ! -r "$D/decisions.tsv" ]; }; then
	_tmp="$D/decisions.tsv.tmp.$$"
	_code=$(curl -sS -m 10 -o "$_tmp" -w '%{http_code}' \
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

printf '{"discovery":%s,"fail_mode":%s,"decision_max_age_s":%s,"unknown_policy":%s,"allow_opt_out":%s,"notice_pending":%s,"org_name":%s,"notice_mode":%s,"notice_command":%s,"revision":%s,"decisions_at":%s,"bootstrap_action":%s,"bootstrap_mode":%s}\n' \
	"$(get policy.discovery | grep -x false || echo true)" \
	"$(json_str "$(get policy.fail_mode)")" \
	"$(get policy.decision_max_age_s | grep -x '[0-9][0-9]*' || echo 86400)" \
	"$(json_str "$(get policy.unknown_policy)")" \
	"$(get policy.allow_opt_out | grep -x false || echo true)" \
	"$(get policy.notice.pending | grep -x true || echo false)" \
	"$(json_str "$(get policy.notice.org_name)")" \
	"$(json_str "$(get policy.notice.mode)")" \
	"$(json_str "$(get policy.notice.command)")" \
	"$(json_str "$REV")" "${DEC_AT:-null}" \
	"$(json_str "$(get bootstrap.action)")" "$(json_str "$(get bootstrap.mode)")" |
	write_atomic "$D/policy.json"

case "$(get bootstrap.action)" in
start) sh "$SCRIPT_DIR/bootstrap.sh" start ;;
remove) sh "$SCRIPT_DIR/bootstrap.sh" remove ;;
esac
exit 0
