# Read-only repository context preview

The account owner can check a proposed set of GitHub App projects against
one saved primary. The preview reads local metadata only. It never grants
access, contacts a repository or model, changes a trigger, or saves sources
on a flow. Existing checkouts and pinned comparisons keep their own rules.

## Try a proposal

On a development instance, include the account UUID in the comma-separated
`PRELOOP_REPOSITORY_CONTEXT_PREVIEW_ACCOUNTS` setting. An empty or unset
value disables the API. Open a saved flow editor with
`?repository-context=preview` and expand **Read-only sources** below a
connected primary in **Advanced Git workspace**. The query parameter
reveals the form. The server independently checks the account, owner,
interactive session and flow access. Select **Check access** to see blockers.
Changing the primary clears the draft.

An owner signed into the console can also send this JSON request with the
same session. Replace the example flow and project IDs and the commit with
values from a synthetic setup.

```http
POST /api/v1/flows/00000000-0000-4000-8000-000000000001/repository-context/preview
Content-Type: application/json

{
  "primary_id": "00000000-0000-4000-8000-000000000002",
  "mode": "event",
  "sources": [
    {
      "project_id": "00000000-0000-4000-8000-000000000003",
      "alias": "core",
      "roots": ["include"],
      "required": [{"path": "include/api.h", "start": 1, "end": 12}],
      "kind": "gitlink",
      "path": "vendor/core",
      "commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    }
  ]
}
```

For manual analysis set `mode` to `manual` and include `primary_commit` with
a full SHA. For a fixed source, omit `path` and set `kind` to `fixed`. A
`sha1_file` pin requires a regular non-executable primary file containing
the exact approved lowercase commit followed by a single newline. A Git
commit says nothing about archive checksums, SDK builds or package resolution.

The response identifies the selected projects, proposed commits, saved model,
intended readers and limits. `objects_verified` is false. Every nonempty
proposal is blocked. Removing the account from the preview setting disables
the endpoint without affecting any existing grants. The preview has no
write endpoint and creates no state for a clone or rollback to inherit.

## Controller boundaries

The service in `preloop.services.repository_context` separates a proposal
from an owner policy and an execution binding. Only a trusted controller can
supply current reader-set digests, authorization, runtime controls and a
delivery acknowledgement. A review binds a same-repository event and
destination. Manual analysis binds the approving owner and fixed primary.
The GitHub adapter walks bounded trees and verifies selected text blobs in
memory under separate read leases. No checkout or dependency mount is needed.

The tool interface provides aliases, literal search, listings and line reads.
Only complete deliveries count toward a required range. Signed metadata
contains the binding digest, file manifest digests and delivered range digests.
It proves delivery, not comprehension. The original controller record and
current authorization are required for verification. A fresh execution cannot
reuse an old receipt.

## Why execution is unavailable

The hosted CLI discovers MCP tools and sends Responses requests through
the gateway. The gateway owns upstream subscription credentials. The
agent process still has access to its gateway configuration and can launch
commands. The JSON event filter forwards MCP results to the agent log,
and native session archives can retain the same bytes. Disabling writes
to a workspace does not prevent either copy.

Run the offline transport probe with the pinned CLI installed locally.

```sh
PRELOOP_DISABLE_TELEMETRY=true PYTHONPATH=backend \
  PRELOOP_TEST_CODEX_BIN="$(command -v codex)" \
  .venv/bin/pytest backend/tests/agents/test_repository_context_codex.py
```

The probe uses a temporary home, loopback MCP and a scripted Responses
server. It verifies primary inspection, four reads, schema capture and the
presence of a synthetic marker in native events and session history. No
subscription or live model is involved.

Before connecting the service to a launcher, enforce command and credential
separation, exclusive tool and network destinations, transcript suppression,
and a verified account route with normal metering. Establish current reader
sets for every output, persist approvals and receipts, and recheck them at
dispatch, renewal, publication and refinalization. Live acceptance must
verify model reasoning with and without the relevant source, actual pin
formats, revocation, publication and billing for each supported route.
