# Spawning workers

Name each worker when you start it so concurrent runs are easy to find and steer.
The SessionStart hook reads `PRELOOP_SESSION_ALIAS` and
`PRELOOP_PARENT_SESSION_ID`. Install the hooks first:

```sh
preloop agents onboard "Claude Code" --approvals
```

The worker needs its own installed runtime credential. An alias is a label,
not a credential or a permission grant. Codex and Cursor registration hooks,
and the Claude and Codex runtime plugins, also read these environment variables.

## Start a named worker

Run this from your conductor's shell. Its SessionStart hook exports its own
runtime session id as `PRELOOP_PARENT_SESSION_ID` through `CLAUDE_ENV_FILE`,
so child processes can record it as their parent. Outside that shell, set the
variable to the conductor's full runtime session id from `preloop sessions list`.

```sh
: "${PRELOOP_PARENT_SESSION_ID:?Set this to the conductor runtime session id}"
worker_session_id=$(python3 -c 'import uuid; print(uuid.uuid4())')
PRELOOP_SESSION_ALIAS=brief-api \
PRELOOP_PARENT_SESSION_ID="$PRELOOP_PARENT_SESSION_ID" \
nohup claude -p --session-id "$worker_session_id" \
  'Inspect the API tests and report the next change.' \
  >worker-api.log 2>worker-api.stderr &
worker_pid=$!
printf 'worker pid=%s harness session=%s\n' "$worker_pid" "$worker_session_id"
```

Use a different alias for each brief. Aliases use `A-Z`, `a-z`, `0-9`, `.`,
`_` and `-`, with a maximum of 64 characters. Other characters become `-`.
The alias is write-once and fills an empty title. Active aliases are unique
within an account and parent session, or within the runtime principal when
there is no parent. A clash gets `-2`, `-3`, and so on; the base is shortened
when necessary to keep the result within 64 characters. The hook reports the
final value as `preloop session_alias=brief-api-2` on stderr and in the handoff file.
Ended sessions release aliases for new runs. If a name has been reused,
resuming the original session cannot rename its write-once alias: registration
returns a conflict until the other run ends.

## Find the runtime id and parent

The hook hands the ids back in two ways. In `claude -p` mode the hook prints
`preloop runtime_session_id=<id>` once on stderr. It also writes
`~/.preloop/sessions/<external_session_id>.json`, keyed by the harness session id.
Some harness versions suppress successful hook stderr from the captured worker
stderr. The JSON handoff remains available in that case:

```sh
cat worker-api.stderr
cat "$HOME/.preloop/sessions/$worker_session_id.json"
preloop sessions list --parent "$PRELOOP_PARENT_SESSION_ID" --wide
preloop sessions list --alias brief-api --json
```

The JSON contains `runtime_session_id`, `external_session_id`, `started_at`,
`agent_kind`, `cwd`, the recorded `parent_session_id`, and the final `alias`.
Registration is best effort. Wait for the handoff file or a list entry before
sending a note. If there is no entry, inspect the hook errors on stderr and
check that onboarding installed SessionStart hooks and a valid credential.
A generic fallback title alone does not prove registration failed: a first
prompt might not have arrived, and older sessions might predate the hooks.

A worker that has been quiet for a while still takes notes. The note waits for
its next hook (a prompt, a tool call or a permission check) and expires after
24 hours if none comes. Only a Talk prompt, which has to resume the run,
refuses a session whose owner cannot be confirmed.

For an SSH launch, call `preloop spawn --prepare-remote --alias <name> --harness <kind>`
on the enrolled controller. The JSON returns the spawn ID, alias, parent
session ID and a one-use `ticket`. Transfer the ticket securely to
`PRELOOP_SUPERVISOR_HANDOFF` on an enrolled destination in the same account
and start `preloop spawn --harness <kind> -- <command>` there. The handoff
expires 15 minutes after preparation. The remote supervisor exchanges it for
a separate child claim ticket before launching the process. Use
`--no-supervise` for local lineage without a supervisor.

## Steer one worker or the live children

```sh
preloop notes send --alias brief-api 'Stop after the API tests and report.'
preloop notes send --external-session-id "$worker_session_id" 'Report progress.'
preloop notes send --children latest 'Report the next step.'
preloop notes send --children all 'Pause at the next safe boundary.'
```

Name exactly one target. For `--children`, the CLI resolves the current session
from the harness handoff or `PRELOOP_PARENT_SESSION_ID`. With `all`, it queues
one note for each live child session. `--session`,
`--agent`, and `--execution` remain available. `--json` returns note ids and the
resolved targets. The MCP `send_note` tool accepts `alias`, `external_session_id`
and `children: latest|all`; `list_sessions` returns aliases and accepts an
`alias` filter. MCP alias lookup prefers the caller's own principal and then
refuses multiple matches as `target_ambiguous`. Human CLI lookup refuses
ambiguous aliases too. Use a runtime session id to disambiguate.

Each agent-authored note still passes the existing note scope check. Parent
lineage enables the default descendant scope; an alias widens no access.
Cross-account lookups return not found.

A successful send means the note is queued. See [Operator notes](operator-notes.md)
for delivery channels. Delivery inspection is tracked in
[#1550](https://github.com/preloop/preloop/issues/1550). A short run can finish
before another turn boundary and leave its note undelivered; timing changes
are tracked in [#1551](https://github.com/preloop/preloop/issues/1551).

## Answer a worker's question

A supervised worker asks with
`preloop sessions complete --state needs_owner --question "..."`. The question
waits in the Inbox. An answer follows the same plan as a decision on an
approval, see
[What a decision does next](approvals/async-approvals.md#what-a-decision-does-next).
The Inbox row carries it as `if_decided`:

1. **`reply`**: the worker is still running and reads the answer itself.
2. **`prompt_parent`**: the session that started the worker takes the answer as
   a prompt now, without anybody typing.
3. **`resume`**: the worker has ended, and its own session is resumed with the
   answer.
4. **`start`**: the worker cannot be resumed, so a new session of the same agent
   starts in the worker's directory. Its first prompt holds the task, the
   question and the answer.
5. **`hold`**: nothing can start now. The answer is kept as a note for the
   session named on the row.

When nobody runs above the worker any more and the worker cannot continue
either, the session that started it is resumed with the answer if it can be.

`POST /api/v1/console/inbox/workers/{spawn_id}/answer` takes the answer, the
`outcome_id` of the question and an optional
`continue_with: {action, session_id}` that names one of the listed
alternatives. `{"action": "hold"}` records the answer and starts nothing. The
response carries the receipt as `continuation`. A repeated answer sends nothing
and returns the first receipt with HTTP 200. A choice the row does not list is
refused with HTTP 422. An answer that nothing could take, not even as a note,
is refused with HTTP 409 and the question keeps waiting.

A worker that is resumed or started again gets a new record under the same
parent and task. Its earlier record is closed and takes no further result. This
has three effects:

- The prompt ends with the command the worker reports with:
  `preloop sessions complete --session <id> --state clean --summary "..."`,
  where `<id>` is the new record. Only the session of that run may report on
  it, and only while it runs.
- When the worker was started with `--task`, an earlier question of that task
  leaves the Inbox, because the task has a newer run.
- The parent session, if it is still open, gets a note that the worker runs
  again and why, so that it does not start the task a second time. The note is
  written once the prompt that continues the worker was accepted. A prompt that
  is refused leaves no record and no note.

No supervisor process watches a continued worker. Its record ends when the turn
that the answer started ends. If the worker did not report by then, it shows as
ended without a report. If the harness could not start or resume the session at
all, the new record is removed and the earlier question waits again. A resume
that fails this way is replaced once by a new session where one can start.

The machine must match. `preloop spawn` records the host a worker ran on, and a
worker is resumed or restarted only by an agent that was enrolled on that same
host. Hostnames are compared by their first label, so `example-host` and
`example-host.example.com` match. When the hosts differ, or either is unknown,
nothing is resumed or started there and the row says so.

Whoever answers must be allowed to start sessions of that agent. Otherwise the
answer is kept as a note and the row says why.

A resumed or restarted worker runs under Agent Control, with the settings of
the agent's Agent Control plugin and not those of the terminal that first
started it. For Codex this matters: a turn that Agent Control starts uses the
plugin's `codex_sandbox_mode`, which is `workspace-write` without network
access unless you changed it. In that sandbox the worker can edit its
directory, but `preloop sessions complete` cannot reach Preloop, so the
continued worker shows as ended without a report. Its work is still in the
session, which the row links to. The plugin has no setting for network access
alone: `codex_sandbox_mode` set to `danger-full-access`, together with
`codex_allow_full_access`, lets a continued worker report, and gives up the
sandbox for every turn Agent Control starts on that machine.

## Codex and Cursor conductors

Use the spawn wrapper when the harness cannot export environment variables from
SessionStart. It reads the conductor's registered handoff file and sets
`PRELOOP_PARENT_SESSION_ID` and `PRELOOP_SESSION_ALIAS` for the child:

```sh
preloop spawn --alias api-worker -- claude -p 'Inspect the API tests.'
preloop spawn --session "$conductor_harness_session_id" --alias ui-worker -- codex exec 'Inspect the UI tests.'
```

The wrapper uses `CODEX_THREAD_ID`, `CURSOR_CONVERSATION_ID`, or
`PRELOOP_CURRENT_SESSION_ID` to select the current handoff. Use `--session` when
that environment is unavailable. It refuses an unknown session instead of
choosing the newest file, which could belong to another concurrent conductor.
The default alias is `worker` when `--alias` is omitted. It forwards standard
input, output, errors and the exit status and waits for the child; use the
shell's background operator when needed. Children still need registration hooks.

The PreToolUse approval hook adds `preloop_caller_session_id` to Preloop
`send_note` and `list_sessions` calls through `updatedInput`. The server resolves
this harness id only under the authenticated credential's runtime principal.
A session-bound credential always retains its bound session. This field cannot
claim another principal's lineage, and the target alias grants no access.

Every account receives editable `send_note` rules in the Tools console: allow
self and descendants, ask the sender's human for other runs that human can
control, and deny the rest. Approval uses the standard push and email channels,
respecting that human's notification preferences. Async workflows return
`pending_approval`; poll `get_approval_status` with the request id to execute
the approved note. Declined or expired requests deliver nothing. The approval
records the resolved target and scope facts so an alias change cannot redirect it.
