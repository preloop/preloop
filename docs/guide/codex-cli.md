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

Codex and Preloop each keep a copy of your ChatGPT login. Both copies share one
refresh token, and OpenAI accepts each refresh token once. Whoever renews
second is refused, so Preloop does three things.

**Preloop renews first.** Codex renews five minutes before its access token
expires. Preloop renews its copy once half the lifetime is left, which is five
of the usual ten days, whether or not any model traffic flows. Your machine
then has about five days to pick up the new login before its own copy would try
the used token. While the access token works, Preloop makes at most one attempt
per hour. An attempt that gets no answer counts as unknown and is repeated. A
refused renewal does not end the login: requests keep using the access token
until it expires.

**Your machine and Preloop repair each other.** The Codex hooks compare both
copies at session start, on each prompt and before tool calls. The Codex
sidecar and the runner do the same every minute, so a laptop catches up shortly
after it wakes. A newer local login (`~/.codex/auth.json`, or the macOS Keychain
entry when Codex keeps its login there) is sent to Preloop. A newer login from
Preloop is written to the same place. When both changed, the one with the later
`last_refresh` wins. The comparison reads a marker without tokens about every
two minutes. A login is only written when both copies name the same ChatGPT
account, and a host with no local login never gets one.

**When only you can restore it, it takes one sign-in.** Run `codex login`, then
send your prompt again. That is all: the next prompt sends the new login to
Preloop, also in a session that was already open. The prompt waits up to eight
seconds for that. If Preloop does not answer in time, Codex says that the new login
was not received yet, and the upload goes on in the background: send the prompt
again. A sign-in is needed when
neither copy can be renewed, for example after a laptop slept past the end of
its own access token and Codex then tried the used refresh token.

- The next time you open Codex or send a prompt, it says that the sign-in
  expired and opens the same browser sign-in for you. On a host without a browser,
  or one that keeps no local login, it shows a code to enter on OpenAI's page.
  Send your prompt again afterwards.
- Preloop opens the browser once per expiry, and never from `codex exec`, a flow
  run, a session that another agent started or one controlled from Preloop.
- In the console, open **Settings > Subscriptions** and select **Sign in
  again**. This works from any device and needs permission to edit models. Use
  the ChatGPT account that the subscription belongs to.
- Account owners get one Inbox item and one notice that name how many flows
  wait. Failures that the expired login caused are counted in that item.
- Model requests are answered with `403` and the same instruction meanwhile. It is
  not a `401`, because Codex answers each of those by renewing the login on your
  machine, which spends a single-use token and helps nothing.
- A runner reports Codex as signed out until the login is repaired. Codex runs
  that are routed to it stay queued and start afterwards, within the flow's
  queue timeout. A run that uses a hand-written host profile is not held.

If a machine sleeps for less than about five days, nothing needs to be done.
After a longer sleep, open Codex once the machine is online: the sidecar
usually brings the new login within a minute.

For headless hosts, a single holder is still the recommendation: import the
login into Preloop, delete the local `auth.json`, and keep
`requires_openai_auth = false` (the default) on the Preloop model provider in
`~/.codex/config.toml`, so only Preloop refreshes the grant.

If Codex runs without the Preloop hooks, nothing uploads the new login by
itself. Then run `preloop agents reconnect "Codex CLI" --from-local` after
`codex login`. It replaces only the stored subscription credential and preserves
the enrollment and configuration. Recovery uploads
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
