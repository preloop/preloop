# Codex CLI onboarding

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

`preloop agents onboard "Codex CLI"` enrolls Codex, routes model traffic
through the Preloop gateway, and installs native approval hooks. Codex keeps `~/.codex/config.toml` for its own settings.
Agent Control does not write that file.

## Onboard, verify, roll back

```bash
preloop agents discover
preloop agents onboard "Codex CLI"               # Full onboarding
preloop agents onboard "Codex CLI" --level native # MCP and native hooks without model routing
```

Onboarding backs up `~/.codex/config.toml` (`~/.codex/config.json` is only a
legacy fallback) and adds a managed `[mcp_servers.preloop]` entry that points
at the Preloop MCP endpoint. Full onboarding adds hooks to `~/.codex/hooks.json`.
`PreToolUse` evaluates central tool rules, and `PermissionRequest` sends
escalations to Preloop. New accounts auto-approve and record those escalations.
If policy requires a person, answer from mobile, watch, or the web console.
Use `--no-approvals` to skip or remove the hooks in full onboarding.
If those hooks cannot reach Preloop,
see [If approvals cannot reach Preloop](cli.md#if-approvals-cannot-reach-preloop).

```bash
preloop agents status "Codex CLI"
preloop agents validate "Codex CLI"
preloop agents restore "Codex CLI"
preloop agents offboard "Codex CLI"
```

See the [CLI quick start](quickstart-cli.md), [Safety Layer and access
rules](concepts/safety-layer.md) and [Claude Code](clients/claude-code.md) for
the equivalent flow on other agents.

## Newer models

An agent allowed `openai/gpt-6.1-sol` may use `gpt-6.2-sol` as soon as your
subscription serves it. It appears in Codex's `/model` picker without a
refresh. See
[New model releases and blocked models](concepts/subject-scoped-governance.md#new-model-releases-and-blocked-models).

At session start the hook also moves the `model` that onboarding wrote to
`~/.codex/config.toml`, if the gateway offers a newer release of the same
family. It changes that line only, and never one you edited. Codex may already
have read the file, so the new model can start with your next session. If the
lookup fails, nothing changes.

## Choose a ChatGPT subscription seat

When an account model already uses a ChatGPT login, onboarding compares its
seat with the Codex login on this machine. Matching seats reuse the stored
login. If the seats differ, the review shows both masked addresses and
defaults to this machine’s own login. Preloop binds this machine’s model
rows to that seat. To select the stored seat, choose it in the prompt or run
`preloop agents onboard "Codex CLI" --stored-login`.

Preloop remembers the choice for this enrollment. If the local identity
changes, onboarding compares the seats again. If it cannot compare them,
the review says so and uses the existing model routing.

## Agent Control sidecar

Codex has no in-process plugin API for operator messages, so Agent Control
runs as a sidecar:

- package `@preloop-ai/codex-plugin`
- command `preloop-codex-plugin`
- source `runtime-plugins/codex-preloop`
- config `~/.codex/preloop-control.json`

Onboarding installs the package with npm when it is published, or from the
local source directory when that checkout is present. It writes the same
control keys the Claude sidecar uses (`enabled`, `protocol`, `runtime`,
`control_ws_url`, `bearer_token`, and the runtime identity fields). Nothing
Codex-specific is added to that file.

```bash
preloop agents onboard "Codex CLI"
preloop agents validate "Codex CLI"
preloop codex sidecar enable
preloop codex sidecar status
preloop codex sidecar disable
```

`validate` reports `control_config_written`, `control_plugin_installed`,
`control_plugin_verified`, and `control_channel_configured` separately.
`preloop codex sidecar run` execs `preloop-codex-plugin run` against the
control file. It is the command launchd and systemd start.

`sidecar enable` writes HOME and the PATH it was run with (plugin and node
directories first) into the launchd plist or systemd unit, and sends the
sidecar's output to `~/.preloop/logs/<command>-sidecar.log`
(`claude-sidecar.log`, `codex-sidecar.log`). Run `preloop update` to refresh
the installed plugins and drain running user services. The status command
shows installed and required versions, the service state, and the running
version when the sidecar supports maintenance. After moving Node or the CLI
to a different path, run `sidecar enable` again to refresh the service file.
The same commands work with `preloop claude sidecar`.

Offboard removes `~/.codex/preloop-control.json` and the sidecar service.
`~/.codex/config.toml` is restored from the onboarding backup and is not
rewritten by Agent Control.

Flows on a private runner host profile run this onboarded Codex. Keep the
onboarded `config.toml`: its Preloop model provider is how the run's model
calls reach the gateway, and the runner marks them with the flow execution
(see [native profiles](runners/quickstart-linux.md#codex-opencode-and-deepseek-native-profiles)).
A separate `CODEX_HOME` without that provider bypasses Preloop and the run
fails with `gateway_bypassed`.

Codex refreshes its ChatGPT login on its own, even when model traffic goes
through Preloop, and the Preloop gateway refreshes the copy it stores. That
login uses a single-use refresh token, so two holders of one grant revoke
each other when either refreshes with a stale token. The Codex permission
hook keeps both copies on the same lineage, and the session hook
(`SessionStart`) runs the same reconcile before the first model call, so a
login Codex rotated at startup reaches Preloop before the gateway would try
the consumed token. The gateway refreshes 10 minutes before expiry, ahead of
Codex's own 5-minute window. It pushes the local bundle
(`~/.codex/auth.json`, or the macOS Keychain entry when Codex keeps its login
there) when it is newer than the stamp in the local enrollment state. About
every two minutes it also reads Preloop's rotation marker, which carries no
tokens, and when Preloop's copy is newer it writes that bundle back into the
same place Codex reads it. When both copies changed since the last sync, the
one with the later `last_refresh` wins and replaces the other. A pull only
happens when the local login and Preloop's copy name the same ChatGPT
account. A failed push or pull is logged once, leaves the local login and the
stamp as they were, and does not change the permission decision. A host with
no local login never gets one written back. When the hook is not installed, run
`preloop agents sync-credentials "Codex CLI"`; it reconciles in both
directions and prints which one ran.

For headless hosts, a single holder is still the recommendation: import the
login into Preloop, delete the local `auth.json`, and keep
`requires_openai_auth = false` (the default) on the Preloop model provider in
`~/.codex/config.toml`, so only Preloop refreshes the grant.

If the gateway reports that the credentials could not be refreshed, run
`preloop agents sync-credentials "Codex CLI"` first. If the provider has
already revoked the grant on both sides, synchronization cannot repair it.
Run `preloop agents reconnect "Codex CLI"` to sign in and replace only the stored
subscription credential, preserving the enrollment and configuration. After a
separate `codex login`, use `preloop agents reconnect "Codex CLI" --from-local`.
Update the CLI if this command is not in your installed release. Recovery uploads
the bundle to one credential and attaches legacy split model rows to that owner;
it never creates multiple stored copies of the rotating token. The server rejects
recently consumed refresh tokens and stops retrying provider-declared invalid
grants until fresh credentials are supplied. Transient failures remain retryable.
Independent hosts and instances should obtain separate authorization grants;
the hook cannot make concurrent refreshes by independent holders atomic.

To push a Codex login through the API yourself, send `PUT /api/v1/ai-models/{id}`
with `credential_type: "oauth_openai_codex"` and a `credential_payload` in
Preloop's shape, not the key names from `auth.json`:

```json
{
  "access": "<access token>",
  "refresh": "<refresh token>",
  "account_id": "<ChatGPT account id>",
  "expires": 1893456000000
}
```

`access`, `refresh`, and `account_id` must be non-empty strings. `expires` is
the access-token expiry as an integer in epoch milliseconds. The server checks
the payload when you write it and answers 422 with the missing or invalid keys,
without storing anything. `access_token`, `refresh_token`, and `expires_at` are
rejected with a hint that names the expected key, and an `expires` in epoch
seconds or microseconds is rejected too. This is the same shape
`POST /api/v1/ai-models/{id}/credentials/export` returns.
