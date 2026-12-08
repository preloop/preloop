#!/bin/sh
# SessionStart: no network in the hook itself. Shows the organization notice
# once (interactive sessions only; see pending_notices), then lists extensions
# and refreshes the decision cache in a detached child. Prints nothing else: plain stdout here becomes model context.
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
# A headless run shows none and leaves them for an interactive session.
pending_notices
[ -z "$NOTICES" ] || printf '{"systemMessage":%s}\n' "$(json_str "$NOTICES")"
if stateless; then
	sh "$SCRIPT_DIR/inventory.sh" session_start >/dev/null 2>&1
	exit 0
fi
detach sh "$SCRIPT_DIR/inventory.sh" session_start
exit 0
