#!/bin/sh
# ConfigChange: re-inventory in the background, at most once per 60 s. Never
# blocks the reload.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib.sh"
configured || exit 0
cli_handoff config-change
exec </dev/null
data_writable || exit 0
_stamp="$(data_dir)/config-change.at"
_last=$(cat "$_stamp" 2>/dev/null)
case "$_last" in '' | *[!0-9]*) _last=0 ;; esac
[ $(($(now_s) - _last)) -ge 60 ] || exit 0
now_s >"$_stamp"
detach sh "$SCRIPT_DIR/inventory.sh" config_change
exit 0
