# Preloop CLI

Command-line interface for managing AI agent policies, approvals, and MCP tools.

## Server compatibility

Core login, onboarding, policy and runner commands can be used with a 1.0.2
server. Features added later still require server support. Review posting and
OpenRouter routing check the server's API schema before sending settings that
older versions would ignore. If a proxy hides `/api/v1/openapi.json`, these
commands explain that support cannot be verified.

Discovery reporting retries a rejected v3 inventory as v2 and identifies evidence
omitted by that downgrade. If the old server lacks the discovery evidence
service, the CLI says the report was not saved and suggests local discovery
without `--report`. The server's advertised version range is informational;
the CLI does not enforce it. See the [local upgrade and compatibility
harness](../docs/operations/upgrade-acceptance.md) for reproducible checks.

## Installation

### Installer (recommended)

macOS / Linux:

```sh
curl -fsSL https://preloop.ai/install/cli | sh
```

Windows (PowerShell):

```powershell
irm https://preloop.ai/install/cli.ps1 | iex
```

For a self-hosted instance, set `PRELOOP_URL` to its console URL:

```sh
curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL='https://preloop.example.com' sh
```

```powershell
$env:PRELOOP_URL = 'https://preloop.example.com'; irm https://preloop.ai/install/cli.ps1 | iex
```

The installer installs the latest published CLI. The server accepts any CLI
at or above 1.0.0 and sets no upper bound, so the binary does not follow the
server version. An unpublished development build still needs a CLI built from
that source. An explicit `PRELOOP_VERSION` overrides the installer default.

See [docs/windows-cli.md](../docs/windows-cli.md) for Defender false-positive
recovery and Git Bash `i686` architecture issues.

### From Source / `go install`

```bash
# Requires a Go toolchain — preferred on Windows when AV flags downloads
go install github.com/preloop/preloop/cli/cmd/preloop@latest

# Or clone and build
git clone https://github.com/preloop/preloop.git
cd preloop/cli
make install   # or: make build && ./build/preloop --help
```

To run a checkout as your everyday `preloop` (for example at
`~/.local/bin/preloop`), use `make install-local`; see
[Installing a dev build](#installing-a-dev-build) below. Never `cp` a build
onto an existing binary.

### Pre-built Binaries

Download the latest release from [GitHub Releases](https://github.com/preloop/preloop/releases)
and verify against the `SHA256SUMS` asset.

## Pi and DeepSeek Harness

Use `preloop agents install-runtime pi` or `preloop agents install-runtime deepseek`
to install and onboard. Existing installations can use
`preloop agents onboard Pi --approvals` or
`preloop agents onboard "DeepSeek Harness" --approvals`.
Both support model routing, MCP, native approvals, and active-session control.
See the [runtime guide](../runtime-plugins/harness-preloop/README.md) for configuration,
custom home directories, offboarding, and supported versions.

## Quick Start

```bash
# Authenticate with a token
preloop login --token <your-token>

# Authenticate with a token and custom API URL
preloop login --token <your-token> --url http://localhost:8000

# OAuth login on a local machine
preloop login

# Create a Preloop account and authenticate the CLI in the same OAuth flow
preloop signup

# OAuth login over SSH or on a headless host
preloop login --headless

# OAuth login against a custom environment
PRELOOP_URL=https://review.preloop.ai preloop login --headless

# Check authentication status
preloop auth status

# List policy versions, newest first
preloop policy list

# Validate a policy file
preloop policy validate my-policy.yaml

# Apply a policy
preloop policy apply my-policy.yaml

# List pending approvals
preloop approvals pending

# Approve a request
preloop approvals approve <request-id>
```

## Commands

### Authentication

```bash
preloop login --token <token>        # Save an API token
preloop login                        # Auto-select loopback or headless OAuth
preloop login --headless             # Force copy/paste OAuth
preloop login --loopback             # Force local loopback OAuth
preloop login --no-runner            # Sign in without offering a runner install
preloop signup                       # Open the sign-up page, then authenticate the CLI
preloop auth login                   # Same as preloop login
preloop auth signup                  # Same as preloop signup
preloop auth logout                  # Revoke this login on the server, then clear local credentials
preloop auth logout --all            # Revoke every session, then clear local credentials
preloop auth sessions list           # List active CLI logins (this one is marked)
preloop auth sessions revoke <id>    # Revoke one CLI login
preloop auth status                  # Show authentication status
preloop auth token                   # Print token for scripting
```

For local browser login, sign in and choose **Allow** (**Authorize CLI** in the Classic console), then return to the
terminal. It waits up to five minutes and prints **Successfully authenticated!**
when the login is saved. If you closed the browser tab, reopen the URL printed
by the terminal before the wait ends.

For headless login, approve in the browser, copy the one-time code, and paste it
at **Authorization code:** in the waiting terminal. The terminal has no input
timeout; the code expires five minutes after approval. Keep the browser tab
open until the terminal reports success. If you lose the code, reopen the URL
and approve again. Without an interactive terminal, use
`preloop login --headless --code <code>` with the same server URL.

The login flow resolves the API URL in this order: `--url`, `PRELOOP_URL`, config file, then the default `https://preloop.ai`.

An interactive login asks whether to install a runner (default no). Skip it with `--no-runner` or `PRELOOP_NO_RUNNER=1`. `preloop runner setup` runs the same step later. Headless login, `--token`, and `PRELOOP_TOKEN` never install a runner.

### Authenticator two-factor sign-in

`preloop auth login` uses browser sign-in, including authenticator or recovery
codes when enabled. Finish both steps in the browser; no terminal code prompt
is required. Passkey-only accounts continue to use a passkey.

### Signing out and revoking a login

`preloop auth logout` posts the stored refresh token to `POST /oauth/revoke`,
which revokes this login's server-side session (its access and refresh
token both stop working), then deletes the tokens stored on this machine.
Other CLI hosts and the console stay signed in. A login made before
per-login sessions existed cannot be revoked on its own; logout says so and
points at `--all`. If the server cannot be reached, the local file is still
cleared and logout warns that this login stays valid.

`preloop auth sessions list` shows every active CLI login of your user with
its host name (sent as `device_name` at login), client and last use.
`preloop auth sessions revoke <id>` revokes one of them, for example a
laptop you no longer have.

To revoke every JWT session for the signed-in user (this host, other hosts,
and the console), run `preloop auth logout --all`. That calls `POST /auth/sessions/revoke-all`,
which increments the user's `auth_generation` so every outstanding access
and refresh token fails the next time it is used. API keys and runner
tokens are not affected.

If the server cannot be reached, `--all` still clears the local file and
prints that other sessions remain valid. The console Account Security page
has the same control as **Sign out everywhere**.

### Policy Management

`preloop policy apply` resolves `${NAME}` in YAML/JSON string values from your
local environment before upload, including with `--dry-run`. Unset variables
stop the command; empty values are allowed. Use `--no-resolve-env` to keep
references literal. The server preserves unresolved references and returns a
warning. `policy diff` uses the same resolution and `--no-resolve-env` option;
`validate` uses the file as written. Dry runs retain the validation endpoint's
read permission and structured diagnostics.

```bash
preloop policy list                    # List policy versions, newest first
preloop policy validate <file>         # Validate a policy file
preloop policy apply <file>            # Apply a policy
preloop policy apply <file> --dry-run  # Preview changes without applying
preloop policy diff <file>             # Compare local vs remote policy
preloop policy export <name>           # Export a policy to file
```

### MCP Tools

```bash
preloop tools list                               # List tools visible to this token
preloop tools describe <tool-name>              # Show schema and description
preloop tools exec <tool-name> --args '{"k":"v"}'
preloop tools exec <tool-name> --args-file ./input.json
```

`preloop tools` talks directly to the MCP endpoint, so the visible and executable tools are automatically filtered by the current token's policy. Agent tokens only see the tools they are allowed to use.

### Codex CLI Agent Control

```bash
preloop agents onboard "Codex CLI"
preloop agents validate "Codex CLI"
preloop codex sidecar enable
preloop codex sidecar status
preloop codex sidecar disable
```

Onboarding installs `@preloop-ai/codex-plugin` (`preloop-codex-plugin`) and
writes `~/.codex/preloop-control.json`. `~/.codex/config.toml` stays
Codex's own file. `preloop codex sidecar run` execs
`preloop-codex-plugin run`. See
[docs/guide/codex-cli.md](../docs/guide/codex-cli.md).

`sidecar enable` writes HOME and the PATH it was run with (plugin and node
directories first) into the launchd plist or systemd unit, and sends the
sidecar's output to `~/.preloop/logs/<command>-sidecar.log`
(`claude-sidecar.log`, `codex-sidecar.log`). Run `preloop update` to refresh
the installed plugins and drain running user services. The status command
shows installed and required versions, the service state, and the running
version when the sidecar supports maintenance. After moving Node or the CLI
to a different path, run `sidecar enable` again to refresh the service file.
The same commands work with `preloop claude sidecar`.

#### Control an existing custom Codex registration

On Linux or macOS, sign in to the registration's Preloop instance. Use the
agent UUID from Agents, the profile's existing Codex home and a private
permission hook JSON file containing that registration's durable agent key.

```bash
export CODEX_HOME="$HOME/.codex-work"
preloop agents control enable "Codex CLI" \
  --agent-id "$AGENT_ID" \
  --credential-file "$HOME/.preloop/work/permission_hook.json"
```

The CLI verifies the key and any Preloop MCP registration in
`$CODEX_HOME/config.toml`, then writes a copy of the key to
`$CODEX_HOME/preloop-control.json` with owner-only permissions. It leaves
approval hooks unchanged. Check **Agent Control online** on the selected
agent before using Talk. Live steering requires a shared Codex daemon in
the same home and a backend that supports custom Codex registrations.

One Codex sidecar service runs per OS user. Keep the same absolute
`CODEX_HOME` for `sidecar enable` refreshes. Before switching profiles or
refreshing a rotated key, finish active turns, run
`preloop codex sidecar disable`, then repeat the command for the intended
home. Disabling the service retains its configuration file.

### Cursor Agent CLI

```bash
preloop cursor                         # interactive TTY passthrough
preloop cursor run "summarize this repo"   # headless capture + estimated usage
```

`preloop cursor` spawns `cursor-agent` with the user's TTY. Interactive
sessions are unchanged and are not captured: Cursor only emits structured
output in `--print` mode. `preloop cursor run` injects
`--print --output-format stream-json`, tees stdout, and POSTs estimated
usage to `/api/v1/usage/ingest`. Runs bill the user's own Cursor account;
Preloop records estimates, not Cursor billing. See
[docs/guide/cursor-cli.md](../docs/guide/cursor-cli.md).

### Copilot CLI

```bash
preloop copilot --model openai/gpt-5
preloop copilot --model anthropic/claude-sonnet-4-5 --provider anthropic
```

`preloop copilot` starts the GitHub Copilot CLI with BYOK environment
variables pointed at the Preloop gateway. A missing binary, credential, or
model alias exits without launching Copilot. `--token` and `PRELOOP_TOKEN`
override the enrolled agent credential. See
[docs/guide/copilot-cli.md](../docs/guide/copilot-cli.md). What Preloop
governs and meters on each Copilot surface (VS Code Chat, this launcher,
private-runner flows, the cloud agent, inline completions) is in
[docs/guide/copilot.md](../docs/guide/copilot.md).

### Usage

```bash
preloop usage import cursor-usage.csv                # Cursor dashboard Usage export
preloop usage import events.json                     # Normalized usage events
preloop usage import cursor-usage.csv --agent-id <id>
preloop usage import export.csv --column-map '{"cost":"Cost to You"}'

# Live / harness events (generic NDJSON, Cursor hooks, or Codex rollouts)
preloop usage hook                                   # stdin; auto-detects format
preloop usage hook --from generic --source my-harness
preloop usage hook --from codex --file ~/.codex/sessions/2026/08/31/rollout-....jsonl
```

`preloop usage import` loads a CSV or JSON file of already-observed spend.
`preloop usage hook` streams or imports conversation events into
`POST /api/v1/usage/ingest`. See
[docs/guide/usage-hooks.md](../docs/guide/usage-hooks.md).

Imported records are labeled as imported, so they are reported separately
from gateway-metered spend and never count against gateway budgets.
Re-importing the same file is safe: duplicates are detected and reported
as skipped. Without `--agent-id`, the account's onboarded agent matching
`--source` is used.

### Approvals

```bash
preloop approval-routes list           # List approval routes
preloop approval-routes list -f json   # Includes both field spellings
preloop approvals pending              # List pending approvals
preloop approvals approve <id>         # Approve a request
preloop approvals deny <id>            # Deny a request
```

Use `preloop approval-routes list` for routing configuration. The deprecated
`preloop approval-workflows list` and `preloop approvals list` still work and
print a warning on stderr. JSON and YAML include both field names during
the transition and return an empty array when there are no routes. Use
`preloop approvals` for pending requests and decisions.

### Needs you (human items)

Questions agents asked you that are still open, or answered but not yet
picked up by a session. Requires an agent credential on this machine
(`preloop agents onboard --approvals`).

```bash
preloop needs                       # this repository's open and answered items
preloop needs --all                 # every repository
preloop needs --count               # status line segment, cached for 60 s
preloop needs --expire              # apply defaults and holds to past-due items
preloop needs ack <id>              # mark an answer as picked up
preloop answer <id> b               # pick option b
preloop answer <id> "after the freeze" <id2> a   # several answers at once
```

`preloop answer` uses your logged-in credential through the normal decision
endpoints, never an item's one-time token.

When the account has human items enabled,
`preloop agents onboard --agents claude-code --approvals` registers
`preloop mcp-bridge` with Claude Code, a local stdio MCP server named
`preloop-ask`. Onboarding reads the setting from the account's approval
readiness. `--human-items` asks for the bridge explicitly: it cannot turn the
feature on for an account that does not have it, and prints why when the
bridge is not installed. Onboarding again after the account setting is turned
off removes the bridge. Its `ask_user` shows the question in a terminal
dialog and in Preloop at the same time; the first answer wins and closes the
other. Onboarding runs a bridge self-test first and changes nothing when it
fails; the session-start hook repeats it and prints the restoring command.
The session-start hook also puts answers nobody picked up yet into the
session's context, each with its `preloop needs ack <id>` instruction.
`preloop needs` filters by the repository's remote, or by a local key (a hash
of the work-tree root) when the repository has no remote.
Set `PRELOOP_ASK_BRIDGE_DEBUG_LOG=<file>` to log protocol events (never
bodies or tokens).

### Agents

```bash
preloop agents discover                 # Interactive discovery; can prompt to onboard
preloop agents discover --json          # Emit safe discovery summaries as JSON
preloop agents discover --inventory     # Offline known-app inventory JSON
preloop agents discover --no-onboard-prompt
preloop agents onboard --all --yes      # Explicitly onboard every runnable agent
preloop agents discover --report        # Report agent and extension inventory (or PRELOOP_DISCOVERY_REPORT=1)
preloop agents onboard                  # Choose agents, then confirm one review
preloop agents onboard --no-report-extensions   # Onboarding sends that report by default; this turns it off
preloop agents enroll openclaw        # Apply managed enrollment for OpenClaw
preloop agents enroll openclaw --dry-run
preloop agents enroll openclaw --yes   # Skip the confirmation prompt
preloop agents enroll hermes          # Apply managed enrollment for Hermes
preloop agents enroll hermes --dry-run
preloop agents install-runtime hermes # Install Hermes locally, then onboard
preloop agents install-runtime openclaw -y --model openai/gpt-5.4
preloop agents install-runtime hermes --skip-install -y  # Onboard an existing install
preloop agents status openclaw         # Show local/remote managed state
preloop agents status hermes
preloop agents pause [agent]           # Pause CLI approval hooks on this machine
preloop agents resume [agent]          # End that pause
preloop agents validate openclaw       # Validate the managed config
preloop agents validate hermes
preloop agents restore openclaw        # Restore the most recent local backup
preloop agents restore hermes
preloop agents offboard openclaw       # Offboard and restore the local backup
preloop agents offboard hermes
preloop agents offboard "Claude Code" --local-only
preloop agents doctor "Codex CLI"
preloop agents offboard openclaw --yes --remove-model no --remove-mcp-servers no
preloop agents offboard openclaw --yes --remove-model yes
preloop agents refresh                  # Rewrite managed model sections from the catalog
preloop agents sync                     # Alias for agents refresh
```

Full onboarding installs supported approval hooks, routes supported models for
spend tracking, and installs a Preloop runner on the host. New accounts
auto-approve and record escalated native calls. Use `--no-approvals` or
`--no-runner` to skip either step, subject to the account's runner policy.

`preloop agents discover` can offer onboarding in an interactive terminal.
With closed or non-terminal stdin, including SSH jobs, pipes and CI, discovery
always skips onboarding, even with `--yes` or `PRELOOP_CONFIRM=1`.
`--no-onboard-prompt` also suppresses onboarding in a terminal. To onboard,
run `preloop agents onboard` interactively. Accepting defaults without a terminal
takes `preloop agents onboard --yes`; `PRELOOP_CONFIRM=1` does the same.
The separate `--unattended` enrollment-token flow retains its explicit authority.
EOF never accepts a prompt default. For a non-interactive preview, use
`preloop agents onboard --dry-run`; it prints plans without onboarding prompts.

The shell installer performs its read-only scan and skips login and onboarding
when stdin is closed or piped, including `curl ... | sh`, unless
`PRELOOP_CONFIRM` explicitly enables unattended setup. The PowerShell installer
also skips interactive setup when console input is redirected or closed.

Before installing an Agent Control plugin with npm, the CLI checks whether the
configured global prefix is writable. If it is not, use a user-level Node
installation, or set an npm prefix you own with
`npm config set prefix <user-owned-directory>` and add its `bin` directory to
PATH (the prefix itself on Windows). Retry onboarding after fixing the prefix.
The CLI keeps npm's configured installation layout so the plugin loader and
service can find the same executable. The existing managed-sidecar fallback
remains available if the npm preflight fails. JSON status includes the prefix
failure code and generic repair guidance without exposing local paths.

Discovery JSON intentionally uses an allowlist: the array retains registered app
`name` values and adds stable `app_id` and `mcp_server_count` fields. Raw
`mcp_servers`, config paths, user-defined names and identities, auth/runtime
details, and drift messages are no longer emitted because they can contain
credentials or personal information. This is a security correction for JSON
consumers; use the count instead of inspecting raw server definitions. `--json`
still skips onboarding prompts, but can perform authenticated enrollment
lookups and local telemetry counting. Root update checks are skipped so they
cannot add an update prompt or notification to the JSON stream.

`preloop agents status <agent> --json` uses the same agent allowlist (`name`,
`app_id`, `mcp_server_count`, and the fixed auth, runtime, onboarding, and
support enums). Local state keeps registered agent name, enrollment id, whether
a config existed, the managed server name, and apply timestamps. Remote state
keeps lifecycle, activity, gateway flags, credential status, and an allowlisted
validation result. Model rows keep identifier and credential status. Env,
headers, auth, config paths, tokens, raw local config, and raw remote config
are omitted. The text status command is unchanged.

Use `preloop agents discover --inventory` for an explicitly offline collection.
The `preloop.inventory.v1` envelope contains a UTC `observed_at`, collector and
detector versions, the fixed scope (`user=current`, `coverage=known-registry`),
`completeness`, per-app `probe_results`, and `apps`. App IDs, evidence kinds,
probe statuses and error codes are fixed values; MCP data consists only of
aggregate config and server declaration counts. Counts are summed across the
supported config files, so alternate files can declare the same server more
than once. Authentication and usage always remain `unknown`.

Inventory inspects supported app config structure and filesystem/runtime
markers. Credential artifacts can be checked with metadata-only stat, but are
never parsed; it performs no auth/keychain queries, provider or enrollment
calls, telemetry, update checks, executable launches, prompts, or file writes.
It requires no Preloop login. It rejects `--report`, `--add`, `--yes`, `--force`,
`--skip-live-validate` and an enabled `PRELOOP_DISCOVERY_REPORT` setting; unset,
`0`, or `false` reporting settings are accepted. `--json` and
`--no-onboard-prompt` are redundant but accepted alongside `--inventory`.
Malformed, unreadable, unknown, or platform-inconclusive probes mark the
inventory `partial` and use safe error codes. Even `complete` describes only
the known registry and supported locations: an empty app list never asserts
that a person or machine does not use AI.

Interactive discovery ends with a row for every discovered agent, including
unchanged enrollments, declined onboarding, and configs whose runtime is missing.
Unchanged rows distinguish MCP-only configuration from model routing and show
native-approval support and the explicit install/repair command. Devin Desktop's
local agent and Devin CLI share the Devin configuration and appear as one agent;
Windsurf is no longer an active discovery target. Existing local enrollments
can still be undone with `preloop agents restore Windsurf` or
`preloop agents offboard Windsurf` (also included in `offboard --all`). VS Code discovery includes the
native Code, Code Insiders, and VSCodium user-profile MCP files.

Gateway validation allows up to two minutes for a model response. A transport
timeout is inconclusive: it preserves the managed gateway configuration and
suggests `preloop agents validate <agent> --live`. It does not establish working
credentials or routing. Failed or inconclusive probes make the batch summary
partial, even when MCP onboarding succeeded.

Managed OpenClaw and Hermes onboarding creates a durable managed credential, backs up the local config, adds or replaces the local MCP config with a managed `preloop` entry, writes a `preloop.control.control_ws_url` contract plus the standalone runtime plugin package name (`preloop-hermes-plugin` or `@preloop-ai/openclaw-plugin`), and may also import existing MCP servers plus rewrite supported model settings to Preloop's OpenAI-compatible gateway. Use `--dry-run` to preview changes first. `preloop agents onboard --all -y` also ensures every discovered OpenClaw/Hermes runtime plugin available to the CLI is installed and verified, including agents that were already onboarded locally.

Interactive `preloop agents onboard` and the handoff from `preloop agents discover` start with an empty agent picker. A named agent or `--agents <id,id>` limits setup to those targets. To enroll all runnable agents in a terminal, use `preloop agents onboard --all --yes`. With closed or piped stdin, set `PRELOOP_CONFIRM=1` and specify the targets on `onboard`. The summary also lists agents previously enrolled from this host that discovery no longer finds.

`install-runtime hermes` and `install-runtime openclaw` use their official
publisher installers to obtain the current runtime and its dependencies. They
require Bash and curl on Linux/macOS; OpenClaw's installer also configures a
user-writable npm prefix. Hermes' published PyPI package can lag current releases,
so it is not used for fresh runtime installs. Pass `--model <gateway-alias>` to
select an existing account model, including on a host with no agent configuration.
Installation may need permission to install operating system dependencies.

The CLI provisions credentials and configuration, and `preloop agents install-plugin <agent>` delegates to the runtime's own plugin marketplace installer. The runtime plugin, not the CLI, owns the long-lived WebSocket connection to `/api/v1/agents/control/ws`, reconnect/backoff, heartbeat and status events, capability advertisement, command receipt, and command execution or message injection into the active agent session. Runtime builds that have not loaded the native Agent Control plugin can ignore the control block safely; MCP firewall and gateway routing can still work, but Agent Control is not enabled. `preloop agents validate` reports `control_config_written`, `control_plugin_installed`, `control_plugin_verified`, and `control_channel_configured` separately so a metadata block is not mistaken for a live control channel.

`preloop agents offboard` undoes the recorded enrollment changes and archives the managed agent in Preloop. The CLI keeps private recovery files on this machine for settings, MCP registrations and hook files. When the installed file still matches, it restores the original bytes, including formatting. When settings have changed, it restores values that still match what onboarding wrote and preserves later edits.

Use `preloop agents offboard "<agent>" --local-only` when disconnected or when the server refuses recovery. This restores the local configuration without fetching a subscription login, archiving the server enrollment or revoking its key. Run regular offboard when connected to finish those steps and to disable or retarget flows. `preloop agents doctor [agent]` inspects local files and offers `--clean` for identifiable orphaned entries. Without a local record, preferences such as telemetry and Bedrock selection may belong to the user and are preserved.

When model removal is requested for a Claude Code or Codex subscription, hand-back restores the current login to the active local credential store. Keeping the models leaves the credential in Preloop. If required credential recovery fails, offboarding stops and keeps the remote credentials and local enrollment state for retry. A failure during later cleanup also keeps a retry checkpoint; success is reported only when all requested steps finish. Cleanup of account-level resources is controlled separately:

- `--remove-model ask|yes|no` controls whether an eligible AI model should also be removed from Preloop
- `--remove-mcp-servers ask|yes|no` controls whether eligible MCP servers should also be removed from Preloop

Both flags default to `ask`. With `--yes` alone, the CLI skips the main offboard confirmation but keeps eligible AI models and MCP servers unless you explicitly opt into removing them. Shared resources are protected automatically:

- Offboard lists flows that target the agent or select its models, including aliases sharing a subscription. Choose `--flow-action cancel|keep|disable|retarget`. For unattended retargeting supply the replacement IDs with `--target-agent` or `--target-model` as applicable. `--remove-model no` keeps every model for all four choices.
- MCP servers are kept if they are still referenced by another managed agent
- Recently active shared resources are also skipped

`preloop agents refresh` (alias `sync`) re-fetches the authorized model list and rewrites only the managed model sections of onboarded agent configs. Selection, credentials, MCP config, and local backups are preserved. Claude Code family pins are only moved to a newer alias when the provider's live model list confirms it; when the list cannot be fetched, the current authorized pin is kept and the refresh diff explains why.

### Supervise worker processes

From an enrolled conductor, launch a headless worker on Unix:

```bash
preloop spawn --alias review --harness codex -- codex exec "Review the release checks"
preloop sessions tree
preloop sessions wait --children --until attention --timeout 15m
preloop sessions stop review --reason "Review finished elsewhere"
```

Inside the worker, declare the outcome before exiting:

```bash
preloop sessions complete --state clean --summary "Release checks reviewed" --pr https://github.com/example/project/pull/42
```

Use `--state needs_owner --question "..."` for a decision or `--state failed`
with a summary for a failure. The parent receives a note on exit. A worker
that Preloop resumed or started again after a person answered its question
reports with `--session <id>`, using the id its prompt names. Wait returns
0 when all selected children exit, 2 when it finds a child needing attention,
and 124 on timeout. `--no-supervise` passes the parent and alias to the child
without starting a supervisor. Against a server without supervision (the
spawn route answers 405 or the router's 404), `preloop spawn` prints a notice
and starts the worker that way, so it still registers as a child with its
alias. Update the server and enrolled hooks before using supervision.

For an SSH launch, call `preloop spawn --prepare-remote --alias <name> --harness <kind>`
on the enrolled controller. The JSON returns the spawn ID, alias, parent
session ID and a one-use `ticket`. Transfer the ticket securely to
`PRELOOP_SUPERVISOR_HANDOFF` on an enrolled destination in the same account
and start `preloop spawn --harness <kind> -- <command>` there. The handoff
expires 15 minutes after preparation. The remote supervisor exchanges it for
a separate child claim ticket before launching the process. Use
`--no-supervise` for local lineage without a supervisor.

### Operator notes

```bash
preloop notes send --agent <agent-id> "Deploy to eu-west-1, not us-east-1."
preloop notes send --session <session-id> "Stop refactoring the tests, ship the fix."
preloop notes send --execution <execution-id> "The deadline moved to Friday."
echo "Use the staging cluster in eu-west-1." | preloop notes send --agent <agent-id>
preloop notes send --agent <agent-id> --expires-in 2h "Skip the staging rollout."
preloop notes send --agent <agent-id> --json "Use eu-west-1."
```

`preloop notes send` posts one note to `POST /api/v1/operator-notes`, which
delivers it at the agent's next turn boundary. Name exactly one target:
`--agent` steers the agent's current session, or the next one it opens when
none is live, `--session` steers that conversation only, and `--execution`
is resolved server side to the session the flow execution runs on. Naming
none or naming two is refused locally, before any request.

The body is the argument. With no argument it is read from standard input,
so a note can be piped or written in a heredoc, and a multi line body is
sent as written. `--expires-in` takes a Go duration and overrides the
server's 24 hour default. `--json` emits the note id and the target and
nothing else. A refusal prints the server's own reason, including the
"target not found" and rate limit cases, and exits non-zero.

Sending a note needs the `control_managed_agent` permission, the same one
that lets you stop the agent, and every note is written to the audit trail
with its author. Reading and cancelling notes stays in the console and the
API for now. See [docs/guide/operator-notes.md](../docs/guide/operator-notes.md).

### Session search

```bash
preloop sessions search "rolling restart"
preloop sessions search '"rolling restart" -staging'     # phrase, with an exclusion
preloop sessions search kubectl or helm                  # alternation
preloop sessions search kubectl --from 2026-09-01 --to 2026-09-15
preloop sessions search kubectl --limit 120              # pages past one request
preloop sessions search kubectl --json | jq -r '.results[].runtime_session_id'
```

`preloop sessions search` calls `POST /api/v1/runtime-sessions/search`, the
ranked keyword search over recorded session content: model calls, tool calls,
transcript messages, operator notes and session summaries. The body is a POST
so the query text stays out of proxy and access logs. Nothing about the query
is interpreted by the CLI, so the same words return the same answer here and
in the console.

Default output is one block per session: the session id and the source
type/id you already type, the reference and title when set, when it ran, why
it matched (how many chunks, the fused score) and each matching turn with its
timestamp. `<mark>` markup from the server's headline generator is stripped in
that view and kept in `--json`.

`--json` writes each response page exactly as the endpoint sent it, one
document per page, so it can be piped into `jq`. Every note the human reader
needs goes to standard error instead: a degraded ranking mode (asking for
`--mode semantic` on a deployment that cannot rank semantically), how far the
corpus is indexed, and the result count. That keeps the piped payload a clean
document while a human still sees that coverage was partial.

`--limit` is the total number of sessions to retrieve and `--page-size` how
many per request (at most 50, the server's cap); a `--limit` above the page
size is paged by offset automatically.

Exit status is what a script branches on: `0` when something matched, `2` when
the search ran and matched nothing, `1` when it could not be answered. An
endpoint failure prints one sentence, never a server stack trace. Searching
needs the `view_runtime_sessions` permission.

### Models

```bash
preloop models sync                     # Pull newly released provider models into the catalog
preloop models sync --provider anthropic
preloop models sync --dry-run           # Report what would be added without writing
preloop models smoke azure/chat-prod    # Send one tiny chat completion through the gateway
```

`preloop models sync` calls `POST /api/v1/ai-models/sync` so newly released provider models enter the account catalog from credentials already stored on existing models. Then run `preloop agents refresh` to push those models into onboarded agent configs.

`preloop models smoke <model-alias>` sends one small chat completion to `/openai/v1/chat/completions` and prints the HTTP status, latency, prompt/completion/total tokens and the usage row id the Cost page counts (from the `X-Preloop-Usage-Id` response header). It exits non-zero on an error status. Flags: `--prompt`, `--max-tokens`, `--timeout`, `--json`. Provider setup guides: [Amazon Bedrock](../docs/guide/providers/bedrock.md), [Azure OpenAI](../docs/guide/providers/azure-openai.md).

### Flows

```bash
preloop flow trigger <flow-id-or-name>
preloop flow trigger nightly-review --payload '{"ref":"main"}'
cat event.json | preloop flow trigger nightly-review --payload -
preloop flow trigger nightly-review --wait --timeout 30m
preloop flow trigger nightly-review --runner local
```

Inspect flows and manage stored execution content. The show and list commands
accept `--json`. Cleanup always prints JSON.

```bash
preloop flow show <flow-id-or-name>                          # configuration summary
preloop flow verification show <flow-id-or-name> [--json]
preloop flow verification apply <flow-id-or-name> --file <file|-> [--dry-run]
preloop flow executions list [flow-id-or-name] --limit 25 --status failed
preloop flow executions show <execution-id>                  # status, timing, tokens, cost
preloop flow executions cleanup <execution-id> [--confirm <token>]
```

Use `flow verification show --json` to export the [publication checks](../docs/guide/flows/automated-issue-implementation.md#edit-verification-commands)
of a saved profile. Edit the command lists and path rules, then use `apply`
with `--dry-run` to check the file and revision before saving. Applying changes
requires permission to edit flows.

Sign in as the primary account owner and run `flow executions cleanup`
without flags to preview a finished execution. Check what will remain.
Passing the preview token with `--confirm` within ten minutes permanently
removes the selected content, including recovery data and the saved result.
Published reviews and commit statuses remain. Save the returned receipt.

`flow executions show` reads `GET /api/v1/flows/executions/{id}` and its
`/metrics`; with `--json` it prints `{"execution": ..., "metrics": ...}`
(`metrics` is null when the server does not return them).

Read-only review flows can have Preloop post the validated review and a
commit status on the pull request:

```bash
preloop flow review-posting show <flow>                     # on/off, mapping, prerequisites
preloop flow review-posting enable <flow> --state pass=success --state fail=failure
preloop flow review-posting set-states <flow> --state fail=error --incomplete-state error
preloop flow review-posting disable <flow>
preloop flow review-posting status <execution-id>           # publication record
preloop flow review-posting publish <execution-id>          # publish again, no model run
```

See [Review and status posted by Preloop](../docs/guide/flows/restricted-ci.md#review-and-status-posted-by-preloop).

In CI (stdin is not a TTY) the command waits by default and streams
execution logs to stdout. The same logs remain in the console execution
view. Exit status is non-zero on FAILED, STOPPED, or TIMEOUT. Auth is
`--token`, `PRELOOP_TOKEN`, or the saved login. See
[docs/guide/flows/ci-trigger.md](../docs/guide/flows/ci-trigger.md).

For inbound webhooks, rotate the ingress credential and capture its new URL:

```bash
preloop flow webhook-secret rotate <flow-id-or-name>
preloop flow webhook-secret rotate <flow-id-or-name> --json
```

The new secret is shown once. Rotation invalidates the previous URL immediately
and requires `edit_flows` permission. Flow reads return only secret status, a
hint and the last recorded rotation time; existing saved URLs continue to work
until the secret changes. See [Webhook triggers](../docs/webhook-triggers.md).

### Version

```bash
preloop version                        # Show version info
preloop version --check                # Check for updates
preloop update                         # Install the latest eligible CLI, including RCs
preloop update --pre                   # Also include published alpha and beta releases
preloop update --version 1.2.3-beta.1  # Select an exact published version
preloop update --check                 # Print current vs latest and exit
preloop update --yes                   # Install without prompting
```

The default update channel includes stable releases, release candidates, and other
prereleases except alpha and beta. Each offer requires published CLI binaries
for all supported platforms and the checksum manifest. The connected instance
limits offers to its supported CLI range, including explicit version selections.

`preloop update` downloads the GitHub release asset for this OS/architecture
(the same URL as `scripts/install-cli.sh`) and replaces the current binary
in place. After an update, the installed CLI refreshes and restarts an existing
runner service, including with `--yes`. Updates preserve the saved login,
profiles, account selection and agent enrollment. Run `preloop runner setup`
to install a runner or `preloop agents onboard` to change agent enrollment.
Installing a release without a TTY requires `--yes`.

An update also checks installed runtime plugins when the CLI is current.
The CLI release bundles its Claude, Codex, OpenCode and harness packages.
Node and npm must be available to install dependencies. Claude and Codex
services pin an absolute plugin entry. Status shows the installed and loaded
paths and any other npm installations. Updates redirect recognized npm bin
links in user-owned home prefixes, including stale links. The plugins move
from global npm installations to versioned directories under
`~/.preloop/runtime-plugins/`. OpenCode, Pi, DeepSeek and OpenClaw load
updated plugins on their next launch.

A running Claude or Codex service stops accepting new turns during its
restart. The replacement announces the native session IDs it can resume.
After 30 seconds, interactive updates offer to keep waiting. With `--yes`
or without a terminal, busy services resume accepting turns and the update
reports how many are outstanding. Rerun `preloop update` later. For a
legacy service that cannot report its workload or hand over session IDs,
finish any active conversations and confirm the first restart interactively.

User sidecars check for updates at startup and when the server advertises
a minimum plugin version. Set `sidecar.auto_update: false` in personal
configuration to disable unattended installs. A machine with a Preloop
managed configuration defaults to disabled. Administrators can opt in with
the following entry in the managed YAML file.

```yaml
sidecar:
  auto_update: true
```

The daily update notice asks whether to upgrade when stdin is a
TTY and the binary is writable.

#### Version check-in data

The CLI checks in with `preloop.ai` for update notices. The POST body includes
`client_id` (a random installation ID), `version`, `os` and `arch`. Optional
`metadata` includes `first_run: true` when the CLI creates the installation ID
and `cmd_<category>` counts for top-level commands, without arguments or
command contents. The CLI also sends `User-Agent` with its version and
platform, and `X-Client-Version` with its version.

- If the saved server URL points to `preloop.ai` or one of its subdomains, the
  body also includes `preloop_url` and, when signed in, `token_fingerprint`
  (the first 16 hex characters of the access token's SHA-256 hash). The
  `Authorization` header carries a bearer token only if the saved cloud URL
  and check-in endpoint share the same scheme, host and port.
- For a self-hosted server, the CLI sends its address to `preloop.ai` as
  `preloop_url` and sets `self_hosted: true`. The address contains only the
  scheme, host and any port. The check-in omits userinfo, path, query, fragment,
  token fingerprint and the `Authorization` header.
- If the saved URL is missing or invalid, the body omits `preloop_url`,
  `self_hosted` and `token_fingerprint`.

The server has its own check-in with `preloop.ai`. Its POST body includes
`instance_uuid` (a random instance ID), `version`, `edition` and `metadata`.
An Enterprise server also sends `product_version`, its Enterprise release.
The metadata holds only the fields named here. It can include `version_check`
(`latest_version`, `update_available`, `update_url`, `changelog_url` and
`checked_at`) and the timestamp recording delivery of the install marker
(`install_completed_emitted_at`). It also includes
`install_completed: true` until the marker is first delivered, with
`install_started_at` and `install_completed_at` when supplied by the installer,
and `ci: true` when the server runs in CI.

Set `PRELOOP_DISABLE_TELEMETRY=true` or the legacy `DISABLE_VERSION_CHECK=true`
in the CLI process environment to disable its check-ins and update notices.
Setting either variable on the server disables only the server check-in.

For a local build with bundled npm packages, run `make runtime-packages`
before `make build` or `make install-local` in the CLI directory. Plain Go
builds use the committed pins and fetch missing packages from npm on update.

A dev build made with `make build` reports the `git describe` form
(`v0.15.0-678-g5c9e8bc3`, N commits past the last tag). That counts as newer
than the `0.15.0` release: `preloop update --check` prints
`newer than latest release` and the daily notice stays quiet. Real
prereleases (`0.15.0-beta.1`, `0.15.0-rc1`) still count as older than the
release.

### Self-hosted runner

```bash
preloop runner fg --labels local     # Foreground: register, heartbeat, lease jobs
preloop runner fg --concurrency 4    # Hold four executions at once (default 2)
preloop runner setup                 # Offer or install the service after login
preloop runner enable                # Install launchd / systemd / scheduled task
preloop runner disable                  # Remove the service
preloop runner disable --delete [--force]   # ...and delete the runner on the server
preloop runner rotate-token             # New runner token, service restarted
preloop runner start|stop|restart|status
```

Runner setup asks whether Preloop should ask you before it runs a flow on
your machine. The choices are `ask_me` (default: each flow waits for your
approval), `always` (flows run without asking), and `never` (no flows run
here; your own sessions still work). For unattended setup:

```bash
preloop runner setup --yes --flow-execution-consent=ask_me
```

The flag also works with `runner fg` and `runner enable`. Personal setup
stores `runner.flow_execution_consent` in `~/.preloop/config.yaml`. This
initial choice is sent when the runner registers; later restarts preserve
changes made in the console. An explicit foreground flag updates the setting.

MDM installations can deliver this YAML to the managed configuration file:

```yaml
runner:
  flow_execution_consent: ask_me
```

Default locations are `/Library/Application Support/Preloop/managed-config.yaml`
on macOS, `/etc/preloop/managed-config.yaml` on Linux, and
`%ProgramData%\Preloop\managed-config.yaml` on Windows. Set
`PRELOOP_MANAGED_CONFIG` to select another file. Managed consent overrides the
personal choice; a conflicting flag or invalid managed value stops setup.
Deliver the file with administrator write permissions. Managed configuration
is read again on each runner start; it does not provide device attestation.

`preloop runner fg` opens a durable WebSocket to the configured server,
leases executions whose runner pool matches this runner's id, name, or
labels, streams logs, and honors halt. Ctrl-C unregisters. Persist the
runner id and token in `~/.preloop/runner.json`.

One runner runs several executions at once. Each job gets its own
workspace, log stream and halt, so stopping one execution leaves the
others running. The number of slots comes from `--concurrency`, then
`PRELOOP_RUNNER_CONCURRENCY`, then `runner.concurrency` in
`~/.preloop/config.yaml`, then the default of 2 (maximum 32):

```yaml
runner:
  concurrency: 4
```

The account owner also sets a ceiling per runner on the console Runners
page. A process that asks for less than the ceiling gets less; asking for
more than the owner allows does not raise it.


### Native approval hooks and central policy

Onboard Claude Code, Cursor, or Codex CLI with `--approvals` to install the
supported native permission hooks. **Compatibility change:** installed hooks
now send locally allowed calls to Preloop for native-rule evaluation. Local
deny stays deny without a network request. A local allow with no matching
central rule remains allow without a human prompt; a matching native rule can
deny it or require approval. Existing Cursor safe-read and workspace policies
supply client context and no longer bypass central rules.

If Preloop is unavailable, the credential is missing, or a remote approval
expires, the hook denies the call. Claude/Cursor no longer fall back to a local
prompt, because it cannot enforce the central rule. The existing hook-command
`--fail-open` flag explicitly allows transport failures/timeouts and HTTP 5xx
unavailability. Missing credentials, HTTP 4xx (including authentication and rate
denials), malformed responses, and returned server/human/policy denials or
approval expiry stay closed.

#### Pausing approvals while Preloop is unavailable

When the approval service is down, every fail-closed deny message names the
way out right after the error: `preloop agents pause`. It pauses the CLI
approval hooks (Claude Code, Codex CLI, Cursor, Copilot CLI, Devin) on this
machine for 1h by default (`--for 30m`, maximum `24h`), for all of them or for
one (`preloop agents pause "Codex CLI"`). While paused the hook skips the
permission-check call and answers with no decision, so the agent's own
permission prompts apply; Devin, whose hook requires a verdict, is approved.
The hook prints `Preloop approvals are paused until <time>` to stderr. Codex's
background credential sync may still contact Preloop. Agent config files are
not touched. The pause is stored in `~/.preloop/approvals-pause.json`, ends on
its own, and `preloop agents resume [agent]` ends it early. `preloop agents
status <agent>` shows an active pause. Runtime-plugin harnesses (OpenCode, Pi
and others) do not read the pause yet. Paused calls are not audited by Preloop. Flow runs with
`--require-flow-credential` ignore the pause and stay governed.

The server governance setting `native_tool_approvals=off` disables automatic
human escalation, while matching native rules still apply. Offboarding removes
the installed approval hooks and their credentials.

New installs get a 24-hour wait budget, covering the maximum workflow duration even
when an agent or native rule selects a different workflow from the account
default. The server returns as soon as it decides or the workflow expires. The
HTTP timeout adds 15 seconds; the host hook deadline adds 30 seconds. Re-onboard
existing hooks to refresh credentials and hook command deadlines. Re-onboarding
preserves an existing wait budget and does not raise it to 24 hours. Any
`timeout_seconds` in `(0, 86400]` in
`~/.preloop/agents/<agent>/permission_hook.json` is kept, including older
account-workflow snapshots. To raise the budget, set `timeout_seconds` in that
file (86400 for the current ceiling) and re-onboard so the host deadline matches.
A shorter budget can deny before a longer workflow completes. Host-enforced
limits and proxy timeouts can still cut a request short. OpenCode plugin
onboarding retains its separate account-workflow timeout configuration.

**Repository context.** When the hook event's cwd is inside a git work tree, the hook resolves the toplevel, the `origin` remote, and the path of cwd relative to the toplevel, within 500 ms, and sends that as `repository`. A timeout or any git error omits the field. No `origin` remote is recorded as `no_remote`. A directory outside a work tree records nothing. The value is an observation of the hook cwd, not of tool arguments, and it does not change policy evaluation. Linked worktrees report the worktree toplevel. Only `origin` is read. Strings are bounded to 512 bytes, and the remote is normalized to `host/owner/repo` with credentials removed. See [Tool configuration and approval route](../docs/architecture/approvals.md).

Coverage follows the host's actual hook events: Claude Code uses `PreToolUse`,
and `PermissionRequest` for the prompts it raises itself in any permission mode.
That second hook waits as long as the approval route allows, never takes an
allow rule as an answer, and returns no decision when nobody answers.
`--no-claude-prompts` leaves it out; `agents status` shows whether it works.
`preloop agents approvals enable "Claude Code"` adds only the missing hook to a
connected agent and keeps its key and model. See
[Claude Code](../docs/guide/clients/claude-code.md#prompts-claude-code-raises-itself-permissionrequest-hook).
Cursor uses `beforeShellExecution`, `beforeMCPExecution`, and `preToolUse`, with
deduplication only while the corresponding dedicated hook is installed. Cursor
invocations of Claude's third-party hook remain separate: onboard Cursor itself
to govern those calls. Codex installs both `PreToolUse` and `PermissionRequest`.
Its pre-tool check
uses `evaluation_phase=pre_tool_use` without claiming a local policy allow:
central rules may deny or require approval, while no matching rule adds no
prompt. A central allow returns neutral `{}`, leaving Codex's own permission
checks intact. `PermissionRequest` independently routes any native host prompt
through Preloop. When both a central rule and the host require approval, two
separate approval gates can appear. The documented PermissionRequest event has
no `tool_use_id`, so no approval is cached or reused across those events.

Current [Codex hook documentation](https://developers.openai.com/codex/hooks/)
covers shell/unified exec, `apply_patch`, MCP, and most local function tools.
Hosted tools and specialized paths can be outside coverage; `write_stdin` does
not run a fresh pre-tool hook for an existing session. Re-onboard existing Codex
installations to add PreToolUse, and install a backend supporting the new phase
before upgrading the hook configuration. These guarantees require the host to
run and honor its trusted hooks; an operator who removes or bypasses them opts
out.

Re-onboarding OpenClaw/Hermes preserves valid operator approval enable/fail-open
settings and 30–86400 second wait caps, while refreshing tokens, identity, and
endpoints. Invalid old values are not copied into the new configuration.

## Configuration

The CLI stores configuration in `~/.preloop/config.yaml`:

```yaml
access_token: <your-access-token>
refresh_token: <your-refresh-token>
api_url: http://localhost:8000
```

### Global Flags

All commands accept these flags:

- `--token <token>` - Override the access token for this invocation
- `--url <url>` - Override the API base URL for this invocation
- `--profile <name>` - Use a named profile from the config file
- `--account <slug>` - Act in one of the profile's stored accounts
- `--verbose` / `-v` - Enable verbose output

### Environment Variables

- `PRELOOP_TOKEN` - Override the access token
- `PRELOOP_URL` - Override the API base URL
- `PRELOOP_PROFILE` - Profile to use when `--profile` is not given
- `PRELOOP_ACCOUNT` - Account to use when `--account` is not given

### Resolution Priority

Authentication and URL resolution use these rules:

1. Token: `--token`, then `PRELOOP_TOKEN`, then the config file.
2. API URL: `--url`, then `PRELOOP_URL`, then the config file, then `https://preloop.ai`.

Profiles, per-account sessions, `preloop accounts` and the commands gated on
server capabilities (`subaccounts`, `share`, `tags`, `access`) are described in
[docs/guide/accounts-and-profiles.md](../docs/guide/accounts-and-profiles.md).

## Development

### Prerequisites

- Go 1.22 or later
- Make

### Building

```bash
# Build for current platform
make build

# Cross-compile for all platforms
make build-all

# Run tests
PRELOOP_DISABLE_TELEMETRY=true make test

# Format code
make fmt

# Run linter
make lint
```

The `Discovery platform parity` workflow runs discovery, profile and harness
inventory, report builders, and unattended enrollment fixtures on Linux and
macOS when selected by CI. The scheduled nightly adds Windows discovery
parity, both Windows CLI test shards, and Windows security tests. The parity
workflow downloads dependencies before compiling offline, then runs the
test binary with external networking blocked (Linux network namespace, macOS
sandbox, or Windows Firewall). Loopback HTTP fixture servers remain available.
Telemetry is disabled on all three runners.
An isolation test requires the OS to reject an external documentation address
with a policy or namespace error, while allowing a loopback connection.

When registering an app or changing its config locations, update
`internal/cmd/testdata/discovery-platform-paths.json`. Every app needs an explicit
entry for `darwin`, `windows`, and `linux`: an expected home-relative path, or an
`unsupported_reason` with no path or platform declaration. Native locations are
checked independently of fallback paths, including through the ordinary
discovery resolver on each OS runner.

### Installing a dev build

The only sanctioned way to update a local dev CLI is:

```bash
make install-local                      # build, then install(1) to ~/.local/bin/preloop
make install-local BINDIR=/opt/bin      # or PREFIX=... ; INSTALL_MODE=555 for a read-only file
```

Never `cp build/preloop ~/.local/bin/preloop`. `cp` writes into the existing
file's inode, and on macOS the next exec of that binary is killed with
`SIGKILL (Code Signature Invalid)` because the kernel's cached signature no
longer matches the bytes. `install(1)` unlinks the target and creates a new
file, which is what keeps the signature cache valid.

Never `go build -o ~/.local/bin/preloop` either. It skips the version
ldflags, so the binary reports the compiled-in fallback version (`0.15.0`
today) and is indistinguishable from the release to the update check, and it
replaces the file even when the target is read-only.

On macOS dev machines, guard the installed binary:

```bash
chmod a-w ~/.local/bin/preloop          # or: make install-local INSTALL_MODE=555
```

A read-only target still installs (unlinking needs directory write access,
not file write access), a stray `cp` fails with "Permission denied" instead
of corrupting it, and `preloop update` honours the guard: it checks whether
the binary is writable and stays silent (or, when invoked directly, refuses)
rather than replacing a dev build with the release. `make install-local`
recreates the file with `INSTALL_MODE` (default 755), so re-apply the
`chmod` afterwards or install with `INSTALL_MODE=555`.

### Project Structure

```
cli/
├── cmd/
│   └── preloop/
│       └── main.go          # Entry point
├── internal/
│   ├── api/
│   │   └── client.go        # HTTP client for Preloop API
│   ├── config/
│   │   └── config.go        # Config management
│   ├── cmd/
│   │   ├── root.go          # Root command
│   │   ├── auth.go          # auth login/logout/status
│   │   ├── policy.go        # policy validate/apply/diff/export/list
│   │   ├── tools.go         # tools list/describe/exec
│   │   ├── approvals.go     # approvals list/pending/approve/deny
│   │   ├── cursor.go        # cursor-agent launcher + usage capture
│   │   ├── version.go       # version command
│   │   ├── update.go        # update command
│   │   ├── flow.go          # flow trigger
│   │   ├── flow_review_posting.go # flow review-posting
│   │   └── runner.go        # self-hosted runner daemon
│   ├── mcpclient/
│   │   └── client.go        # Minimal MCP HTTP client
│   └── version/
│       ├── check.go         # Daily version check logic
│       └── update.go        # In-place GitHub release installer
├── go.mod
├── go.sum
├── Makefile
└── README.md
```

## Offline managed hook export

`preloop agents managed-config claude-code --output ./review-bundle --platform linux --cli-path /opt/preloop/bin/preloop --timeout 300`
exports a secret-free Claude Code PreToolUse overlay, versioned manifest and
preview. It supports macOS, Windows and Linux targets and performs no enrollment,
installation, credential/config discovery, telemetry or network work. Per-device
credentials are a separate prerequisite and app behavior remains unverified.
See the [Claude Code rollout guide](../docs/guide/clients/claude-code.md#export-a-managed-hook-overlay).

## License

Apache License 2.0. See `../LICENSE`.
