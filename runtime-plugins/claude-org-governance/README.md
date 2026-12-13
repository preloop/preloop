# Preloop organization plugin for Claude Code

Source of the `preloop` and `preloop-strict` plugins that an organization's
owners enable on every seat from claude.ai (organization managed settings).
CI publishes them to the public marketplace repository
[`preloop/claude-plugins`](https://github.com/preloop/claude-plugins); seats
clone that small repository, not this one. Epic #2872, issue #2863.

The hooks are shell scripts with PowerShell twins. There is no JavaScript
runtime on a typical developer machine and Claude Code does not offer one to
command hooks, so nothing here needs node, python, jq, git or openssl. The
TypeScript Agent Control sidecar lives next door in `../claude-preloop` and is
unrelated.

## What it does on a seat

| Event | What runs | Network |
|---|---|---|
| SessionStart (`startup`, `resume`) | Shows the organization's notice once (as `systemMessage`), then starts the inventory job detached | None in the hook |
| PreToolUse (`Skill`, `SlashCommand`, `Agent`, `Task`, `mcp__*`) | Looks the invoked skill, command, subagent or MCP server up in the cached decision set | None |
| UserPromptExpansion | The same check for a typed slash command (these never reach PreToolUse) | None |
| ConfigChange (`skills`, `user_settings`, `project_settings`) | Starts the inventory job, at most once per 60 s | None in the hook |

The detached inventory job claims a device token once (`POST
/api/v1/claude-org/devices/claim` with the organization enrollment key),
lists skills, commands, subagents and plugins, posts a
`preloop.plugin-report.v1` report, stores the policy and, when the revision
changed, the decision set (`decisions.tsv`). When the server answers
`bootstrap: start`, it runs the bootstrap starter (below).

Every script first checks for a permitted `url` and an enrollment key.
It then checks whether the CLI layer is enrolled (`~/.preloop/org-bootstrap/state.json`)
and its `plugin_hook` and `binary_size` still match the binary (otherwise the
script asks the binary with `preloop agents plugin-hook probe` and uses it only
on the exact answer, so a rolled-back CLI without the engine falls back to the
shell layer) and, if so, `exec preloop agents plugin-hook <event>` with stdin
passed through. The CLI engine gives the same answers as the shell layer on
`tests/fixtures/contract/pre-tool-use-truth-table.json`, makes no network call
in PreToolUse, and refreshes the policy and decision set in a detached
process from SessionStart; for PreToolUse, an attended `preloop agents onboard` hook already
exists in settings (then it leaves the decision to it).

### Hooks the organization block registers itself

Claude Code applies the organization's claude.ai settings after it has
loaded plugins. Plugin hooks therefore miss headless runs (`claude -p`), the
first session of a fresh container (the plugin installs in the background and
needs `/reload-plugins`) and seats whose `~/.claude/plugins` is read-only.
Hooks written into the managed settings run in all three cases (checked
with Claude Code 2.1.332 against a Team organization). The composed block
therefore registers SessionStart, PreToolUse, UserPromptExpansion and
ConfigChange itself (`backend/preloop/services/claude_org_hooks.py`). Each
command finds `scripts/run-hook.sh` (or the `.ps1` twin) under
`plugins/cache/preloop/<plugin>/<version>/`, or under
`$CLAUDE_CODE_PLUGIN_SEED_DIR`, and runs it with the plugin's options,
`CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA` and `PRELOOP_HOOK_ORIGIN=org`.
The block also sets `PRELOOP_ORG_HOOKS=1`, and the plugin's own
registrations then exit at once, so each event runs once.

When the scripts are missing, the block's command posts `{org, reason,
host_ref}` to `POST /api/v1/claude-org/devices/plugin-missing` with the
enrollment key, at most once per ten minutes. `reason` is `read_only` (the
plugins directory cannot be written) or `not_installed`, and `host_ref` is a
hash of the machine, the user id and the connection. SessionStart shows the
developer one line. PreToolUse and UserPromptExpansion follow the
connection's fail mode. A PreToolUse from the block that finds no decision
cache starts the inventory (at most once a minute), because a headless run's
SessionStart fires before the organization settings arrive.

### Options

Delivered by `pluginConfigs` in the organization block, read by the scripts as
`CLAUDE_PLUGIN_OPTION_<KEY>`: `url` (instance base URL, https), `org`
(connection id), `enroll` (organization enrollment key, scoped to device
claims), `rev` (revision of the pasted block). The organization block itself
carries the enrollment key once, as `env.PRELOOP_ORG_ENROLL`; its hooks
export it as `CLAUDE_PLUGIN_OPTION_ENROLL` for the scripts. Blocks pasted
before that change carry it in every hook command and keep working. Instance and CLI download
URLs must omit user information. HTTP is accepted for local development
on `localhost`, `127.0.0.1`, or `[::1]`.

### Decisions and fail mode

| Cache state | Result |
|---|---|
| Line says `deny` | Denied with the line's reason. Under Block the server writes a deny line for every extension the device reported that nobody has decided on, worded as on the CLI route and with its console link |
| Line says `allow`, or no line and `unknown=allow` | Allowed, no output |
| No line and `unknown=deny` | Denied |
| No cache, cache older than `decision_max_age_s`, or input the hook cannot parse | `open`: allowed. `closed`: denied ("Preloop could not check this extension against your organization's policy.") |

Both decision formats carry the server's deny verdict and reason. When
an allowed skill, command, or subagent has content pins, the CLI also
checks the on-disk definition when it is invoked.

`preloop` and `preloop-strict` run the same scripts. In `preloop-strict` the
PreToolUse and UserPromptExpansion entries set `onFailure: "block"`, so a
guard script that crashes or times out blocks the call, and with no cached
policy yet the fail mode is `closed`. The composed organization block enables
exactly one of the two.

### What leaves the device

Kind, name, scope (`user` or `project`), version and content hash of each
extension; a `project_ref` (`sha256("preloop-plugin-project:v1:" + connection
+ ":" + path)`) instead of a project path; the seat email and organization id
from `claude auth status` at claim time; `plugin_device_ref` and `user_ref`
(hashes of the connection, the machine id and the OS user id). The claim also
sends the hostname and OS username for the default agent name. Never file
content, hook commands, environment values or home paths. Hooks and MCP
servers are not listed by the shell layer and are reported as
`kind_completeness: failed`, so the server never treats their absence as
removal. Kinds with omitted rows, including skipped plugin installation
records, report `partial`.

Content hashes follow the CLI's definition (#2321) byte for byte: per file
`"<relative path>\0<sha256>\n"`, a link that is not followed contributes
`"<path>\0symlink\n"`, entries sorted by path as bytes, `"sha256:" +
sha256(all)`; beyond 500 files, 16 MiB or depth 8 the hash is empty with
status `too_large`. `tests/hash-corpus` holds the shared cases; the Go test
`cli/internal/cmd/agents_inventory_extension_hash_corpus_test.go` writes the
expected values and both shell suites check against them.

### Files on the device

Only in `CLAUDE_PLUGIN_DATA` (`device.json` mode 600, `policy.json`,
`decisions.tsv`, notice and throttle stamps) and, once the bootstrap starts,
`~/.preloop` (`org-bootstrap/`, `logs/org-bootstrap.jsonl`) plus the CLI at
`~/.local/bin/preloop` (Windows: `%LOCALAPPDATA%\Preloop\bin\preloop.exe`).
In stateless mode (read-only `CLAUDE_PLUGIN_DATA`) `policy.json` and
`decisions.tsv` go to `${TMPDIR:-/tmp}/preloop-<plugin_device_ref>-<uid>`
instead, and no token is written anywhere. The scripts never read a
credential store and never write Claude Code settings.

### Read-only and ephemeral environments (#2870)

When `CLAUDE_PLUGIN_DATA` cannot be created or written, the hooks run
**stateless**:

- SessionStart claims a device token on every session, keeps it in memory for
  that hook run, posts the report with `"stateless": true` and fetches the
  decision set synchronously (within the hook's 20 s timeout, 4 s per call).
  No token is written anywhere.
- The policy and decision set go to `${TMPDIR:-/tmp}/preloop-<plugin_device_ref>-<uid>`
  (mode 700, owned by the user, not a link), which PreToolUse reads. If
  there is no such directory, PreToolUse has no cache and the fail mode
  decides.
- The notice is not shown. The bootstrap starter reports `skipped: read_only`.
- Device identity: the machine id, then `PRELOOP_DEVICE_REF` (an image or
  pool name), then the stored random id, then in stateless mode the host
  name.

Where the plugin data directory is writable, the bootstrap starter posts each
skip once per reason, plugin version and block revision. A stateless device
cannot remember that; the server stops answering `start` after a skip that
does not pass on its own, which is what limits it to one post.

`examples/claude-org-plugin-image` bakes the plugin into an image. Claude Code
ignores a plugin seed when `~/.claude/plugins` is read-only, so that recipe
uses a tmpfs, or a `directory` marketplace in endpoint-managed settings.

## Bootstrap starter

Runs only when the report response says `start`. It skips, and reports the
code, when: the developer opted out (`opted_out`); `CLAUDE_CODE_REMOTE=true`,
a container or CI marker (`container`); the home is not writable
(`read_only`); no SHA-256 tool (`no_sha_tool`); no per-user service manager
(`no_service_manager`); a signed-in CLI with a runner (`already_onboarded`);
no manifest asset for this platform (`unsupported_platform`). A skip writes
nothing outside the plugin data directory.

It refuses to run without the CLI manifest the instance serves (`GET
/api/v1/claude-org/devices/cli-manifest`, #2867) and reports `failed:
no_manifest`. Otherwise: take the lock (`mkdir ~/.preloop/org-bootstrap/lock`,
taken over after 15 minutes), download the asset for this platform, compare
its SHA-256 with the manifest (on mismatch delete it, never run it, report
`failed: checksum_mismatch`), install it with `install -m 755` unless a
`preloop` at least `min_version` is already there (an older one that is not
writable is left alone: `failed: binary_guarded`), then run `preloop agents
bootstrap --url <url> --device-token-file <device.json> --quiet` (#2866). After
a failure there is no new attempt for 6 hours; checksum and guard failures
wait for a different manifest. A failed CLI removal reports
`failed` with reason `remove_failed` and retains bootstrap state for retry.

## Shell selection (the spike #2863 asked for)

Each event has one hook entry with a command that both shells parse:

- On macOS and Linux, the shell invokes `scripts/run-hook.sh`, which runs
  the event's `.sh` script.
- On Windows, the hook runs the event's PowerShell script as a script block.
  If Claude Code starts the hook in Git Bash, the launcher forwards stdin to
  Windows PowerShell. Both paths use the Windows device identity, project
  paths and managed-settings location.

The launcher keeps a single entry per event so only one hook runs per call.
The two decision hooks receive their event name from the hook registration,
which lets them return the correct denial envelope if stdin is malformed.
CI runs the registered commands in POSIX sh and PowerShell 7 on Linux.
Windows PowerShell 5.1 and the Git Bash launcher on Windows are not covered by
CI, and the live Windows Claude Code run is still open.

## Layout

```
marketplace.json              -> .claude-plugin/marketplace.json in the published repo
marketplace-README.md         -> README.md in the published repo
plugins/preloop/              .claude-plugin/plugin.json, hooks/hooks.json, scripts/*.sh, scripts/*.ps1
plugins/preloop-strict/       plugin.json, hooks.json (onFailure: block), strict marker; scripts copied at build
build/build-marketplace.sh    assembles the published repository
build/check-versions.sh       all version strings agree
tests/                        fake server, recorded contract fixtures, hash corpus, pytest suite
```

## Tests

```
cd runtime-plugins/claude-org-governance/tests
PRELOOP_DISABLE_TELEMETRY=true pytest            # sh, and PowerShell when pwsh is on PATH
PRELOOP_TEST_SHELLS=sh pytest                    # one shell
cd ../../../cli && PRELOOP_UPDATE_HASH_CORPUS=1 go test ./internal/cmd -run TestExtensionHashCorpus   # after a corpus change
```

Every hook runs through the command line in `hooks.json`, with a PATH that
holds only `sh`, `curl`, `shasum`/`sha256sum` and the POSIX utilities, against
a fake Preloop instance (`tests/fake_server.py`) serving the recorded
contract fixtures in `tests/fixtures/contract`. Those fixtures follow the
#2864, #2865 and #2867 contracts until the server routes land; they are then
replaced by the server's exported fixtures.

## Publishing

`.github/workflows/publish-claude-plugins.yml` builds and verifies the
marketplace and pushes it to `preloop/claude-plugins` on every change to the
plugins on `main` (or by hand, with a dry run by default). It needs the
public repository and a deploy key in the secret `CLAUDE_PLUGINS_DEPLOY_KEY`
(environment `release`); without the secret it stops before pushing. Bump the
version in both `plugin.json` files, `marketplace.json`, `lib.sh` and
`lib.ps1` together (`build/check-versions.sh` enforces it).

Rollback: the server can quiet every seat (`discovery: false` in the report
response, then each hook exits at its first line); a bad plugin release is a
revert in `preloop/claude-plugins`, which seats pick up slowly.
