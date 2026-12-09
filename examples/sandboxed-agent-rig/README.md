# Sandboxed agent rig

A Docker Compose rig that onboards, resumes and offboards Claude Code inside
containers whose configuration is read-only in the ways real sandboxes make it
read-only. It runs against a local Preloop stack and a mocked model provider,
so it needs no account, no subscription and no network access beyond pulling
images.

Guide for users: [Sandboxed and containerised agents](../../docs/guide/clients/sandboxed-agents.md).

## What it covers

| Variant | Settings file | `~/.preloop` | Claude login | Shows |
| --- | --- | --- | --- | --- |
| `clean-restore` | writable Claude settings, user MCP file, Codex TOML and hooks | writable volume | synthetic API key | two rounds of onboarding twice and offboarding, followed by refused Claude and Codex probes, with byte comparisons after each round and each refusal |
| `writable` | writable volume | writable volume | done inside the container (credentials file) | the ordinary case: one review, one Enter, step lines, receipt, extension report, one real request; cancelling changes nothing; no terminal prints the plan and refuses |
| `ro-settings` | single file bind-mounted read-only from the host | writable volume | done inside the container (credentials file) | the manual step as one prepared file to copy (under 40 rows, the key not printed), manual merge, resume that names what is missing, a trailing comma located by line, one real request, discovery report, offboard with printed removal |
| `recreate` | single file bind-mounted read-only from the host | writable volume | none | the container is recreated after the owner step, dropping `~/.claude.json`: resume writes the managed MCP registration back and real Claude Code lists it; discovery counts it (`managed=1`); a skill linked from `~/kit` is inventoried with its origin and the scan stays complete; cancel identifies read-only hooks for owner cleanup, and onboarding again reuses them |
| `ro-everything` | read-only bind mount, read-only root filesystem | not writable | `CLAUDE_CODE_OAUTH_TOKEN` in the environment | resume token, `--manual-output`, the environment-variable form with `--from-env` |
| `ro-native` | single file bind-mounted read-only from the host | writable volume | done inside the container | native tool governance without a managed hook: the manual step is one prepared file (under 40 rows, the key not printed); cancel |
| `wrong-owner` | writable mount, file owned by another uid (0644) | writable volume | none (API key upstream) | owner handoff, gateway probe, and a native `claude -p` using the same registered model |
| `no-login` | read-only bind mount | writable volume | none | MCP-only review choice and resume with a replacement key issued through the console API |
| `stale-login` | read-only bind mount | writable volume | a token the provider rejects | the rejected login is not reported as onboarded and its source is named; the failed probe cancels the setup and reports what the file owner must remove |
| `extension-enforcement` | writable volume | writable volume | none (API key upstream) | inventory of a project's skills, commands and custom subagents with purpose, scope and hash; per-definition decisions with runtime denial on; real Claude Code refusing a changed pinned skill and subagent, a typed and a model-run command and an unapproved subagent, while approved neighbours run (the mock reports which definition bodies reached the model) |
| `approve-pins` | writable volume | writable volume | none (API key upstream) | Approve with the console's request body (no hash) pins the project skill's current content; an edit reads `content_changed`; with runtime denial off (Warn or Record) real Claude Code still runs it, and with Block on it refuses it and `extensions check --online` reports it; approving again replaces the pin and it runs; **Approve any version** (reason optional) lets later edits run |
| `project-scope` | writable volume | writable volume | none (API key upstream) | a project skill is inventoried without a separate opt-in: the partial listing names `preloop agents discover projects add <root>`; onboarding from inside the project offers it as a row, on by default, and saves it for later reports; `discover --report` from inside another project scans that one too; real Claude Code runs the approved project skill with runtime denial on; offboarding with no terminal fails and names `--yes` |
| `subscription-picker` | writable home, then the read-only bind mount | writable volume | done inside the container (credentials file), settings name no model, account has an API-key model | the subscription login is the proposed model ahead of the account's API-key model; cancelling changes nothing |
| `device-identity` | writable volume | writable volume, no `/etc/machine-id` | none (API key upstream) | onboarding sends its extension report without `--device-ref`; a root saved with `agents discover projects add .` is scanned by `agents extensions` with no flag; a later report under `--device-ref` folds the onboarding device into it and the runner joins it, so the account holds one device and Claude Code is not counted as not onboarded; real Claude Code answers |
| `team-compose` | read-only bind mount; the image is `examples/claude-team-compose` with the Preloop hook bundle in managed settings | writable volumes (home and `~/.preloop`) | a Team login, pointed at the mock | the managed hook refuses a tool call before onboarding; native onboarding with no manual step; `status --check` ok; the same tool call runs; a stale overlay fails the check until `enforcement sync` |
| `org-hooks` | writable volume | writable volume | a synthetic Team login (email and organization for the plugin's claim), pointed at the mock | the Claude organization route with no CLI: the composed block from **Settings > Claude organization** installed as managed settings, this checkout's plugin served from a local git marketplace. Under Block a skill nobody decided on is refused in `claude -p` with the CLI's wording and console link; the first run installs the plugin mid-run and is counted as `not_installed`; under Warn it runs; with `~/.claude/plugins` read-only the seat is told, the console counts a `read_only` seat and closed mode refuses the call; with the plugin baked into `CLAUDE_CODE_PLUGIN_SEED_DIR` the same read-only seat is governed from its first run |
| `org-plugin` | none written; the image is `examples/claude-org-plugin-image` (marketplace built from this checkout), the connection's block mounted as `/etc/claude-code/managed-settings.json` with the marketplace declared as a `directory` in the image, `~/.claude/plugins` bind-mounted read-only (it holds an empty `data/preloop-preloop`, see below) | no CLI | a synthetic Team login (`claude auth status` gives the connection's org id), pointed at the mock | the organization plugin in a read-only container: a connection with discovery on and automatic bootstrap, the plugin loaded in place, every session claims and reports `stateless: true`, one device row (`PRELOOP_DEVICE_REF`), bootstrap `skipped/container` posted once across three sessions; the reported project skill is refused under Block in session 1 while it awaits review, and sessions 2 and 3 deny it with the organization's explicit decision. The plugin only accepts https or a loopback URL, so the agent shares a network namespace with a socat forwarder (`127.0.0.1:8000` to Preloop). Claude Code 2.1.332 creates `plugins/data/<plugin>` before every plugin hook and fails the hook unrun when it cannot, so a read-only plugins directory must already contain that directory |

`./run.sh discovery-freshness` (not in the default set; it takes about eight
minutes) starts a resident runner in the writable container, includes a project
root with `preloop agents discover projects add .`, pins the project's skill after
the runner's first scheduled report, edits the skill on disk and times how long
the server takes to show it as changed, with no command after the edit. It fails
past ten minutes. `measure_discovery_freshness.py` does the timing; with
`--finding` against a server that has the fleet plugin it also waits for the open
finding.

The container user is uid 10001 in every variant, which is neither root nor a
typical host user.

## Run it

```bash
./run.sh                 # all variants
./run.sh ro-settings     # one variant (writable, ro-settings, ro-native, recreate, ro-everything, wrong-owner, no-login, stale-login, subscription-picker, extension-enforcement, approve-pins, project-scope, device-identity, team-compose, org-hooks, org-plugin)
KEEP=1 ./run.sh          # leave the stack up to look around
RIG_SUBNET=172.31.239.0/24 RIG_TAG=rig2 COMPOSE_PROJECT_NAME=rig2 ./run.sh  # beside another rig
```

Requirements: Docker with Compose v2, `bash`, `python3`. The first run builds
the server image and the agent image (Claude Code plus the `preloop` CLI built
from this checkout), which takes a few minutes.

Each variant writes a transcript of exactly what a user sees to `out/<variant>.txt`:
the commands as typed, their output and exit status. Keys are redacted in the
transcripts, including the throwaway ones the local stack issues. The script
exits non-zero if an expected line is missing or a forbidden one (such as
`Onboarded` before the change is in place) appears.

Lines starting with `host$` are steps a user does on the host, outside the
sandbox. The script performs them for you by writing the file from outside the
container.

## Measuring onboarding

`cli/scripts/measure-onboarding.sh` uses the same stack to measure what a
person goes through: it runs `preloop agents onboard` in a pseudo-terminal 80
columns wide, answers each prompt with its default, and prints the number of
interactions, the rows printed before the apply decision, the total rows, the
longest line and, when model traffic is tested, the seconds from the first
prompt to the gateway probe result. It covers an ordinary writable home (the `agent-writable` container)
and `ro-settings`. Given thresholds it exits non-zero when onboarding asks
more questions or the review grows past them, so it can gate a CI job.

```bash
cli/scripts/measure-onboarding.sh
MAX_INTERACTIONS=writable=2,ro-settings=3 cli/scripts/measure-onboarding.sh
```

The `writable` container installs the Agent Control plugin from the npm
registry, so that variant needs network access to it.

## What is real and what is mocked

Real: the Preloop API, gateway and database from this checkout; the `preloop`
CLI built from this checkout; Claude Code pinned by the lockfile beside the
agent Dockerfile; Docker's read-only bind mounts, uid mismatch and read-only
root filesystem.

Mocked: the model provider. `mock/mock_anthropic.py` answers the Messages API
(JSON and server-sent events) and rejects any credential containing the word
`stale` with the 401 a revoked login gets. The gateway reaches it because each
model's endpoint points at it; `MODEL_ENDPOINT_ALLOWED_CIDRS` allows the rig's
private network. Subscription logins in the rig are synthetic strings with a
far future expiry, so the server never tries to refresh them.

## A note on editing a bind-mounted file

A single file mounted into a container follows the file's inode. Editors and
tools that save by writing a new file and renaming it over the old one (`sed -i`,
many editors' safe-write mode, `mv`) leave the container looking at the old
content until it is restarted. Overwrite the file in place instead (`cp new
settings.json`, or `cat new > settings.json`), or mount the directory rather
than the file. The rig overwrites in place.
