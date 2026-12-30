# Approval timeout decisions

Open **Inbox → Approval routes** (Classic: **Audit → Approvals → Approval routes**), choose **Edit** on a route, and set **If nobody answers in
time**. **Deny** is the default. An unanswered request expires and the tool
call stops. **Approve** gives approvers until the deadline to respond. If the
request is still unanswered, Preloop records an automatic approval and releases
the waiting call. When a request is set to approve at timeout, any decline
closes it immediately.

People have **7 days** for `ask_user` and `request_approval`, and **24 hours**
for a tool approval. In the route editor, choose **Edit account defaults**
to set the two windows. The account manager can also send
`question_window_seconds` and `approval_window_seconds` to
`PUT /api/v1/account/governance-defaults`. Clearing either restores its default.

The flow's **Approval window** (`approval_window_seconds`) takes precedence
over the route's **Time to answer** (`timeout_seconds`), then the account
setting. Leave either blank to inherit, or send `null` in the API. A new
route or flow inherits. Choose between 5 minutes and 30 days, subject to the
account cap. The route editor counts requests made in the last 30 days that
expired without a vote. Check this count before shortening a window.

The request shows where its deadline came from. A desktop control request
ends with its view. When only a live caller holds the original data, review
must finish while that call is still open.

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
floor. Its minimum is 60 seconds. A shorter account cap, flow window or
agent wait disables automatic approval for that request. A person can still
answer until the request expires.
Pending requests cannot approve at timeout while the setting is off. Turning
it on applies to newly created requests. An opted-in request settles on its first
deadline, including on routes with escalation recipients.

Blocking callers can observe the decision on their next poll. The approval
sweep resolves unattended requests and resumes parked flows on its 30-second
interval. For asynchronous MCP approval, the agent polls
`get_approval_status` to retrieve the approved result and run a call that is
waiting for a poll.

## Questions with a default answer

An agent can name a `default_option` for `ask_user`. When allowed, the
agent may use that choice after its own wait. You see the choice, when
the agent may proceed and how long you can still answer. The question stays
open. At the person's deadline an unanswered question settles as **No
answer, default applied**. This choice never authorizes a tool call.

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

Claude Code and Codex block the current command while approval is pending.
Their hooks have a bounded wait even if a route allows days to respond.
The CLI normally waits up to 9 minutes 30 seconds. After a pending message,
keep polling `get_approval_status` at the [returned interval](async-approvals.md#2-agent-polls-for-decision).
Do other work between checks if available. After approval, retry the same
command in the same session. A late grant covers that call once for up to
one hour after the decision. Changes to the arguments or rule require review.

## MCP client timeouts

On `ask_user` and `request_approval`, the agent's `timeout_seconds` requests
a wait. It can extend the answer window up to the cap and can never
shorten it. The route's `blocking_wait_seconds` and a 100 second server
limit bound inline waits. A flow can park and release its runtime.

A `question_open` or `pending_approval` result means the person can still
answer. Keep polling `get_approval_status` with the returned ID while the
request is open. Do other work between checks if available. Checking the
status of an approved, replayable tool call can run that call. Repeating an
open question from the same agent rejoins it without another alert.

## Policy as code

Set `timeout_decision` and `close_on_decline` beside `timeout_seconds`.
Omitting `close_on_decline` on import preserves an existing route’s value
and defaults to `true` for a new route. Export carries both settings, and
apply uses the same route permission and validation as the editor.

```yaml
approval_routes:
  - name: Shell review
    timeout_seconds: null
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
