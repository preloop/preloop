# Recorded contract fixtures

Responses the plugin consumes. The `server-*` files are copies of the
server's published contract (#2864, #2865); `tests/test_contract.py` checks
the plugin's requests and parsing against them. The smaller files are the
default responses of the fake server in `tests/fake_server.py`, written from
the same contract; `cli-manifest.json` follows #2867, which has no server
fixture yet. Refresh the copies when the server contract changes.

| File | Route |
|---|---|
| `claim.json` | `POST /api/v1/claude-org/devices/claim` (enrollment key) |
| `report.json` | `POST /api/v1/claude-org/devices/report` (device token) |
| `decisions.tsv` | `GET /api/v1/claude-org/devices/decisions`, `Accept: text/tab-separated-values` |
| `cli-manifest.json` | `GET /api/v1/claude-org/devices/cli-manifest` (sha256 and url are filled in per test) |
| `server-contract.json` | Copy of `backend/tests/fixtures/claude_org_plugin/contract.json` (#2864, #2865); the server's tests replay it against the live routes |
| `server-tool-inputs.json` | Copy of `backend/tests/fixtures/claude_org_plugin/tool_inputs.json`: tool inputs and the `(kinds, id)` that `extension_runtime_deny.call_target` gives |
