# MCP Code Mode transfer policy

Start with the [worker deployment and tool allowlists](mcp-code-worker.md).
Without `PRELOOP_CODE_POLICY`, all selected reads in an account form a
single trust domain. Operator lists replace account selections and include
any reviewed writes in that domain. Only include tools whose data may
flow to every other configured tool, to the reviewer and back to the model.
Writes still require concrete human approval. Keep separate trust domains
disabled until you have configured explicit rules and verified both plan
and interactive execution against your own staging servers.

## Configure an account

Set `PRELOOP_CODE_POLICY` to a JSON object keyed by account ID. The example
allows customer data to reach an internal report after approval. It blocks
external queries and messages after customer access. It also withholds the
final model response after customer access, even if the script returns only
a count. A withheld response does not undo approved writes.

```json
{
  "550e8400-e29b-41d4-a716-446655440000": {
    "max_calls": 8,
    "max_bytes": 65536,
    "routes": {
      "550e8400-e29b-41d4-a716-446655440001": {
        "get_customer": {"source": "crm", "destination": "internal"}
      },
      "550e8400-e29b-41d4-a716-446655440002": {
        "publish_report": {"source": "report", "destination": "internal"}
      },
      "550e8400-e29b-41d4-a716-446655440003": {
        "lookup": {"source": "public", "destination": "external"},
        "send_message": {"source": "public", "destination": "external"}
      }
    },
    "rules": {
      "input": {
        "logs": "allow", "errors": "allow", "review": "allow",
        "model": "allow", "internal": "allow", "external": "allow"
      },
      "crm": {
        "logs": "allow", "errors": "allow", "review": "allow",
        "model": "deny", "internal": "approve", "external": "deny"
      },
      "report": {
        "logs": "allow", "errors": "allow", "review": "allow",
        "model": "allow", "internal": "allow"
      },
      "public": {
        "logs": "allow", "errors": "allow", "model": "allow"
      }
    }
  }
}
```

Use immutable server IDs and original upstream names. Use `builtin` for
built-in reads. A route needs both its result source and its argument
destination. Use lowercase labels starting with a letter, up to 64 characters
including digits, underscores and hyphens. Reserve the five gateway labels
below. No policy rule adds a tool to an allowlist or grants access across
accounts. Scripts cannot assign labels.

- `input` represents the original script and always applies.
- `logs` and `errors` must allow every accumulated source including the
  pending call's result before dispatch. Keep logs free of sensitive
  payloads even when these rules allow operational metadata.
- `review` must permit the concrete arguments to reach the human reviewer.
- `model` controls the final JSON result.

Each source row maps destinations to actions. Every applicable row must
permit a transfer. An absent rule or `deny` blocks it. `approve` requires
the signed decision for that exact write. On a read, even another query to
the same internal destination in this example, `approve` blocks dispatch
because there is no read approval flow. The same restriction applies to
`model`, `logs`, `errors` and `review`. An `allow` rule preserves all
existing tool checks and write approvals.

The gateway adds each result source before sending the request. It keeps
that label even if the request fails. With an explicit transfer policy,
reads run serially so the gateway can charge the full response against the
byte budget before it admits the next operation.
Transformations, aggregation and discarding a result never remove a label.
This intentionally conservative approach can block independent transfers
within the same execution.

## Limits and diagnosis

Optional positive integer limits can lower the worker's existing ceilings.
`max_calls` counts outbound operations. `max_bytes` sums compact UTF-8 JSON
for arguments, normalized upstream responses and the final returned value.
Previews simulate the arguments of ordered calls without consuming budget.
Response sizes become known only after dispatch. A response can exceed
budget after an upstream change has already happened. Reconcile the execution
receipt before retrying. Usage counters are `policy_calls`, `policy_bytes`
and `policy_approvals` for approved write dispatches.

| Decision code | What to check |
| --- | --- |
| `policy_invalid` | Missing account, invalid configuration, duplicate keys or reserved labels |
| `policy_changed` | Configuration changed during execution |
| `route_unclassified` | Server ID and upstream name |
| `transfer_unknown` | Missing source-to-destination rule |
| `transfer_denied` | Explicit denial on an accumulated source |
| `approval_required` | Missing approval or destination without a review flow |
| `call_budget`, `byte_budget` | Cumulative execution limits |
| `invalid_payload` | Value cannot be encoded as finite UTF-8 JSON |

An empty variable fails closed. Unsetting it restores the single trust
domain, so remove incompatible tools first. Use the same settings on every
replica. A change to the account's effective policy visible to the running
process stops execution at its next check. The gateway uses an account-scoped
HMAC of the validated configuration. Formatting changes and edits to other
accounts in valid JSON leave this identifier unchanged. Malformed JSON or
duplicate keys invalidate the whole document. Machine-readable status checks
model permission without consuming budget. Deployment environment changes
usually require replacing processes.
Drain old replicas to prevent them from continuing under earlier rules.

## Protected responses

The machine receives `state: "withheld"` and control references when a
result cannot flow to the model. The same restriction applies to duplicate
requests and status checks. Counts, error details and child receipts can
reveal intermediate results. They stay hidden while the policy decision
is pending. Changing the account policy closes pending reviews and
suppresses earlier argument previews. Inspect outcomes as the authorized
human owner, especially if a write was already dispatched.
