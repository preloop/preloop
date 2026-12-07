#!/bin/sh
# SessionStart: no network in the hook itself. Shows the organization notice
# once, then lists extensions and refreshes the decision cache in a detached
# child. Prints nothing else: plain stdout here becomes model context.
#
# Stateless mode (the plugin data directory is read-only): there is nowhere to
# keep a token or record that the notice was shown, so the hook claims,
# reports and fetches the decision set synchronously, within its timeout, and
# shows no notice.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib.sh"
configured || exit 0
cli_handoff session-start
exec </dev/null

# Every notice due goes into one systemMessage: the hook prints one document.
_out=""
if data_writable && [ "$(policy_get notice_pending 2>/dev/null)" = true ]; then
	_d=$(data_dir)
	_key="$(policy_get notice_mode):$(policy_get org_name)"
	if [ "$(cat "$_d/notice-shown" 2>/dev/null)" != "$_key" ]; then
		_org=$(policy_get org_name)
		_msg="Your organization ($_org) uses Preloop to inventory AI agents and their extensions on this device."
		case "$(policy_get notice_mode)" in
		auto) _msg="$_msg A small background service is being installed for your user account. Details and opt-out: $(opt_url)/docs/org-device" ;;
		esac
		_out=$_msg
		printf '%s' "$_key" >"$_d/notice-shown"
	fi
fi
# A claim that could not be sent (no `claude` to read the seat from) is said
# once per reason, so the person can tell their administrator.
if data_writable && [ -r "$(data_dir)/claim-failed" ]; then
	_d=$(data_dir)
	_why=$(cat "$_d/claim-failed")
	if [ "$(cat "$_d/claim-failed-shown" 2>/dev/null)" != "$_why" ]; then
		case "$_why" in
		claude_not_found) _detail="the Claude Code command (claude) was not found on PATH or in its usual install locations" ;;
		*) _detail="the signed-in Claude account could not be read (claude auth status)" ;;
		esac
		_fail="Preloop could not register this device for your organization: $_detail. Details: ~/.preloop/logs/org-bootstrap.jsonl"
		_out="${_out:+$_out }$_fail"
		printf '%s' "$_why" >"$_d/claim-failed-shown"
	fi
fi
[ -z "$_out" ] || printf '{"systemMessage":%s}\n' "$(json_str "$_out")"
if stateless; then
	sh "$SCRIPT_DIR/inventory.sh" session_start >/dev/null 2>&1
	exit 0
fi
detach sh "$SCRIPT_DIR/inventory.sh" session_start
exit 0
