#!/usr/bin/env sh
# Offline checks of the installer's post-install discovery and prompt paths.
set -eu
export PRELOOP_DISABLE_TELEMETRY=true
# This suite also runs from developers' terminals. Give its child installers
# the same absence of a controlling terminal that an unattended install sees.
if ( : < /dev/tty ) 2>/dev/null; then
  exec python3 -c 'import subprocess, sys; sys.exit(subprocess.call(["sh", sys.argv[1]], stdin=subprocess.DEVNULL, start_new_session=True))' "$0"
fi
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
TEST_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEST_ROOT"' EXIT INT TERM
mkdir -p "$TEST_ROOT/home/.cursor" "$TEST_ROOT/bin"
printf '%s\n' '{"mcpServers":{}}' > "$TEST_ROOT/home/.cursor/mcp.json"
export HOME="$TEST_ROOT/home"
export PRELOOP_TEST_LOG="$TEST_ROOT/calls"
export PRELOOP_TEST_HOME="$HOME"
cat > "$TEST_ROOT/bin/preloop" <<'CLI'
#!/usr/bin/env sh
printf '%s\n' "$*" >> "$PRELOOP_TEST_LOG"
case "$*" in
  'agents discover --no-onboard-prompt') echo 'Found 1 AI agent(s):' ;;
  'auth status') [ -z "${TEST_SIGNED_OUT:-}" ] || exit 1; printf 'Authenticated\n  User: Jane Doe\n' ;;
  *) echo changed > "$PRELOOP_TEST_HOME/unexpected-mutation" ;;
esac
CLI
chmod +x "$TEST_ROOT/bin/preloop"
# Exercise the real post-install block, after the authorized binary install.
# Its only external command is the fixture CLI, which marks any mutation.
awk '/^# Step 1: discover/ { printing=1 } printing { print }' "$SCRIPT_DIR/install-cli.sh" > "$TEST_ROOT/post-install.sh"
awk '/^preloop_confirm_set\(\)/ { printing=1 } printing { print } printing && /^}/ { exit }' "$SCRIPT_DIR/install-cli.sh" > "$TEST_ROOT/helpers.sh"
awk '/^prompt_default_yes\(\)/ { printing=1 } printing { print } printing && /^}/ { exit }' "$SCRIPT_DIR/install-cli.sh" >> "$TEST_ROOT/helpers.sh"
cat > "$TEST_ROOT/run.sh" <<'RUN'
set -eu
. "$1/helpers.sh"
PRELOOP_BIN="$1/bin/preloop"
. "$1/post-install.sh"
RUN
cp -R "$HOME" "$TEST_ROOT/before"
unset PRELOOP_CONFIRM PRELOOP_URL
for mode in closed null pipe script-pipe; do
  : > "$PRELOOP_TEST_LOG"
  case "$mode" in
    closed) sh "$TEST_ROOT/run.sh" "$TEST_ROOT" <&- > "$TEST_ROOT/output" ;;
    null) sh "$TEST_ROOT/run.sh" "$TEST_ROOT" < /dev/null > "$TEST_ROOT/output" ;;
    pipe) printf 'y\ny\ny\n' | sh "$TEST_ROOT/run.sh" "$TEST_ROOT" > "$TEST_ROOT/output" ;;
    script-pipe) cat "$TEST_ROOT/run.sh" | sh -s -- "$TEST_ROOT" > "$TEST_ROOT/output" ;;
  esac
  grep -q 'Onboarding skipped' "$TEST_ROOT/output"
  [ "$(cat "$PRELOOP_TEST_LOG")" = 'agents discover --no-onboard-prompt' ]
  diff -r "$TEST_ROOT/before" "$HOME"
  echo "PASS post-install $mode leaves fixture home unchanged"
done
for mode in closed pipe; do
  if [ "$mode" = closed ]; then
    answer="$(sh -c '. "$1/helpers.sh"; prompt_default_yes "Apply?"' sh "$TEST_ROOT" <&-)"
  else
    answer="$(printf 'y\n' | sh -c '. "$1/helpers.sh"; prompt_default_yes "Apply?"' sh "$TEST_ROOT")"
  fi
  [ "$answer" = n ]
  echo "PASS default-yes prompt rejects $mode stdin"
done
# A build can inherit a terminal as stdin without owning a controlling tty.
python3 - "$TEST_ROOT" <<'PYTEST'
import os
import pty
import subprocess
import sys

root = sys.argv[1]
master, slave = pty.openpty()
try:
    result = subprocess.run(
        # A non-session-leader shell cannot acquire the inherited terminal
        # on startup (some sh implementations reopen stdin).
        [sys.executable, "-c", "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))",
         "sh", root + "/run.sh", root], stdin=slave, capture_output=True,
        start_new_session=True, timeout=10, check=True, text=True,
        env={**os.environ, "TEST_SIGNED_OUT": "1"},
    )
finally:
    os.close(slave)
    os.close(master)
assert "Onboarding skipped" in result.stdout, result.stdout
assert not result.stderr, result.stderr
PYTEST
# An installer served for a self-hosted instance seeds login before returning.
# The served origin is stamped near the top of the script, above this block.
{ printf '%s\n' "installer_instance_url='https://example.com:8443'"; cat "$TEST_ROOT/post-install.sh"; } > "$TEST_ROOT/served.sh"
mv "$TEST_ROOT/served.sh" "$TEST_ROOT/post-install.sh"
sh "$TEST_ROOT/run.sh" "$TEST_ROOT" < /dev/null > "$TEST_ROOT/output"
grep -Fxq "api_url: 'https://example.com:8443'" "$HOME/.preloop/config.yaml"
grep -Fxq '  preloop login' "$TEST_ROOT/output"
grep -Fxq '  preloop agents onboard' "$TEST_ROOT/output"
PRELOOP_URL='https://other.example.com' sh "$TEST_ROOT/run.sh" "$TEST_ROOT" < /dev/null > "$TEST_ROOT/output"
grep -Fxq "api_url: 'https://example.com:8443'" "$HOME/.preloop/config.yaml"
# An explicit opt-in still reaches the mutating command without /dev/tty.
: > "$PRELOOP_TEST_LOG"
PRELOOP_CONFIRM=1 PRELOOP_ONBOARD_AGENT='Claude Code' PRELOOP_URL=https://example.com:8443 sh "$TEST_ROOT/run.sh" "$TEST_ROOT" <&- > "$TEST_ROOT/output"
grep -q '^agents onboard -- Claude Code$' "$PRELOOP_TEST_LOG"
[ -f "$HOME/unexpected-mutation" ]
echo 'PASS PRELOOP_CONFIRM explicitly enables unattended onboarding'
