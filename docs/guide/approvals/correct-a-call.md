# Correct a call, then approve it

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Everything on this page ships in open-source Preloop.

An agent drafts a refund of 120 and you want 80. You do not have to deny the
call and explain. Change the amount and approve. The agent's call runs with
your value, once, and the agent is told what you changed.

## Correct a call in the console

1. Open the request in the **Inbox**, or open its own page.
2. Press **Edit** beside **Approve** and **Deny**. The arguments open as fields.
   Long text gets a large field, a choice from a fixed set gets a list, and
   lists and objects are edited as JSON.
3. Change what is wrong. A changed field is marked, and the original stays
   beside it. **Undo change** brings one value back.
4. Press **Approve with changes**. The approval is held for five seconds with
   **Undo**, like every approval in the console.

If a value does not fit the tool, the message is at that field and nothing is
sent. Your text stays where you typed it.

## What Preloop checks

Preloop checks your version like a new call by the same agent:

- The arguments must fit the tool's own definition. Extra arguments are refused.
- Your rules run again with the new values.
  - **A rule denies it.** The call does not run. You read which rule it was and
    can change the call again.
  - **A rule asks for another approval route.** The request moves to that
    route and its approvers decide. Your approval does not replace theirs.
  - **The new route is decided by AI or by another service.** The change is
    refused, because a waiting request cannot move there. Deny the call and let
    the agent send the right one.
- Budgets, credentials and the identity of the agent are checked when the call
  runs, as for every call.

A rule can change between your approval and the run. If it then denies the
call or asks for another route, the call does not run.

You can only approve a corrected call once. **Always allow** is not offered,
and Preloop never suggests a rule from it.

## When several people approve

Approvals belong to the arguments. If a route needs two approvals and you
change the call, earlier approvals no longer count. Yours is the first for the
new version. Everybody else sees what changed, from which value to which, and
who changed it.

If somebody changes or decides the request while you are editing, nothing of
yours is sent. Your text stays on the page beside the current state, so you can
copy it. The deadline of the request does not move.

## What the agent reads

The result starts with one sentence, for example:

> Jane Doe changed the arguments before approving: amount is now 80. Only the
> changed call was approved. Your original call did not run and must not be
> sent again.

The approver's name is left out when the route hides it from agents. MCP
clients also get `changed_arguments` in the
`_meta["preloop.dev/approval-outcomes"]` entry. An agent that sends its
original call again joins the decided request and gets the same result. The
original never runs.

## When Edit is not offered

The request then says why. The reasons are:

| Reason | Why |
| --- | --- |
| Some arguments are redacted, shortened or withheld | You would approve a value that you cannot see |
| An argument can hold a secret | The value is hidden, and so is the rest of the call's meaning |
| The request is a question, a proposal or another form | It has its own fields |
| The tool's definition is not available | The change could not be checked |
| Another service decides the request | Its decision is about the original |
| The call came through a tool set, or from a Code Mode program | They run only the original call |
| The agent stopped waiting | The call does not run any more |
| The agent's hook cannot replace the arguments | See the next table |

A number too long for a browser to read exactly is shown and cannot be edited.

### Calls that the agent runs itself

For shell commands, file edits and other tools of the agent itself, Preloop
returns the corrected input and the agent runs it. That needs an agent whose
hook can replace the input, and a current `preloop` CLI or plugin.

| Agent | Correct a call |
| --- | --- |
| Claude Code | Yes. Not for plans and for Claude's own questions |
| Codex CLI | Yes, for calls that its `PreToolUse` hook sends |
| Cursor | Yes for `preToolUse`. No for the shell and MCP hooks, which only allow or deny |
| Devin CLI | Yes |
| OpenCode | Yes, except `edit`, `write`, `read`, `task` and MCP resource tools |
| Pi | Yes, except calls whose path the plugin completes |
| Nanobot | Yes |
| Copilot CLI, OpenClaw, Hermes, DeepSeek | No |

An older CLI or plugin does not tell Preloop that it can do this, so **Edit**
is not offered for its calls.

## From the command line

```bash
preloop approvals approve <request-id> --set amount=80 --remove note
```

`--set` reads the value with the type from the tool's definition. Use JSON for
a list or an object: `--set 'tags=["a","b"]'`. If somebody changed the call
already, the command stops, shows the change and asks for
`--arguments-version`.

## From the API

```http
GET /api/v1/approval-requests/{id}/edit-form
```

returns `arguments`, their `schema`, `fixed` (arguments that cannot change, with
the reason) and `arguments_version`. Send the version back with the change:

```http
POST /api/v1/approval-requests/{id}/approve

{
  "arguments_version": 0,
  "edited_arguments": {"amount": 80},
  "removed_arguments": ["note"]
}
```

| Status | `code` | Meaning |
| --- | --- | --- |
| 422 | `invalid_edit` | The change does not fit the tool. `argument` names the field |
| 422 | `denied_by_rule` | A rule denies the changed call |
| 422 | `other_route` | The changed call needs a route that cannot take it over |
| 409 | `arguments_changed` | Somebody changed the arguments after you read them |
| 409 | `already_decided` | The request is decided |
| 409 | `edit_not_offered` | This call cannot be corrected. `detail` says why |

Nothing is stored when a change is refused. A client that approves without
`arguments_version` still works. Its first approval of a corrected request is
refused once, with the change in `detail`.

## Phones, Slack, Mattermost and the link page

These show a corrected request and approve it, but cannot change it. A button
approves the version in its message. If the call changed after the message was
sent, the button decides nothing and says so. The link page names the changed
arguments, without their old values, and approves only the version it shows.

In the console, **Needs attention**, the list of requests and the menu in the
header do not approve a corrected request directly. They lead to the page that
shows both versions.

## History

The request keeps every version: who changed what, when, and both values, with
the redaction of the arguments. The same is in the audit log and in the
[`approval.decided`](../webhooks.md) webhook.
