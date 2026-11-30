#!/usr/bin/env bash
# Exercise the Linux system policy path with a read-only mount and no network.
set -eu
export PRELOOP_DISABLE_TELEMETRY=true
cd "$(dirname "$0")/.."
rig=$(mktemp -d)
trap 'rm -rf "$rig"' EXIT
mkdir -p "$rig/profile/.claude"
cat > "$rig/profile/.claude/settings.json" <<'JSON'
{"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"preloop agents permission-hook --source claude_code"}]}]}}
JSON
cat > "$rig/profile/.claude.json" <<'JSON'
{"mcpServers":{"preloop":{"type":"http","url":"https://example.com/mcp/v1"},"example":{"command":"example"}}}
JSON
fixture="$PWD/internal/cmd/testdata/claude-org-policy"
image=${RIG_IMAGE:-alpine:3.22}
arch=$(docker image inspect "$image" --format '{{.Architecture}}')
CGO_ENABLED=0 GOOS=linux GOARCH="$arch" go build -o "$rig/preloop" ./cmd/preloop
run_inventory() {
  docker run --rm --network none --read-only \
  --env PRELOOP_DISABLE_TELEMETRY --env HOME=/profile \
  --volume "$rig/profile:/profile:ro" \
  --volume "$rig/preloop:/bin/preloop:ro" \
  --volume "$fixture/$1:/etc/claude-code/managed-settings.json:ro" \
  --volume "$fixture/managed-settings.d:/etc/claude-code/managed-settings.d:ro" \
  --entrypoint /bin/preloop "$image" agents discover --inventory
}
run_inventory managed-settings.json > "$rig/result.json"
run_inventory plugin-only.json > "$rig/plugin-only-result.json"
python3 - "$rig/result.json" "$rig/plugin-only-result.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as report:
    apps = json.load(report)["apps"]
app = next(app for app in apps if app["app_id"] == "claude-code")
policy = app["claude_org_policy"]
assert policy["fetched"] is False
assert policy["cached_keys"] == []
assert policy["blocks"] == ["allowManagedHooksOnly", "allowManagedMcpServersOnly"]
extensions = app["extensions"]
hooks = [ext for ext in extensions if ext["kind"] == "hook"]
servers = {ext["id"]: ext for ext in extensions if ext["kind"] == "mcp_server"}
assert len(hooks) == 1 and hooks[0]["load_state"] == "installed_but_not_loaded"
assert servers["preloop"]["load_state"] == "installed_but_not_loaded"
assert "load_state" not in servers["example"]
with open(sys.argv[2], encoding="utf-8") as report:
    locked = next(a for a in json.load(report)["apps"] if a["app_id"] == "claude-code")
assert set(locked["claude_org_policy"]["blocks"]) == {
    "allowManagedHooksOnly", "disableAllHooks", "strictPluginOnlyCustomization.hooks",
    "strictPluginOnlyCustomization.mcp", "deniedMcpServers",
}
for ext in locked["extensions"]:
    if ext["kind"] in ("hook", "mcp_server"):
        assert ext["load_state"] == "installed_but_not_loaded"
print("Plugin-only restrictions excluded both local servers; the URL deny matched Preloop.")
print("Mounted policy excluded the user approval hook and Preloop MCP server.")
print("The allowlisted MCP server was preserved. No remote cache was reported.")
PY
