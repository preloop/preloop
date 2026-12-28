# Runtime Sessions

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

A **runtime session** is Preloop's durable identity for one stretch of work by a managed runtime: a flow execution today, or an enrolled OpenClaw/Hermes desktop session going forward.

Sessions let operators answer: *who was running, what did they call, and what did it cost?*

---

## What a Session Represents

Each runtime session ties together:

- a **runtime principal** (the enrolled agent identity)
- optional links to a **managed agent** record and **flow execution**
- captured **gateway interactions**, tool activity, and operator lifecycle events
- spend and token totals derived from the `ApiUsage` ledger

One enrolled installation can accumulate many sessions over time while keeping one durable managed-agent identity for audit history.

---

## Where Sessions Appear

![Sessions with titles, descriptions, start times, last activity and a parent link](../../assets/screenshots/guide/sessions.png)

In the console you can inspect sessions from:

- **Agents**: live canvas and detail views for enrolled runtimes
- **Sessions** opens the account explorer. **Audit → Session explorer** is a shortcut to the same view. Use **Resume conversations** to continue a chat, or choose **Filters → Source type → Flow execution** to see flow conversations.
- **Cost**: spend grouped by session, model, agent, or API key
- **Models**: per-model usage with session-level drill-down

Select a session to read its **Conversation** across the full workspace. Follow a **Parent** link to inspect the session that started a subsession. **Back to sessions** returns you to your search, filters and list position.

**Take over** opens the Talk composer for the selected session. The button appears when you have permission to control the agent, its Agent Control plugin is online and the session accepts commands. Opening the composer sends nothing. The composer checks delivery again when you send a message.

Operators can **end a session explicitly**. That updates runtime state, emits audit and realtime events, and refreshes managed-agent summaries. It
revokes the keys that were issued for that session. An agent with a key of its
own is not stopped: its next call opens the session again. The dialog says so
and offers **Pause agent**, which refuses every call the agent makes through
Preloop.

---

## How Sessions Are Created

Common creation paths:

1. **Managed CLI onboarding**: `preloop agents discover` or `preloop agents onboard <agent>` mints a runtime credential bound to a session reference such as the local config path.
2. **Flow execution**: running a flow creates an execution-scoped session bridge.
3. **Agent Control**: when a runtime plugin connects to `WS /api/v1/agents/control/ws`, presence binds to the active managed agent and refreshes session activity.

---

## Prompt and turn timestamps

The session APIs accept reports of when a prompt was submitted
(`UserPromptSubmit`, Cursor `beforeSubmitPrompt`), when an agent finished a
turn (`Stop`) and when a session ended (`SessionEnd`). Preloop records each as
a session activity with a time and a kind only: the prompt text is never
stored (the first prompt still feeds the redacted 120-character session
title). A session end also marks the session ended.

Claude Code onboarding also installs `PostToolUse`, `PostToolUseFailure` and
`Notification` hooks, and the `Stop` hook reports the end of each turn. A tool
end is recorded with the tool's id, name, exit code, error flag and duration,
never its output. A `Notification` that says the agent is waiting for input is
recorded as the turn's end. These hooks run with a 5 second timeout and never
block the agent when Preloop is unreachable.

## Agent state

Each session carries one agent state, derived when these rows are written:

| State | Set by |
| --- | --- |
| `working` | a prompt, or a tool end while the turn is open |
| `waiting_for_approval` | a pending approval for the session, until the last one is resolved |
| `your_turn` | a turn end or a wait for input |
| `ended` | a session end (cleared again if the session is resumed) |

The session also keeps the current turn's start and end and whether the turn
was interrupted. Session and agent summaries expose them as `turn_state`,
`turn_started_at`, `turn_ended_at` and `turn_interrupted`. The console uses one
chip for this state everywhere: **Working**, **Needs approval**, **Your turn**,
**Idle** or **Ended**. "Active now" only means the session was seen recently.

## Presence

Optional Cloud and Enterprise extensions can derive presence from these
timestamps. This backend foundation does not add a console page. A person is **active** within 5 minutes of a prompt, an approval
decision or console use; **idle** up to 30 minutes, or up to 2 hours while one
of their agents worked in the last 15 minutes; **away** after that. An agent
is **working** within 60 seconds of a model request or tool call, **waiting for
approval** while an approval is open, and **waiting for a reply** after a turn
end that no prompt has followed, for up to 4 hours. Prompts are attributed
through the onboarding credential's user. Aggregate rates are visible to
anyone who can view runtime sessions; names, per-person states and reply
latency need the `view_users` permission, and everyone can see their own row.

---

## Session Explorer

Account-scoped APIs expose recent sessions plus captured gateway interactions. The console can drill from aggregate usage charts into one session timeline: model calls, tool calls, approvals, and operator actions on the same canvas.

The **Requests** tab (formerly Transcript) reads like the terminal: each turn
shows the prompt, then the agent's prose and one row per tool call in time
order, with a short result preview, diffs for edits and a footer with how long
the turn took. A search box filters the rows, and **Copy as text** copies the
rows shown. Long sessions render 100 turns at a time with first, previous,
next and last controls; search and copy still cover the whole loaded history.

Usage pushed by agent hooks (`POST /api/v1/usage/ingest`) registers one
session per source conversation, attributed to the managed agent, so those
sessions appear here next to gateway-metered ones. They carry the hook's
title, start, last activity and end, and transcript turns only when the hook
opted in to sending transcript text. On Spend, the imported sessions table
links each row here.

Flow execution detail also includes a **Gateway Events** tab for execution-scoped model-call inspection.

---

## Session summaries

A model writes one short summary of each session: after its first successful
model call, and again after every tenth one. The summary is written in the
background. It never delays or fails the agent's own request.

**What is sent.** The previous summary and trimmed excerpts of the latest
prompts and answers in that session, at most 12,000 characters in total. They
go to the summary model and nowhere else. Each call counts toward spend and
budgets, and is listed with the session's requests as a session summary.

**Choose the model.** Open **Settings → Account → Session summaries**. Until
you choose, the account's default model writes summaries. You can choose any
language model of the account that has its own API credentials; a model signed
in with a personal subscription cannot be used. If the chosen model is deleted
or can no longer be used, the default model takes over and the setting says so.

Summaries use the model chosen here, whatever models an agent is allowed to
use. An agent's model allowlist limits what the agent can call, not what
Preloop uses to summarize.

**Turn them off.** Use the switch in the same place. While summaries are off,
no summary call is made and nothing is charged. Summaries already written
stay. Whoever can change the account's models can change this setting; everyone
who can view sessions can read it.

One API key, flow or private review can also opt out on its own. That choice
wins over the account setting.

**When they turn themselves off.** After 5 failed attempts in a row, counted
across all sessions of the account, summaries turn themselves off. An error
from the model host, no answer within 20 seconds, a refusal, an empty answer
and having no usable model all count. A summary that succeeds resets the
count. The setting then shows since when, why and with which model, and one
notice appears in the Inbox (in Classic, on the Attention page) for people who
can change the account's models. They stay off until someone selects **Turn
on**, which also resets the count. A session without a summary says why while
they are off.

The setting is also available at
`GET` and `PUT /api/v1/runtime-sessions/settings/summaries`. Operators of a
self-hosted installation can change the two limits with
`SESSION_SUMMARY_FAILURE_THRESHOLD` and `SESSION_SUMMARY_TIMEOUT_SECONDS`.

---

## Investigate a run

On an execution, **Run sessions** lists the sessions linked to that run.
Use the session ID to distinguish conversations with the same title. Open the
session to read the conversation, or follow its agent or artifact link. In a
selected session, **Related activity** links back to the run when available.
The links you see depend on your permissions.

Expand **Worker** on the run to read a supervised worker's outcome. Use
**Show full summary** for long results. Expand **Spend** to load the model
breakdown for that session. A session can span several runs, so its estimate
can differ from the execution total.

For a failed tool call, **First failed tool** jumps to the earliest recorded
failure in the loaded timeline and expands its evidence. Use **Show later
entries** or **Latest entries** to continue through a long run. You can also
open the transcript, logs or an available report. Opening a session starts
neither a chat nor a run.

## Following live work and decisions

Talk, Conversation and Requests share a live activity line and inline approval
cards. `Model processing` describes an observed request with a stable request ID;
`Tool requested` describes a model-emitted call, and `Running` requires executor
start evidence. Transport reconnection is displayed separately. A stale unmatched
start becomes `Activity unavailable` rather than claiming continuous processing.

Conversation reads like the terminal: each turn shows the prompt, then agent
prose and one row per tool call in order, then a "Worked for" footer. A tool row
names the command, path or arguments, previews three lines of the result (`+ N
lines` shows the rest), renders a diff for edits and marks a failed exit with a
danger pill. Open "Arguments & result" on a row to inspect the formatted payloads. Missing, redacted and
truncated captures remain marked; a completed model request does not imply that
its requested tool ran successfully.

Pending approvals load for the selected session, including pending requests older
than the first history page. Use **Next pending approval** while reading older
history. Approve, Deny, question answers and schema forms stay in place; denial
still asks for confirmation. A recorded quorum vote can remain pending until the
remaining approvers decide. Resolved cards retain their outcome and attribution.
Viewing and deciding require the existing approval permissions, and the full
approval page remains available through **Approval details**.

The following desktop example uses synthetic session and approval data:

![Named tools and pending approval in a synthetic session](../../assets/screenshots/sessions/live-session-after-desktop.png)

Screenshot reproduction: run a local Vite server for the current revision, then
from `frontend` run
`PRELOOP_DISABLE_TELEMETRY=true node scripts/capture-live-session.mjs skip http://127.0.0.1:5189`.
To compare two revisions, pass the base revision's server instead of `skip`.
The script intercepts all API reads and uses a fixed clock and generic fixtures.

## Related

- [What Preloop includes](../functionality.md)
- [AI Model Gateway](model-gateway.md)
- [Agent Control Runtime Adapters](../integrations/agent-control-runtime-adapters.md)
- [Quick Start: CLI onboarding](../quickstart-cli.md)
