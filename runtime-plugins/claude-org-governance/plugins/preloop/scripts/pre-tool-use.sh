#!/bin/sh
# PreToolUse (Skill, SlashCommand, Agent, Task, mcp__*) and UserPromptExpansion
# (typed slash commands). No network: the decision comes from the cached set.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib.sh"
configured || exit 0
expected_event=${1:-PreToolUse}
PRELOOP_PLUGIN_HOOK_EVENT="$expected_event" cli_handoff pre-tool-use
discovery_off && exit 0
# An attended `preloop agents onboard` already governs this device.
cli_hooks_present && exit 0

input=$(cat)
dump=$(printf '%s' "$input" | json_dump fields 2>/dev/null) || dump=""
field() { printf '%s\n' "$dump" | awk -F '\t' -v p="$1" '$1 == p { sub(/^[^\t]*\t/, ""); print; exit }'; }

event=$(field hook_event_name)
kinds="" id=""

deny() {
	_reason=${1:-"Blocked by your organization's Preloop policy."}
	if [ "$expected_event" = UserPromptExpansion ]; then
		printf '{"decision":"block","reason":%s}\n' "$(json_str "$_reason")"
	else
		printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":%s}}\n' \
			"$(json_str "$_reason")"
	fi
	exit 0
}

unchecked() {
	[ "$(fail_mode)" = closed ] &&
		deny "Preloop could not check this extension against your organization's policy."
	exit 0
}

# The hook registration supplies the event even when stdin cannot be read.
[ "$event" = "$expected_event" ] || unchecked

# trim_name removes surrounding whitespace from an extension ID.
trim_name() {
	printf '%s' "$1" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//'
}

# name_of value: the invoked skill or command as the server reads it:
# surrounding whitespace trimmed, leading slashes dropped, first word only.
name_of() {
	_n=$(trim_name "$1")
	_n=${_n#"${_n%%[!/]*}"}
	printf '%s' "${_n%%[[:space:]]*}"
}
case "$event" in
UserPromptExpansion)
	[ "$(field expansion_type)" = slash_command ] || exit 0
	id=$(name_of "$(field command_name)")
	kinds="skill command"
	;;
PreToolUse)
	tool=$(field tool_name)
	case "$tool" in
	Skill | SlashCommand)
		id=$(field tool_input.skill)
		[ -n "$id" ] || id=$(field tool_input.command)
		id=$(name_of "$id")
		kinds="skill command"
		;;
	Agent | Task)
		id=$(trim_name "$(field tool_input.subagent_type)")
		kinds="subagent"
		;;
	mcp__*)
		id=${tool#mcp__}
		id=${id%%__*}
		case "$id" in plugin_*) exit 0 ;; esac
		kinds="mcp_server"
		;;
	*) exit 0 ;;
	esac
	;;
esac

[ -n "$id" ] && [ -n "$kinds" ] || exit 0
cache_fresh || {
	kick_inventory </dev/null >/dev/null 2>&1
	unchecked
}

result=$(decision_lookup "$kinds" "$id")
decision=${result%%"$TAB"*}
reason=${result#*"$TAB"}
case "$decision" in
deny) deny "$reason" ;;
allow) exit 0 ;;
esac
[ "$(decisions_header truncated)" = 1 ] && unchecked
[ "$(decisions_header unknown)" = deny ] && deny "Not approved by your organization."
exit 0
