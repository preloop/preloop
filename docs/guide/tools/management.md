# Manage policy over remote MCP

A policy assistant can investigate calls, test rules and submit a diff for review.
A person with permission to manage rules applies or declines the change in
the console. No CLI is required.

## Set up a dedicated policy assistant

1. In **Tools**, enable only the management tools you need. Each starts off
   and has its own switch. The usual approval routes and tool rules
   still apply to each call.
2. Create a [tool set](tool-sets.md) named **Policy assistant**, with slug
   `policy-assistant`. Turn off **Include built-in tools** and add the selected
   tools individually. For an investigation-only assistant, leave out
   `propose_policy_change` and `update_connection_note`.
3. Bind a dedicated administrator-owned MCP key or connected sign-in client to
   the set. Use the remote endpoint
   `https://example.com/mcp/v1/sets/policy-assistant`, replacing the origin with
   your instance. **Bind the credential** so the limit follows it at the account
   endpoint too. Keep console sessions and unrestricted administration keys out
   of the assistant. Management reads cover the account, including tools outside
   the set. Restrict who can use this credential.

## Choose a tool

| Tool | Input and result |
| --- | --- |
| `search_audit_log` | Pass `filters` with optional ISO timestamps `start` and `end`, `tool`, `decision`, `matched_rule`, `caller`, `offset` and `limit` (1–200). Matches exact stored values before paging. Arguments follow console audit redaction. |
| `export_policy` | No arguments. Returns current policy YAML with credentials redacted. |
| `simulate_policy` | No draft compares recorded decisions with current policy. Supply `yaml`, `operations` or your `proposal_id` to compare current and proposed decisions. Set `limit` to 1–100, default 50. |
| `propose_policy_change` | Supply either complete `yaml` or ordered `operations`. Returns `id`, the diff, checks, simulation, risk summary, expiry and `console_url`. It never applies a change. |
| `get_policy_proposal` | Pass `proposal_id` to read one of your proposals and its status. |
| `list_policy_proposals` | Your proposals, newest first. Optional `offset` and `limit` (1–100). Includes your console requests and proposals made with the current credential. |
| `get_connection_note` | No arguments. Reads the [note for agents](external-mcp.md#write-a-note-for-agents) and its character limit. Requires `view_tools`. |
| `update_connection_note` | Supply the full `note` and a short `reason`. Requires `manage_tools` and a tool manager's approval for each change, even on Allow. |

For example, find approval decisions for a tool and an exact stored rule
description. A decision and the eventual outcome can be separate events.
Use their correlation ID to follow a call through approval.

```json
{
  "filters": {
    "tool": "update_record",
    "decision": "require_approval",
    "matched_rule": "Large updates",
    "start": "2026-01-01T00:00:00Z",
    "end": "2026-01-08T00:00:00Z"
  }
}
```

## Draft and simulate

Start from an export or send operations like these to `simulate_policy`. Replace
the names with tools, sets and routes in your account.

```json
{
  "operations": [
    {
      "op": "add",
      "server": "Records",
      "tool": "update_record",
      "rule": {"expression": "args.count > 10", "action": "require_approval"}
    },
    {
      "op": "add",
      "tool_set": "reports",
      "server": "Records",
      "tool": "update_record",
      "rule": {"decision": "deny"}
    },
    {"op": "set_default", "defaults": {"unknown_tools": "deny"}}
  ]
}
```

- Omit `server` for a built-in. Use the exposed name for a tool condition.
  A server without a tool expands to **all currently discovered callable tools**
  on that server. Every target must pass the schema checks.
- `add` appends unless you supply a zero-based `index`. For `replace` and
  `remove`, use the index in the current ordered conditions. Omit `rule` for
  removal. Conditions use the [policy YAML fields](../concepts/policy-as-code.md).
- Set rules use the set slug and exact upstream name, without an index.
  Actions and decisions are `allow`, `require_approval` or `deny`.
- Full YAML follows normal apply semantics. Omitted tools stay configured.
  To clear a tool’s conditions, include that tool with `conditions: []`.
  Keep credentials out of proposals.

Replay samples the last seven days. It uses the Policies YAML evaluator and
returns event IDs, tool names, before and after decisions, and skipped counts.
It makes no upstream tool calls. Missing arguments, redactions, ambiguous routes
and unavailable evaluation context can prevent comparisons. A sample cannot
predict future calls or reconstruct every historical identity, grant or set
assignment. Review the diff even when the sample shows no changes.

## Withdraw a pending proposal

In either console, open **Rules**, expand your pending proposal and select
**Withdraw**. Confirm to remove it from review. Active rules stay unchanged.
Preloop records the withdrawal and notifies reviewers through the configured
channels. A reviewer who follows the original link sees the withdrawn status.

Members can use `list_policy_proposals` and `get_policy_proposal` when enabled
to check their own requests, including withdrawn ones. The summary identifies
the affected targets without exposing replay data. Withdrawal requires a
signed-in console session.

## Review and decide

Send the same draft to `propose_policy_change`. Open the returned link or find
**Rule change** under **Approvals** or **Rules**. Review the current and
proposed values, schema checks, available examples and replay summary.
**May loosen access** flags weaker actions, removals and changed conditions,
including changes whose effect cannot be proven from the sample.

Preloop asks eligible reviewers other than the proposer through their
[approval notification channels](../approvals/notifications.md#per-user-preferences).
If the proposal says **No reviewer was notified**, share the review link with
a reviewer directly. The management tools return `reviewer_notified` as
`false` when no delivery succeeded, `true` after a channel accepts the notice,
or `null` while delivery is unconfirmed or for older proposals.

Approval email and chat links lead back to the console. Only an interactive
session with policy edit permission can apply or decline. Applying tool set
changes also requires account management permission. Route changes require
permission to manage approval routes. If you lack either permission, the
proposal stays pending for another reviewer. If an update is in progress,
wait for it to finish and try again.

Normal approval votes, batch actions and chat responses cannot decide a
proposal. Proposals expire after 24 hours. If policy changed in the meantime,
request a new diff against a fresh export. The audit trail identifies the
proposer and reviewer.
