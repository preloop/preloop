# Subject-Scoped Governance

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Preloop does not evaluate every request against account defaults alone. **Subject-scoped governance** applies the right tool rules, model limits, and budgets to the concrete subject making the call, usually an API key or an enrolled managed agent.

---

## Scope Resolution Order

When Preloop evaluates a tool listing, policy decision, or gateway budget check, it walks this chain:

1. **Active API key**: narrowest token-scoped overrides when present
2. **Flow**: the per-flow override, only for traffic from an execution of that flow
3. **Linked managed agent**: per-agent tool visibility, access rules, and allowed models
4. **Account defaults**: broad fallback for the organization

The same subject context flows through MCP tool listing, approval evaluation, and model gateway preflight checks so one runtime token sees only the intended tools and models.

---

## What Can Be Scoped

Subject-scoped configuration can carry:

- **allowed_models**: restrict which AI models a runtime may call through the gateway
- **denied_models**: block models, also for an agent without a list
- **follow_new_releases**: whether listed releases also allow newer ones of the same family
- **tool access rules**: ordered allow / deny / approval rules beyond account defaults
- **tool_enabled_overrides**: hide or expose specific tools for one enrolled agent
- **budget metadata**: per-subject spend limits where configured

---

## New model releases and blocked models

An agent that may use one release of a model family may also use newer ones.
An agent allowed `openai/gpt-6.1-sol` can use `gpt-6.2-sol` on the day it
appears, but not `gpt-6-sol`, `gpt-6.2-luna` or `gpt-6.2-sol-preview`. The rule
runs on every request and never rewrites the stored list.

- **Providers.** Anthropic (`claude-<family>-<version>`), OpenAI and Codex
  (`gpt-<version>-<name>`, `o<version>`) and Google
  (`gemini-<version>-<name>`). Every other id matches exactly. Snapshot dates
  and `[1m]` are builds of the same release.
- **Previews** never arrive on their own. List one by name to allow it.
- **One exact model.** Enter its AI model ID instead of its alias.
- **Agents without a list** use their configured models. On a Claude or ChatGPT
  subscription they may also use anything that subscription serves.

`follow_new_releases` is on for agents by default. Set it to `false` on one
agent, or in the account defaults for every agent that has no value of its own.
The agent then keeps exactly the models it has. API keys, flows and gateway
subjects follow only when you set it to `true` on them. A list on one of those
still limits an agent that follows.

`denied_models` blocks a release and also holds back later ones. Blocking
`openai/gpt-6.2-sol` keeps the agent on 6.1 when 6.3 appears. To move on, add
the newer release to `allowed_models` or remove the block.

```bash
curl -X PUT https://preloop.example.com/api/v1/agents/$AGENT_ID/governance \
  -H "Authorization: Bearer $PRELOOP_TOKEN" -H "Content-Type: application/json" \
  -d '{"allowed_models": ["openai/gpt-6.1-sol"],
       "denied_models": ["openai/gpt-6.2-sol"],
       "follow_new_releases": true}'
```

This call replaces the agent's other governance settings, so start from the
`config` that `GET` returns. The response shows the switch after inheritance as
`follow_new_releases_effective`, and `model_access` with one row per model:
`listed`, `pinned`, `newer_release` (with the entry that admitted it),
`configured` or `blocked`. `PUT /api/v1/account/governance-defaults` sets the
account default.

These rules limit what the agent asks for. Automatic session summaries are
Preloop's own calls: they use the [summary
model](runtime-sessions.md#session-summaries) of the account, its default model
unless someone chose another, even when the agent may not use it. Budgets still
apply to them.

A refused request names the reason and the models that work now, and is
recorded with the scope that refused it. The audit log also records the first
use of a followed release and every change to these three settings.

---

## Overriding policies per flow

Flows are governed by the account policy by default. To govern one flow
differently, open the flow in the console and use its **Governance** card (on
the flow page and below the edit form), or call
`PUT /api/v1/account/governance/flows/{flow_id}` with the same config shape as
an agent override. `GET` returns the override plus the account defaults it
inherits; `DELETE` (the card's **Reset to account defaults** button) removes
the override. Reading needs `view_flows`; writing needs `edit_flows`.

Every execution of the flow runs with a short-lived credential that names the
flow, so these settings apply to that execution's traffic:

| Setting | Enforced at |
| --- | --- |
| `allowed_models` | model gateway preflight (request denied with 403) |
| `tool_rules` | MCP tool calls and native tool permission checks |
| `tool_enabled_overrides` | MCP tool listing and calls |
| `native_tool_approvals` | native tool permission checks (flow, then agent, then account default) |
| `approval_route_id` | route used for native tool approvals |

`tool_enabled_overrides` also apply to the tools in a request to the model
gateway: a tool that is turned off is taken out before the request is sent. If
Preloop cannot read the settings, it answers 503 `tool_settings_unavailable`
and sends nothing. Clients retry this. A request without tools is not affected.

A flow that runs as a managed agent (an employee flow) uses the flow override
first and the agent's settings for anything the flow leaves unset. There is no
agent-type default in between: flow override, then managed agent if any, then
account defaults. Per-flow spend caps stay in the flow's budget settings; the
`model_budgets` field is stored with the override but, as for agents, is not
enforced by the gateway.

Note that the account default for native tool approvals now also applies to
flow executions that have no override, not only to managed agents.

### Allowed MCP Tools versus governance

The two settings answer different questions:

- **Allowed MCP Tools** on the flow decide which tools the flow's agent can
  see at all. A tool outside the list is never offered.
- The **governance override** decides how calls to the tools it can see are
  governed: allowed, denied, or sent for approval.

Example: a triage flow lists `search_issues` and `update_issue` in Allowed
MCP Tools, so the agent cannot even see `delete_issue`. The account policy
allows `update_issue` without approval. For this flow you add a governance
override with a `require_approval` rule on `update_issue`: the agent can still
call it, but each call now waits for a human, while every other flow keeps the
account behaviour.

### Restricting a tool by its arguments

Allowed MCP Tools work per tool name. To allow a tool only for some argument
values, for example `create_issue` only in one repository, add ordered rules
with conditions to the flow's governance override. Rules run top to bottom and
the first match decides:

```json
{
  "tool_rules": {
    "create_issue": [
      {"action": "allow", "condition_type": "simple",
       "condition_expression": "args.project == 'example-org/app'"},
      {"action": "deny"}
    ]
  }
}
```

The final rule has no condition, so it matches every other call. Keep it:
once a flow has any rule for a tool, a call that matches none of them is
allowed, and the account rules for that tool are not consulted. Simple
conditions support `==`, `!=`, numeric comparisons, `.contains('...')` and
`.matches('regex')`; use `condition_type: "cel"` for combined conditions such
as `args.project == 'example-org/app' && args.priority != 'critical'`.
The same rules can be set on an API key or a managed agent.

---

## Primary Use Case

Grant a broad account-level tool catalog for human operators and automation flows, then enroll a desktop OpenClaw or Hermes runtime with a tighter subset of tools and models. The enrolled agent keeps its own audit trail and spend attribution without sharing one oversized API key across every machine.

Managed onboarding creates the managed-agent record, runtime credential, and local config rewrite; subject-scoped rules refine what that specific runtime may do afterward.

---

## Related

- [Safety Layer & Access Rules](safety-layer.md)
- [AI Model Gateway](model-gateway.md)
- [Runtime Sessions](runtime-sessions.md)
- [OpenClaw integration](../integrations/openclaw.md)
