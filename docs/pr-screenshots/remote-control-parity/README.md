# Remote control parity: Talk window

Captured from the real `agent-talk-view` with synthetic API responses on local
Vite servers, dark theme, 720×900. Before is `origin/main`; after is this
branch. No deployed environment or model provider is used. The same live
state is fed to both: a running turn that edited `scripts/release.sh`, with one
prompt queued. Composer crops are outlined in orange.

From `frontend`:

```sh
PRELOOP_DISABLE_TELEMETRY=true node scripts/capture-remote-control-talk.mjs http://127.0.0.1:5298 before
PRELOOP_DISABLE_TELEMETRY=true node scripts/capture-remote-control-talk.mjs http://127.0.0.1:5297 after
# add the output dir and `offline` as arguments 4 and 5 for the offline state
```

| What to look at | Before | After |
| --- | --- | --- |
| Whole window: the edit shows as a per-file diff above the composer | ![before](before-talk.png) | ![after](after-talk.png) |
| Composer: model and mode pickers, Stop always shown, queued prompt with cancel, attach button | ![before](before-composer.png) | ![after](after-composer.png) |
| Offline agent: the reason is shown, the message is queued, Stop is disabled | ![before](before-composer-offline.png) | ![after](after-composer-offline.png) |
| Offline agent, whole window | ![before](before-talk-offline.png) | ![after](after-talk-offline.png) |

After-only captures of new UI (no before state exists), from
`node scripts/capture-remote-control-cards.mjs http://127.0.0.1:5297`, which
mounts the real `session-approval-card` and `session-tool-card`:

| What to look at | After |
| --- | --- |
| Inline approval for an agent that reports `approval_scope_session` and `approval_scope_always`: Allow once / Allow for this session / Always allow (before, this was a single Approve) | ![after](after-approval-scopes.png) |
| A stored `Edit` call in the thread renders its `old_string`/`new_string` as a diff without expanding (before, only the raw arguments JSON behind "Arguments & result") | ![after](after-stored-edit-diff.png) |
