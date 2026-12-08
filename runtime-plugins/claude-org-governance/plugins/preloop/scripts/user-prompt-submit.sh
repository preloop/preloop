#!/bin/sh
# UserPromptSubmit: shows a one-time notice that came due after SessionStart
# (the policy arrives from the background report). Local files only, no
# network; prints nothing else, since plain stdout here becomes model context.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib.sh"
configured || exit 0
exec </dev/null
pending_notices
[ -z "$NOTICES" ] || printf '{"systemMessage":%s}\n' "$(json_str "$NOTICES")"
exit 0
