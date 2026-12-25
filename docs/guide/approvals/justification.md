# Ask agents why

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Require or optionally request agents to explain *why* a tool is being called before approval.

---

## Overview

**Ask agents why** sets the account default. It starts at **Off**. **Optional** invites an explanation. **Required** rejects calls with a missing, blank or non-string reason.

Preloop advertises `justification` on MCP tools that can require approval, including tools selected through a tool set. A conditional rule can match only once the arguments arrive, so the setting applies to every call of that tool. Refresh the client’s tool list after changing this setting.

The parameter lets you do the following.

- **Require** agents to provide a reason before the tool can execute
- **Optionally** accept a reason if the agent provides one
- **Log** the justification in audit trails and approval requests

Reviewers see the agent's reasoning in the approval notification, making it easier to make informed decisions.

---

## Configuration

### Via Policy YAML

Set the `justification` field on a tool definition:

```yaml
version: "1.0"
metadata:
  name: justified-tools

tools:
  - name: "bash"
    source: mcp
    justification: required        # Agent MUST explain the call
    approval_route: "ops-review"

  - name: "create_issue"
    source: mcp
    justification: optional        # Agent MAY explain (logged if provided)
```

| Value | Behaviour |
|-------|-----------|
| `required` | Tool call is **rejected** if no justification is provided |
| `optional` | Justification is accepted and logged but not enforced |
| `"off"` | Disable the account prompt for this tool |
| *(omitted)* | Inherit the account default |

### Account default in the console

- **New** · Open **Rules** → **Write a rule**, choose the tool and select **Continue**. In **Decision**, choose **Hold for approval**. Look for **Ask agents why** below the route controls. You can also find it when creating or editing a route under **Inbox** → **Approval routes**.
- **Classic** · Open **Tools** → **MCP tools**, expand the server and tool, then choose **Add a rule**. In **Decision**, choose **Ask**. You can also open a route under **Audit** → **Approvals** → **Approval routes**.

**Ask agents why** applies to the whole account, not only to the rule or route you are editing. Choosing another value saves nothing yet: confirm it with **Change for the account**, or keep the old value. Once confirmed, cancelling the rule or route draft leaves that change in place. Viewing the default requires permission to view rules. Changing it requires permission to manage rules, even if you can already manage routes.

### Override one tool

- **New** · In **Tools**, open the server and choose **Actions and details** for the tool.
- **Classic** · In **Tools** → **MCP tools**, expand the server and then the tool.

Open **Tool settings** → **Justification settings**. Choose **Off**, **Optional** or **Required** to override the account default. Choose **Use account default** to remove the override and follow future account changes. Select **Save**. If the save fails, your selection stays in the dialog so you can **Retry**.

This menu requires tool management access and is unavailable for native tools, read-only rows and agent-specific rules.

---

## Reading a call

Compare the agent’s stated reason with the ordered requests and the original arguments. Inspection can be incomplete. Expand an embedded file to read its decoded contents. For long SQL, **formatted for reading** marks a display copy. **Raw text** shows the original input and **Copy original** always copies that input, including escapes. Changing the view has no effect on execution.

## How It Works

### 1. Parameter Injection

When a tool has justification configured, Preloop dynamically injects a `justification` parameter into the tool's schema. The agent sees it in the tool definition:

```json
{
  "name": "bash",
  "description": "Execute a shell command",
  "parameters": {
    "properties": {
      "command": {"type": "string"},
      "justification": {
        "type": "string",
        "description": "Provide your reasoning and context for why this tool is being called."
      }
    },
    "required": ["command", "justification"]
  }
}
```

### 2. Agent Provides Reasoning

The agent includes its reasoning in the tool call:

```json
{
  "tool": "bash",
  "arguments": {
    "command": "kubectl rollout restart deployment/api",
    "justification": "The API pods are returning 503 errors after the config change. Restarting to pick up the corrected config."
  }
}
```

### 3. Server-Side Enforcement

- **`required` mode:** If `justification` is missing or empty, the tool call is rejected with an error message.
- **`optional` mode:** The tool call proceeds regardless, but any provided justification is logged.

### 4. Approval Integration

When the tool also requires approval, the justification appears as `agent_reasoning` in:

- **Approval notifications** (email, Slack, mobile push)
- **Approval request detail page** in the web UI
- **Audit logs** for compliance review

---

## Justification in Approval Requests

The justification text flows through the system as follows:

1. Agent includes `justification` in tool arguments
2. Preloop strips it from arguments and stores it as `agent_reasoning`
3. Approval request is created with the reasoning attached
4. Reviewers see the reasoning in their notification:

!!! note "Truncation"
    `agent_reasoning` is truncated to **500 characters** in approval summaries. Coach agents toward one or two tight sentences, not an essay.

```
🔔 Approval Required: bash
Agent reasoning: "The API pods are returning 503 errors after the config change."
Arguments: {"command": "kubectl rollout restart deployment/api"}
[Approve] [Decline]
```

---

## Audit Trail

The justification is stored as `agent_reasoning` on the approval request, so it is visible wherever the request is: notifications, the request detail page, and webhook payloads.

**Audit > All events** lists every tool call with its arguments, reasoning and action. The same calls also appear in each runtime session's timeline. See [Review audit events](../audit-events.md).

---

## Best Practices

- **Use `required` for high-risk tools.** Tools like `bash`, `delete_issue`, or deployment commands benefit from mandatory explanations.
- **Use `optional` for audit-only.** When you want to encourage reasoning without blocking the agent.
- **Combine with async approvals.** Justification + [async approval](async-approvals.md) gives reviewers full context without blocking the agent.
- **Review justifications regularly.** They show you how agents reason about the tools you gate.

!!! tip "Native tool calls too"
    Justification-style reasoning also flows through [native tool approvals](ai-approvals.md#native-tool-approvals): agents like Claude Code and OpenClaw pass their reasoning along when a shell command or file edit is escalated for approval.
