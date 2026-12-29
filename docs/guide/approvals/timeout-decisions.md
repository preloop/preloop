# Approval timeout decisions

Open **Inbox → Approval routes** (Classic: **Audit → Approvals → Approval routes**), choose **Edit** on a route, and set **If nobody answers in
time**. **Deny** is the default. An unanswered request expires and the tool
call stops. **Approve** gives approvers until the deadline to respond. If the
request is still unanswered, Preloop records an automatic approval and releases
the waiting call. When a request is set to approve at timeout, any decline
closes it immediately.

## Before you choose

Until somebody chooses, an unanswered request for one of an interactive agent's
own tools goes back to the agent. The request expires, and the person at the
agent answers at its own permission prompt. This covers:

| Agent | Where |
| --- | --- |
| Claude Code, terminal and desktop | Every tool call, except in the `dontAsk` and `bypassPermissions` modes, which never ask |
| Cursor | Shell commands and MCP calls |
| Codex | Calls Codex itself asks about |

Everything else stops as before: flow runs, headless runs (`claude -p`, a Cursor
CLI in print or force mode), sessions on a runner, the other agents, and
protected tools such as payments. A rule that requires approval works the same
way: with nobody answering, the person at the agent decides. To make silence
always mean no, open any approval route and save it with **Deny**, or write
`timeout_decision: decline` in a policy file. One saved choice covers the whole
account. A choice saved before this behaviour existed counts.

The audit log marks such a request as **Not answered in Preloop**. A request that
was refused reads **Approval not answered**. The CLI on the machine must be up to
date; an older one denies the call.

## Votes before the deadline

For routes that decline at timeout, **One denial closes the request**
controls what happens before the deadline. New routes enable it. Existing
routes keep their voting behavior until edited. For example, with the
setting off and one approval required from two named approvers, the first
decline leaves the request pending. The other approver can still approve. A
second decline closes the request.

The route list marks routes that approve on timeout. When a request is
pending, its notifications tell approvers when it will run automatically unless
declined. The approval history and audit trail identify Preloop as the decider.
The API and agent outcome include `auto_approved_reason: timeout`.

## Where automatic approval is available

An administrator with permission to manage approval routes can opt in for a
standard, single-approver route. A single-approver route can notify several
eligible people. Any eligible approver can decline. Quorum and multi-stage
routes, AI decisions, and external decision hand-offs require their own
approval paths. Desktop control, owner consent, payment calls named `pay`,
Stripe writes, sensitive-data rules and answer forms keep their existing
controls. Agent questions have their own setting, described next.

The server requires at least **120 seconds** by default. This gives people time
to respond when a follow-up email is staggered by a minute after mobile push. Set `APPROVAL_TIMEOUT_AUTO_APPROVE_MIN_SECONDS` to change the server
floor. Its minimum is 60 seconds. If an account cap, flow, or tool argument
gives a specific request less time than the floor, that request expires.
Pending requests cannot approve at timeout while the setting is off. Turning
it on applies to newly created requests. An opted-in request settles on its first
deadline, including on routes with escalation recipients.

Blocking callers can observe the decision on their next poll. The approval
sweep resolves unattended requests and resumes parked flows on its 30-second
interval. For asynchronous MCP approval, the agent polls
`get_approval_status` to retrieve the approved result and run a call that is
waiting for a poll.

## Questions with a default answer

An agent can name a `default_option` when it calls `ask_user`: the option it
goes ahead with when nobody answers within `timeout_seconds`. People see it
before it happens, on every channel: "If you do not answer by 16:20, the agent
goes ahead with: eu-west-1". When the window closes unanswered, the question is
settled as **No answer, default applied** and leaves the list of what waits for
you. The agent gets the option and is told that nobody answered.

This is off until a person allows it. An agent cannot switch it on. Two settings
decide, in this order:

1. The route, under **If nobody answers a question that has a default**: use the
   default, wait for a person, or follow the account. In a policy file it is
   `question_defaults_on_timeout` (`true`, `false`, or left out).
2. The account, with the switch below that field, or
   `PUT /api/v1/account/governance-defaults` with
   `{"question_defaults_on_timeout": true}`.

A route that approves on timeout uses the default unless it says to wait for a
person. When defaults are not allowed, the question is still asked, stays open
as before, and the tool's reply tells the agent that its default will not be
used and why.

A default never applies:

- to a question a person answered or declined
- to an answer form, a route with several approvers, an AI or external route, or
  a call held by a sensitive-data rule
- when the window is shorter than the server minimum of 120 seconds
- while the emergency stop is active
- when somebody switched the setting off while the question was open

It answers the question only. It never approves another tool call.

For 7 days after a default was applied, a person can open the question and give
another answer. The history keeps both, and the agent gets the new answer with a
note that its default had been applied. What the agent already did stays done.

The API reports `answered_via: default`, `defaulted_at` and
`auto_approved_reason: question_default`. Statistics do not count it as a
person's decision.

## Native tool hooks

Install or refresh the Preloop approval hooks on each agent. When setting a
route timeout, use the smaller of the configured local hook budget and the
limit below. A reverse proxy or other intermediary also needs to allow the
permission-check connection to stay open through that window.

| Harness | Maximum route wait supported by the Preloop hook | Hook deadlines at that maximum |
| --- | ---: | --- |
| Claude Code | 570 seconds (9m 30s) | Preloop HTTP deadline 585 seconds, Claude hook timeout 600 seconds |
| Codex CLI | 86,400 seconds (24h) | Preloop HTTP deadline 86,415 seconds, Codex hook timeout 86,430 seconds |

If the hook already has a shorter cap, set `timeout_seconds` in the agent's
Preloop `permission_hook.json` to the desired wait in seconds. Refresh the
agent's approval hooks so its harness timeout is updated too. The CLI prints the
effective budget when installing hooks. If the hook stops waiting before the
route timeout, the native call stops. Issue a new call to request a new
decision.

## MCP client timeouts

`timeout_seconds` controls how long a human has to decide.
`blocking_wait_seconds` controls how long a replayable MCP call waits before
returning a request ID (default 100 seconds). Poll `get_approval_status` with
that ID to retrieve the decision and, when approved, the result. If the client
cancels the original inline call before hand-off, a later vote is recorded.
The cancelled call cannot deliver a result or execute the tool.

## Policy as code

Set `timeout_decision` and `close_on_decline` beside `timeout_seconds`.
Omitting `close_on_decline` on import preserves an existing route’s value
and defaults to `true` for a new route. Export carries both settings, and
apply uses the same route permission and validation as the editor.

```yaml
approval_routes:
  - name: Shell review
    timeout_seconds: 300
    timeout_decision: approve
```

## Destructive shell preset

On the **Tools** page, open the **Native tools** tab, choose **Destructive shell commands need
approval**, pick a route, and choose **Add rules**. The preset covers native
shell calls in Claude Code, Codex CLI, and Cursor. Expand a rule to see the
commands it was checked against. The rules cover discarding Git work,
force-pushing, deleting branches or tags, recursive force-removal using absolute
or parent paths or broad globs, database object removal, Kubernetes deletion,
Terraform destruction, and disk or permission sweeps.

Codex CLI can report either `exec_command` or `functions.exec_command`. The
preset checks both `cmd` and `command` on these tools. If you installed the
older preset, select the intended route and choose **Add rules** again to
update the original rules and add missing ones. This can re-enable disabled
preset rules and rebind them to the selected route. Review custom rules
separately, including their order. A server upgrade alone leaves policies unchanged.

Treat these patterns as a safety net. They cannot enforce a security boundary.
They inspect the text sent by the harness. Shell expansions, scripts, aliases,
and indirect command construction can change what runs. Absolute paths are
flagged conservatively even when they point into the workspace.
