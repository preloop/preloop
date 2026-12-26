# Policy Generation

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Generate Preloop policy YAML using AI from natural-language descriptions or historical audit-log patterns.

---

## Overview

Instead of writing policy YAML by hand, you can describe what you want in plain English and let an AI model generate a valid policy for you. You can also generate policies based on your actual tool usage patterns from audit logs.

!!! info "Requirements"
    At least one AI model must be configured in your Preloop account (**Models > Add model**).

---

## CLI Usage

### Generate from a Prompt

```bash
preloop policy generate "require approval for any payment over $500"
```

Or read the prompt from a file:

```bash
preloop policy generate --file prompt.txt
```

### Generate from Audit Logs

Analyse your historical tool-call patterns:

```bash
preloop policy generate --from-audit-logs
```

With a date range:

```bash
preloop policy generate --from-audit-logs \
  --start-date 2026-01-01 --end-date 2026-02-01
```

### Write to File

```bash
preloop policy generate "deny all destructive tools" -o policy.yaml
```

Then apply it:

```bash
preloop policy apply policy.yaml
```

### Flags

| Flag | Description |
|------|-------------|
| `-o, --output` | Write output to a file instead of stdout |
| `-f, --file` | Read prompt from a file |
| `--from-audit-logs` | Generate from audit-log patterns |
| `--start-date` | Filter audit logs after this date (ISO format) |
| `--end-date` | Filter audit logs before this date |
| `--no-context` | Don't include current account config as LLM context |

### Starter Policy for an MCP Server

Generate a policy scoped to a single MCP server and its discovered tools, preferring approvals for mutating or high-impact tools:

```bash
preloop agents starter-policy github
```

Write to a file, or apply directly:

```bash
preloop agents starter-policy github -o github-policy.yaml
preloop agents starter-policy github --apply           # preview, confirm, apply
preloop agents starter-policy github --apply --yes     # skip the confirmation
preloop agents starter-policy github --apply --dry-run # validate only
```

| Flag | Description |
|------|-------------|
| `-o, --output` | Write generated policy YAML to a file |
| `--apply` | Apply the generated policy immediately |
| `--dry-run` | With `--apply`, validate without applying changes |
| `--yes` | Skip the apply confirmation prompt |
| `--no-context` | Don't include current account config as LLM context |

---

## Web UI Usage

### Write a rule for a tool

1. Expand the tool in **Tools** and choose **Add a rule** in its decision ladder.
   You can also start from **Policies → Add rule** and select the tool.
2. For one MCP tool, choose **Describe in words**, describe the decision and
   select **Draft and check**. Review the examples under **Checked against**
   and inspect the generated YAML. You can revise the description and try again.
3. To write the condition yourself, use **Conditions** or **Expression**.
   Choose **Every call** only if you intend to cover all calls to this tool.
4. Choose the decision and, for approval, the route. Select **Check rule**
   to review the result. Use the breadcrumbs to revise an earlier step.
5. Choose **Save rule** to return to the page where you started.

### Describe rules for an executor

Open the executor in **Tools**, start a new rule for that tool and choose
**Describe rules for this tool**. This creates a draft for all callers.
Unsaved edits in the single-rule form are excluded. Review the examples,
the approval route and **Exact rule and YAML** before saving the complete draft.

For example, try “Let agents list zones without asking. Deny deletes, ask for
approval for other changes and anything unclear.” On the Cloudflare profile,
a GET to `/zones` can run. A script that also updates a zone waits as a unit.
A detected DELETE is blocked. An unresolved method still goes to approval,
so an approver must check for possible deletes before releasing the call.

![Cloudflare draft showing a read, mixed script, delete, unknown method and second path](../../assets/screenshots/guide/describe-executor.png)

| Tool | Example request |
| --- | --- |
| JavaScript with fetch inspection enabled | Allow GET requests only. Require approval for all other or unknown methods. |
| PostgreSQL | Allow read-only SQL. Ask for writes and functions that are not known to be safe. |
| PostHog command executor | Allow tool discovery only. Require approval for all other commands. |
| Composio multi-execute | Allow only batches where every action is SLACK_SEND_MESSAGE to channel C_SUPPORT. Require approval for everything else. |

Use the actual Slack channel ID. The batch rule checks a nonempty list,
every tool slug and every channel. PostHog discovery matches the exact
`tools` command. These choices depend on the upstream endpoint and schema.
Generic JavaScript requires explicit [fetch inspection](code-call-inspection.md).
SQL uses [strict read inspection](sql-inspection.md).

Preloop evaluates sample inputs against the ordered tool rules without calling
the provider. A conflict with an earlier rule can prevent a suggestion.
After saving, [test as a caller](code-call-inspection.md#test-as-a-caller)
on JavaScript tools to check the selected identity and tool sets.

### Describe a policy change

1. Open **Rules** and click **Describe a change**.
2. Choose **From Description** or **From Audit Logs**.
3. Say what should happen, for example "any refunds on stripe should require
   human approval", or pick an optional start and end date
4. Click **Suggest a rule**
5. Read **What this will do**: each change in one sentence, such as
   "Changes: refunds up to 50.00 no longer need approval.", and
   **Checked against**: what example calls (for Stripe: refunds of $5.00,
   $50.00 and $80.00, a live-mode write, a live-mode refund, a payout, a
   subscription cancellation and a read) would do under the proposed rules,
   evaluated before the preview is shown. The calls the request is about
   are listed first. "Everything else: unchanged." appears only when a
   comparison with the current rules confirmed it. When the rule asks for
   approval, one line says where requests go ("Approvals go to Default
   Approval Route: the console and email.") with **Add Slack** when the
   route does not post to Slack. The exact rule and the YAML are under
   **Exact rule and YAML** (**Download** saves the file)
6. Check the target, scope and action. An approval route with no conditions
   asks for approval on every call to that tool. Confirm unrestricted scope
   only if you intend it. Otherwise revise the prompt and generate a new draft.
7. Click **Save**. The rule applies to the next call, and the confirmation
   repeats where approvals go

For a request such as "Allow read-only tools on Demo MCP, require approval
for anything that changes data", Preloop uses the server's read-only preset
when the server supplies read-only hints. Only tools explicitly marked
read-only can run without approval. Destructive tools and tools with missing
hints require approval. On servers without read-only hints, Preloop checks
destructive hints and tool names. Write verbs take priority over read verbs,
and unknown tools require approval. For a read/write split, supported script
and SQL executors use inspection rules. Unrecognized executor formats need
approval even if the server advertises the tool as read-only.

For simple requests that name tools, such as "Allow pay and send_money on
Demo MCP", Preloop checks each decision against the preview without another
model call. A notice above the preview lists differences, missing tools and
decisions omitted from the summary. Choose **Apply requested decisions** to
revise the affected tools for every call, or **Keep draft**. A tool missing
from the server cannot be added this way. Review any write warnings and
confirm the scope before saving.

Review the tool list before saving. It includes every tool on each targeted
server, with the configured server name and any tool prefix. **Disabled**
tools stay disabled. The decision shown applies when you enable them.
**Name conflict** marks tools hidden by another server with the same tool name.
**No matching rule** means the draft leaves that tool without an explicit
rule. **May change data** flags an allow when the server reports a write or
the name contains a write verb, even when the server labels the tool read-only.
Conditions can further limit which calls match. Newly discovered tools need
a fresh review.

While the model works the box shows its steps ("Reading Stripe's tools and
current rules", "Writing the rule", "Checking it against example calls");
**Cancel** stops the request.

When the rules already do what was asked, the box says "This is already the
case" with the existing rule in plain words and offers nothing to save.

If the model names a server, tool or argument your account does not have,
nothing is offered to save: the box lists what was not understood.

---

### Suggested rules when a server is added

After an MCP server is added and its tools are known, the add dialog shows
"Suggested rules for <server>" (the same block opens later from the
server's **Actions → Write rules for multiple tools** menu):

- A catalog server, recognised by its host or its tool names, offers its
  curated starter rules ("From the Preloop catalog"), ticked as the catalog says.
  The dialog names any starter rule that the discovered tools cannot support.
- Any other server gets rules the account's AI model proposes from the
  server's tools ("Suggested by <model>"). They are not ticked. Without a model, or when
  the model fails or takes longer than a few seconds, the server is added
  with "No suggested rules for this server."
- Every suggested rule is checked before it is shown: the tool and every
  argument the condition reads exist on that server; the condition parses
  and evaluates without a type error against arguments shaped like the
  tool's input schema; and the rule set is run through the policy evaluator
  against example calls (the catalog's, or the model's, which must fit the
  tool's schema). A proposed conditional rule needs an example that exercises it
  and produces the expected outcome. An unconditional rule applies to every
  call, even when an example is missing or invalid. Preloop drops a proposed
  allow rule if the calls it covers already run without approval.
- Each rule is a sentence with a checkbox, followed by what is not covered
  ("Reads run without approval", "Everything else runs without approval") and the example
  calls with their outcome under the ticked rules.
- "Change these in your own words" uses the catalog's examples to check
  revisions to catalog starter rules. When
  a check fails, the dialog explains the failure and keeps the text and
  draft. One **Add rules** action saves the ticked rules. The YAML stays
  folded away.
- When a catalog amount can be omitted to act on the full amount, a generated
  rule that requires approval above a threshold covers that call too. For
  example, a rule for Stripe refunds over $50 also covers refunds with no amount.

`POST /api/v1/mcp-servers/{id}/rule-suggestions` returns the checked
suggestions (with `instruction` and `draft` it revises a draft), and
`POST /api/v1/mcp-servers/{id}/rule-suggestions/save` checks the chosen rules
again and saves them.

## API Endpoints

### Generate from Prompt

```
POST /api/v1/policies/generate
```

```json
{
  "prompt": "require approval for any payment over $500",
  "include_current_config": true
}
```

### Generate from Audit Logs

```
POST /api/v1/policies/generate-from-audit
```

```json
{
  "start_date": "2026-01-01",
  "end_date": "2026-02-01"
}
```

### Response

This example assumes the account has a route named `Refund review`. Use the exact
name of a route defined in your policy or account.

```json
{
  "yaml": "version: \"1.0\"\nmetadata:\n  name: ...",
  "warnings": [],
  "changes": [
    {
      "server": "stripe",
      "server_label": "Stripe",
      "tool": "stripe_api_write",
      "sentences": [
        "Changes: refunds up to 50.00 no longer need approval.",
        "When any agent calls Stripe stripe_api_write for a refund when the amount is over 50.00 in the payment's currency (5000 cents): ask for approval using Refund review."
      ],
      "rules": [
        {
          "expression": "args.stripe_api_operation_id in [\"PostRefunds\", ...] && args.parameters.amount > 5000",
          "action": "require_approval",
          "approval_route": "Refund review",
          "new": true,
          "summary": "When any agent calls Stripe stripe_api_write for a refund when ..."
        }
      ]
    }
  ],
  "checks": [
    {"label": "a $5.00 refund", "before": "require_approval", "outcome": "allow",
     "outcome_text": "runs", "expected": "allow", "ok": true}
  ],
  "already": null,
  "unchanged_elsewhere": true,
  "repairs": []
}
```

- `checks`: the server's example calls (from the catalog), evaluated with
  the policy evaluator against the current and the proposed rules.
- `already`: set instead of `changes` when the proposal changes nothing,
  with the existing rules in plain words.
- `unchanged_elsewhere`: true only when a comparison with the current
  policy confirmed that nothing outside `changes` differs.
- `repairs`: unrelated rules the model rewrote that were put back.

`scope_mcp_server_name` and `scope_tool_name` limit the request (and the
tools sent to the model) to one server or one tool.

A proposal that names an unknown server, tool or argument returns `422`:

```json
{
  "detail": {
    "code": "unknown_references",
    "message": "The suggestion named tools or arguments your account does not have, so it was not shown.",
    "problems": [
      {"kind": "unknown_tool", "server": "stripe", "tool": "create_refund",
       "message": "There is no tool \"create_refund\" on \"stripe\"."}
    ]
  }
}
```

---

## How It Works

1. **Context gathering**: The model always gets the account's active MCP
   servers and every tool agents can call on them: the name agents see,
   the description and the input schema. With **Draft with my current
   rules in view** it also gets the current policy.
2. **Known servers**: For servers in the catalog
   (`backend/preloop/catalog/mcp_servers.yaml`) the model also gets the
   argument values that mean common intents. Stripe's MCP server has one
   generic `stripe_api_write` tool; "refunds" means
   `stripe_api_operation_id` is one of the refund operation ids from
   Stripe's public OpenAPI spec. Adding a server's hints is a data change.
3. **Minimal edits**: A request about an MCP server the account has is an
   edit of the current rules, not a new document. The server decides in code
   which existing rules the request concerns: same server and tool, and an
   overlapping condition (the catalog intent the request names, such as the
   refund operation ids). A request that names no known intent ("ask me
   before they change anything") concerns every rule on that server's tools.
   The model gets those rules and writes only their replacement; every other
   rule is carried over unchanged and in place by the server, which then
   checks the result against the current policy. A proposed rule that tests
   the same thing as an unrelated rule is dropped and the unrelated rule
   kept. A new rule that replaces nothing goes where it keeps its meaning
   under first-match-wins: a block first, an approval before the first rule
   that lets calls run, a rule that lets calls run last. A replacement never
   goes ahead of a kept rule that is stricter than it.
4. **Example calls**: The model also says what the catalog's example calls
   should do under its rules. The server evaluates them with the policy
   evaluator; an example the request is not about must come out as before.
   A mismatch goes back to the model once; a second mismatch is not shown.
5. **Validation**: The output is validated against the PolicyDocument schema
   and against the account's tools: a tool entry for an unknown server or
   tool, or a condition reading an argument the tool's schema does not
   have, is an error. Output that fails goes back to the model once with the
   errors and the real tool names. If the second answer fails too, the
   request returns the errors
6. **Preview**: You read the change in plain words, the example calls and,
   folded away, the exact rule and the YAML, before saving

Requests that are not about an MCP server (model I/O rules, sensitive data,
defaults, native tools) still ask the model for a whole document; anything
it leaves out is restored before the preview.

For audit-log generation:
1. **Pattern analysis**: Historical tool calls are summarised (frequency, users, outcomes)
2. **LLM generation**: The summary is sent to the LLM with instructions to create appropriate rules
3. **Same validation and preview flow**

---

## Rules for a class of tools

In **Tools**, choose **Actions → Write rules for multiple tools** on a server and enter a change such as
“all tools that change data should require approval” or “anything that deletes.”
Preloop checks the server in batches and shows how many tools it has checked.
For write approvals, Preloop uses MCP annotations to identify reads and writes.
Tools without decisive hints start selected under **Included for review**. The rule suggestions API lists these tools in `uncertain_tools`.
For other classes, the configured model classifies tools that annotations
cannot settle, using their names, descriptions and schemas.

Search the preview to see which tools will get approval rules and why others
were left out. Untick any exceptions before saving. Other calls follow the
existing rules and account defaults. The save confirmation links to the
server's coverage and rules on **Rules**.

For a specific set, choose **Choose tools manually**, filter by name, select
the tools and choose an action. This can add a rule or change a tool's sole
active every-call rule. Edit ordered or conditional rules on the tool itself.
