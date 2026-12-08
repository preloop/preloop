# Sandboxed and containerised agents

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise.

`preloop agents onboard` normally writes the agent's configuration for you. In a container or sandbox that is often impossible: the settings file is bind-mounted read-only from the host, owned by another user, or sits on a read-only root filesystem. This guide covers onboarding and offboarding in that situation.

## Who this is for

- You run Claude Code (or Codex CLI, or Cursor) in a Docker, Podman or Kubernetes container, a devcontainer, or another sandbox.
- The agent's configuration file is mounted read-only, or the agent's user may not write it.
- You want model traffic and tool approvals to go through Preloop anyway, and you want an honest answer about whether it worked.

What is supported today:

| Agent | Read-only configuration |
|-------|-------------------------|
| Claude Code | Supported: settings file, user configuration (`.claude.json`) and the Agent Control file |
| Codex CLI | Supported for the main configuration file (`config.toml`) |
| Cursor | Supported for the main configuration file |
| Other agents | Not supported yet. Onboarding stops before it changes anything in Preloop or on the machine, and says so |

## What onboarding checks

Before it changes anything in Preloop, `preloop agents onboard` tests every file it would write. It does not trust the permission bits. It opens each existing file for append and creates, then removes, a temporary file beside it. Nothing is written to the file itself. This detects:

- read-only bind mounts
- files owned by another uid
- files with an immutable flag
- a read-only root filesystem

When a file is not writable, the review says so for that agent before anything is created in Preloop, with the reason the operating system gave:

```text
  1  Claude Code   model routing, MCP, Agent Control
                   model: anthropic/<model> (subscription login)
                   manual step: settings.json is not writable here
                   (read-only file system)
```

The manual step that follows names the file and the host path a mounted file probably comes from (read from the mount table) on its `File:` and `Host:` lines. `preloop agents onboard --explain` prints the full report instead, which also says when the command runs inside a container:

```text
Running inside a container (Docker).
Preloop cannot write these files from here:
  /home/jane/.claude/settings.json
    Claude Code configuration: read-only file system
    mounted read-only at /home/jane/.claude/settings.json
    on the host this is probably /home/jane/.claude/settings.json (from the mount table)
Onboarding continues in manual mode: Preloop prepares the agent and prints the exact change for you to make.
```

An agent kind manual setup does not cover gets that full report with its refusal, without `--explain`.

`CLAUDE_CONFIG_DIR` and `CODEX_HOME` are honoured: when they are set, onboarding checks and reports the files under those directories.

To use manual mode on a machine where the files are writable, pass `--manual`.

## Worked example: Claude Code in Docker Compose

The setup: Claude Code runs as a non-root user, `~/.claude/settings.json` is bind-mounted read-only from the host, the home directory is a named volume (so `~/.claude.json` and `~/.preloop` survive the container being recreated), and the `preloop` binary is in the image.

```dockerfile title="Dockerfile"
FROM node:22-bookworm-slim
RUN npm install -g @anthropic-ai/claude-code

# The Linux preloop binary, downloaded from the releases page into the build context.
COPY preloop /usr/local/bin/preloop

RUN useradd --create-home jane \
 && install -d -o jane -g jane -m 700 /home/jane/.preloop /home/jane/.claude
USER jane
WORKDIR /workspace
```

```yaml title="compose.yaml"
services:
  agent:
    build: .
    stdin_open: true
    tty: true
    environment:
      PRELOOP_URL: https://preloop.example.com
    volumes:
      - ./workspace:/workspace
      # Read-only: the container cannot change the host's settings.
      - /home/jane/.claude/settings.json:/home/jane/.claude/settings.json:ro
      # Writable and persistent: ~/.claude.json (the managed MCP server
      # entry), and ~/.preloop (Preloop state, resume state, hook credential).
      - agent-home:/home/jane

volumes:
  agent-home:
```

Keep `~/.claude.json` on a volume. Onboarding writes the managed MCP server entry there, and Claude Code keeps its own state in it. If it lives in the container's filesystem, `docker compose up --force-recreate` (or any change that makes Compose recreate the container) drops it. Mount the whole home rather than the single file: a single-file bind mount breaks when a program replaces the file instead of rewriting it.

Docker needs the host file to exist before it can mount it. If you have no settings file yet, create one that contains `{}`.

### 1. Run onboarding inside the container

```bash
docker compose up -d
docker compose exec agent preloop login --headless
docker compose exec agent preloop agents onboard "Claude Code"
```

The review that opens says so before anything is created in Preloop: the agent's row reads `manual step: settings.json is not writable here` with the reason below it. After you confirm, onboarding creates (or reuses) the agent and its key, then hands the change to you as one step: one prepared file to copy and one command to finish. For example (the directory name differs):

```text
  ok  Claude Code   agent and key created in Preloop
  >>  Claude Code   your turn: 1 file to change

Manual step for Claude Code
  File:  /home/jane/.claude/settings.json (read-only file system)
  Host:  probably ./state/claude/settings.json
  Do:    copy this prepared file over it (it keeps the file's other settings):
         /home/jane/.preloop/manual-setup/<agent>/settings.json
Waiting for local configuration: Claude Code is NOT onboarded yet.
  Saved (mode 0600, contains the agent key):
    /home/jane/.preloop/manual-setup/<agent>
  Delete it once applied. To merge by hand or apply it another way: --explain.
  Expires 2026-11-29T12:00:00Z; then Preloop removes the key and this setup.
  Finish:  preloop agents onboard --resume "Claude Code"
  Cancel:  preloop agents onboard --cancel "Claude Code"
Press Enter when the change is in place, or type later:
```

What to read in that output:

- **File** is the file inside the container and why it cannot be written. **Host** is where it probably lives on the host, read from the mount table.
- **One prepared file per file to change.** For a file that exists it is the complete result: your settings with Preloop's keys added, so the owner copies it over the original (for example `docker compose cp agent:/home/jane/.preloop/manual-setup/<agent>/settings.json ./state/claude/settings.json`). For a file that does not exist it is the whole new file. When more than one file needs a change, each is named with its prepared file.
- **The agent key is not printed** while the prepared files can be saved; it is only in those files (mode 0600). If nothing could be saved, the block to merge is printed instead, one line per hook event, and holds the key: copy it then. Preloop stores only a placeholder. If you lose it, cancel and onboard again.
- **Merging by hand**, the environment-variable form and `claude --settings <file>` are printed with what each does not enable by `preloop agents onboard --explain`, and are always in `INSTRUCTIONS.txt` in the saved directory. Keys to remove are listed there too.
- In a terminal, onboarding then waits at `Press Enter when the change is in place, or type later:`. Without a terminal it stops here with exit status 3. Delete the saved directory once the change is in place; `--resume` reminds you.
- **No step at all** when the image owner put the Preloop hook bundle in Claude Code's managed settings and only tool governance (`--level native` or `tools`) is set up: nothing in `settings.json` changes. See [Claude Team in Docker Compose](claude-team-compose.md).

With several agents in one run, the others are set up first and every manual step is printed at the end, numbered `Manual step 1 of 2`, with one wait for all of them. If a step is still waiting when the command ends and nothing failed, the exit status is 3.

The same content is saved, mode 0600, in a private directory (mode 0700):

| File | Content |
|------|---------|
| `INSTRUCTIONS.txt` | The complete instructions: every file, the environment-variable form, the `claude --settings` form, and what each form does not enable |
| `settings.merge.json` | Only the keys to merge |
| `settings.json` | The complete resulting file, ready to copy over the host file (only when the file already exists) |
| `preloop.env` | The environment-variable form, usable as a Compose `env_file` |
| `resume-token.txt` | The resume token (see [When ~/.preloop is read-only too](#when-preloop-is-read-only-too)) |

The directory is `~/.preloop/manual-setup/<agent>/` when `~/.preloop` is writable. `--manual-output <dir>` chooses another directory.

### 2. Put the block in the host file

Do one of these on the host.

Copy the complete result over the host file:

```bash
docker compose cp agent:/home/jane/.preloop/manual-setup/<agent>/settings.json ./settings.preloop.json
cp /home/jane/.claude/settings.json /home/jane/.claude/settings.json.before-preloop
cat ./settings.preloop.json > /home/jane/.claude/settings.json
rm ./settings.preloop.json
```

Or merge by hand: open `/home/jane/.claude/settings.json` on the host, add the keys from the printed block, keep everything else, and delete any key listed under `Remove these keys if present`.

!!! note "Single-file bind mounts"
    Docker mounts a single file by its inode. A tool that replaces the file (many editors save this way, and so does `mv`) leaves the container looking at the old content until it is restarted. Writing into the existing file, as `cat ... >` does above, avoids that. Mounting the directory instead of the file avoids it too.

### 3. Resume

```bash
docker compose exec agent preloop agents onboard --resume "Claude Code"
```

Running `preloop agents onboard "Claude Code"` again does the same: a pending setup is resumed, and no second key is issued.

Resume reads the effective configuration back and lists exactly what is missing. Nothing is reported as onboarded on trust:

```text
Checking /home/jane/.claude/settings.json
  ✗ env.ANTHROPIC_BASE_URL is missing

Not onboarded yet. Fix the lines above, then run: preloop agents onboard --resume "Claude Code"
```

A JSON syntax error is reported with its line and the likely slip:

```text
Checking /home/jane/.claude/settings.json
  ✗ invalid JSON at line 6, column 3: trailing comma before "}"; remove the comma at the end of line 5
```

### 4. What success looks like

When the change is in place, resume makes one real request through the gateway with that configuration. Only then does it print `Onboarded`:

```text
Checking /home/jane/.claude/settings.json
  ✓ the change is in place
Sending one real request through the gateway with this configuration... ok.
✓ Onboarded Claude Code
  Managed agent: <agent id>
  Gateway validation: passed (one real request, recorded in the console)
  Configuration applied by you: /home/jane/.claude/settings.json
  Delete the saved instructions, they contain the agent key: /home/jane/.preloop/manual-setup/<agent>
  Undo: preloop agents offboard "Claude Code"
```

Delete the saved instructions afterwards. They contain the agent key.

If the real request fails, the agent is reported as `NOT onboarded`, the pending setup is kept, and you can fix the cause and resume again.

!!! note "Files inside the container"
    Files that were writable (for example `~/.claude.json` with the managed MCP server entry, and the Agent Control file) are written by onboarding as usual. Keep them on a volume, as this example does with the home directory. If the container is recreated while `~/.claude.json` is in its own filesystem, resume writes the managed MCP server entry back from the key kept under `~/.preloop` when the file is writable, and prepares the complete file for the owner when it is not. When that key is gone too, resume says to cancel and onboard again. When one of them is read-only too, the manual step names it with the prepared file to use for it (its own numbered entry, with the content, is in `INSTRUCTIONS.txt` and in `--explain`); when nothing could be saved, its content is printed as well. Resume checks those entries and reports them as optional: model routing does not depend on them.

## Alternative: environment variables

If you cannot or do not want to change the settings file, set the variables in the environment the agent starts in. Copy `preloop.env` out of the container, keep it private, and reference it:

```bash
docker compose cp agent:/home/jane/.preloop/manual-setup/<agent>/preloop.env ./preloop.env
chmod 600 ./preloop.env
```

```yaml title="compose.yaml"
services:
  agent:
    env_file:
      - ./preloop.env
```

Or inline, with the key supplied from the host environment rather than written into the file:

```yaml title="compose.yaml"
services:
  agent:
    environment:
      ANTHROPIC_BASE_URL: https://preloop.example.com/anthropic
      ANTHROPIC_API_KEY: ${PRELOOP_AGENT_KEY}
```

Recreate the container so it picks the variables up, then resume with `--from-env`. It checks the environment of the shell it runs in:

```bash
docker compose up -d
docker compose exec agent preloop agents onboard --resume "Claude Code" --from-env
```

Without `--from-env`, resume checks the settings file first. If the file is unchanged but the variables are set in that shell, it says so and uses them.

Trade-offs:

- Environment variables route model traffic through Preloop and nothing else. No approval hooks, no session hooks and no managed MCP server entry, because those live in settings files.
- The key sits in the container's environment and in your Compose configuration. Do not commit `preloop.env`.
- Only processes started with those variables are routed. A `claude` started from a shell without them is unmanaged.

## Alternative: `claude --settings`

Claude Code can load an extra settings file per session:

```bash
claude --settings /home/jane/.preloop/manual-setup/<agent>/settings.merge.json
```

Then tell resume which file to check:

```bash
preloop agents onboard --resume "Claude Code" \
  --settings-file /home/jane/.preloop/manual-setup/<agent>/settings.merge.json
```

This applies the whole block, hooks included, but only to sessions started with the flag. A plain `claude` stays unmanaged. If you use this form, keep the file (do not delete the saved instructions directory, or copy the file somewhere private first).

`--settings-file` and `--from-env` cannot be combined, and both require `--resume`.

## When `~/.preloop` is read-only too

`~/.preloop` holds the CLI login, the backup of your original configuration, the resume state and the approval hook credential. A writable, persistent `~/.preloop` (a named volume) is the recommended setup. When it is not writable:

- **Sign-in:** pass the token and URL through the environment (`PRELOOP_TOKEN`, `PRELOOP_URL`) or the `--token` and `--url` flags.
- **Instructions:** pass `--manual-output <dir>` to save them in a directory you choose (created with mode 0700). In a terminal, onboarding asks for a directory. Otherwise the instructions are printed only, so copy them from the output.
- **Resume:** onboarding prints a resume token and the full command. The token starts with `plr1.`. It identifies the pending setup and is not a secret: the key is not in it.

    ```bash
    preloop agents onboard --resume --resume-token plr1.<token>
    ```

    Re-running `preloop agents onboard "Claude Code"` also finds the pending setup on the server and checks it.

- **No backup:** no local backup of the original configuration is kept, so `preloop agents offboard` prints the removal instead of restoring a backup.
- **No approval hooks:** see [Approval hooks in a container](#approval-hooks-in-a-container).

## How the Claude login reaches the container

This section applies when Claude Code uses a Claude subscription login. Onboarding imports that login into Preloop, and the gateway uses it for the agent's model calls. An Anthropic API key (`ANTHROPIC_API_KEY`) is read first when one is set, and then there is no login to carry.

| Way | Supported | Notes |
|-----|-----------|-------|
| Sign in inside the container (`claude auth login --claudeai`), which writes `~/.claude/.credentials.json` (or the same file under `CLAUDE_CONFIG_DIR`) | Yes | The container holds its own login. Keep the file on a volume that only this container uses |
| `CLAUDE_CODE_OAUTH_TOKEN` holding a long-lived token from `claude setup-token` | Yes | Preferred over a stored login when both are present, exactly as Claude Code itself prefers it. Preloop never rotates it, and offboarding has nothing to write back |
| The macOS Keychain, when the CLI runs on a Mac host | Yes | Not reachable from inside a Linux container |
| One credentials file shared between the host and the container (mounted or copied) | No | A subscription refresh token works once. The second holder to refresh it ends the first one's login. This is the likely cause of a login that is "rejected on first use" |
| Bedrock or Vertex credentials in the container | Unchanged | This work does not change how they are handled |
| `apiKeyHelper` scripts | No | Not read |

For a container, the simplest reliable choice is a token from `claude setup-token` passed as `CLAUDE_CODE_OAUTH_TOKEN`:

```yaml title="compose.yaml"
services:
  agent:
    environment:
      CLAUDE_CODE_OAUTH_TOKEN: ${CLAUDE_CODE_OAUTH_TOKEN}
```

Preloop does not report a login as working without using it. When the real request is rejected, the output names the store the login was read from (the credentials file path, the macOS Keychain item, or the `CLAUDE_CODE_OAUTH_TOKEN` environment variable), says that it looks stale, and gives the command that imports the live one:

```text
✗ Claude Code is NOT onboarded: the real request failed: ...
  Anthropic rejected the Claude subscription login Preloop imported.
  It was read from the credentials file /home/jane/.claude/.credentials.json.
  That copy looks stale: a subscription refresh token works once, so a login copied or mounted from another machine stops working as soon as the original is refreshed there.
  Import the live one: sign in where this agent runs (`claude auth login --claudeai`), then run: preloop agents reconnect "Claude Code" --from-local
```

After `preloop agents reconnect "Claude Code" --from-local`, run the resume command again.

If you skip the real request (`--skip-live-validate`) on an ordinary, writable onboarding with a subscription login, the result does not read `Onboarded`. It reads `Configured Claude Code; the subscription login was NOT verified`, with the command to verify it: `preloop agents validate "Claude Code" --live`.

On a plan with model routing, manual resume with `--skip-live-validate` checks the file but makes no model request, so it does not print `Onboarded` either. It prints `Configured Claude Code; the change is in place but the route and any subscription login behind it were NOT verified`, with the same `validate --live` command.

See also [subscription recovery](subscription-recovery.md).

## Approval hooks in a container

Full onboarding and `--level native` install hooks that send Claude Code's native tool calls to Preloop for a decision. In a container:

- **The hooks block lives in `settings.json`.** When that file is read-only, onboarding includes the selected hooks in the printed merge. Apply them with the rest of the block.
- **The hook runs the `preloop` binary inside the container.** The hook command is `<path to preloop> agents permission-hook --source claude_code`, written with the absolute path of the binary that ran onboarding. That binary must exist at the same path in every container that uses the settings file. Install it in the image, as in the example above. A host that shares the same settings file needs `preloop` at that path too, or its hooks fail.
- **The hook reads its credential from `~/.preloop`.** That directory must be writable at onboarding time and persistent afterwards. A named volume works.
- **When `~/.preloop` is read-only, hooks are not installed,** and onboarding says so: `Approval hooks were not installed: the hook reads its credential from ~/.preloop, which is not writable here.` Make `~/.preloop` writable and rerun the onboarding command.
- **The environment-variable form never enables hooks.**

When the hook cannot reach Preloop, or finds no credential, it **fails closed**: the tool call is denied with a reason that starts with `Preloop approval hook denied by default`. A call that your own Claude Code permissions already deny stays denied. The hook command has a `--fail-open` flag that allows calls on connection failures, timeouts and HTTP 5xx responses only (never on authentication errors or a returned deny), but onboarding does not set it.

With native approvals set to Enforce, open **Console > Approvals** to decide a pending tool call before the hook times out. Mobile and chat notifications are optional. During onboarding, the approval hook review shows the notification destinations. For recorded auto-approval, select **Off: auto-approve (recorded)** in the enrolled agent's **Tools & governance** settings.

If a container is stuck because every tool call is refused, run `preloop agents pause` inside it. See [If approvals cannot reach Preloop](../cli.md#if-approvals-cannot-reach-preloop).

## In the console

While the setup waits, the agent's page shows **Waiting for local configuration**. **View setup** opens the **Credentials** tab (`?tab=credentials`), where the expiry time, resume command, and **Cancel setup** button appear.

Below the credentials card, **Set up manually** shows the instructions directly, with the placeholder `<AGENT_KEY>` where the key goes. Preloop does not keep the key, so it cannot show the one the CLI printed. The panel can issue a new key, shown once and filled into the instructions while you stay on the page.

!!! note "Which key a pending setup accepts"
    You can apply the printed key or issue a replacement for the pending agent in the console. On an MCP-only plan, resume authenticates the installed replacement key with Preloop and checks its agent ID. On a plan with model routing, resume must make a successful gateway request with the replacement key, so leave live validation enabled.

## Expiry and cancel

A pending setup does not wait forever. It expires 72 hours after it was created. A self-hosted operator can change that with `PRELOOP_PENDING_ENROLLMENT_TTL_HOURS` on the server (hours, minimum 1). Expired setups are removed by an hourly job.

When a setup expires, Preloop removes the key, the models that onboarding created and, if onboarding created it and it was never used, the agent. Resume then says so:

```text
the pending setup for Claude Code expired and Preloop removed its key. Run onboarding again: preloop agents onboard "Claude Code"
```

To do the same immediately:

```bash
preloop agents onboard --cancel "Claude Code"
```

```text
Cancelled the pending setup for Claude Code.
  Preloop: removed 1 agent key(s) and 1 model(s) it created; agent deleted.
  This machine: /home/agent/.claude/settings.json does not point at Preloop; nothing to change.
```

When the read-only file already holds the Preloop hooks and nothing else of the setup, cancel leaves them in place: they hold no key, and onboarding again reuses them without a new owner step. Until then, Claude Code refuses the tool calls it would ask permission for. Remove the `hooks` block only if the machine will not be onboarded again.

```text
  This machine: the Preloop hooks in /home/agent/.claude/settings.json can stay: they hold no key, and onboarding again reuses them.
```

When `~/.preloop` is not writable, add `--resume-token <token>` so the CLI knows which setup to cancel.

A failed onboarding cleans up in the same way. It removes what it created in Preloop, restores the local files it changed, and reports the two separately:

```text
  Local cleanup: previous configuration restored.
  Server cleanup: removed 1 agent key(s) and 1 model(s) this run created; agent deleted. Nothing half-made is left.
```

## Offboarding

```bash
docker compose exec agent preloop agents offboard "Claude Code"
```

Offboarding asks `(y/N)` first. Without a terminal there is no one to answer, so
it fails with that reason and the command to confirm instead (add `--yes`),
rather than exiting 0 as if you had declined.

When the configuration is read-only, offboarding does not pretend to have changed it. It prints the exact removal and changes nothing in Preloop until the block is gone:

```text
Manual removal for Claude Code
  File:  /home/jane/.claude/settings.json (read-only file system)
  Host:  probably ./state/claude/settings.json
  Do:    replace it with the prepared file, or make the changes below
         /home/jane/.preloop/manual-setup/<agent>-offboard/settings.json
  Remove these keys: env.ANTHROPIC_BASE_URL
  Set these keys (to what they were before Preloop):

{
  "env": {
    "ANTHROPIC_API_KEY": "<your previous value>"
  }
}

  <your previous value> stands for a credential of yours; its value is in the
    backup: <backup path>
  Guide:   https://docs.preloop.ai/guide/clients/sandboxed-agents/#offboarding
  Nothing has been changed in Preloop yet: the agent keeps working until you
  remove the block.
  To remove the Preloop side now and edit the file later, add --server-only.
  Repeat:  preloop agents offboard "Claude Code"
```

- **Your own credentials are never printed.** A placeholder points at the backup that holds the value.
- In a terminal, offboarding waits (`Press Enter when the block is removed, or type later`), reads the file again, and names anything still there (`✗ still present: env.ANTHROPIC_BASE_URL`). Without a terminal it stops with exit status 3. Run the same command again after editing the file.
- `Offboarded` is printed only for a file that no longer points at Preloop. Preloop and the machine are reported on separate lines:

```text
✓ Offboarded Claude Code
  Preloop: agent <agent id> archived and its key revoked.
  This machine: you removed the Preloop block from /home/jane/.claude/settings.json (checked).
```

Two flags cover the cases where the machine cannot be put back fully:

| Flag | Effect |
|------|--------|
| `--server-only` | Removes the Preloop side even though the file still holds the Preloop block. The result reads `NOT offboarded on this machine; the Preloop side was removed`, and the command exits non-zero. The key in the file no longer works, so the agent fails until you remove the block |
| `--no-login-restore` | Skips writing the live subscription login back to this machine. Use it when the credentials file is read-only or shared. The login Preloop holds is discarded: sign in again afterwards with `claude auth login --claudeai` |

By default, offboarding writes the live subscription login back before it removes the Preloop side, and stops if it cannot. A login imported from `CLAUDE_CODE_OAUTH_TOKEN` needs no restore: Preloop never rotated it, and the token in your environment is still the live one.

If you used the environment-variable form, also remove `ANTHROPIC_BASE_URL` and `ANTHROPIC_API_KEY` (or the `env_file` entry) from your Compose configuration and recreate the container.

## Troubleshooting

| What you see | What it means | What to do |
|--------------|---------------|------------|
| `invalid JSON at line 6, column 3: trailing comma before "}"; remove the comma at the end of line 5` | The last entry of an object or array ends with a comma | Remove that comma |
| `invalid JSON at line 4, column 5: missing comma; add one at the end of line 3` | Two entries follow each other without a comma | Add the comma |
| `expected a key in double quotes here; check for a missing quote`, `a string is not closed; check for a missing double quote on this line`, or `missing colon or closing quote after this key` | A quote or colon is missing | Fix the named line |
| `the file ends early; a closing quote, } or ] is missing` | The paste was cut off | Paste the whole block, or copy the complete result file |
| `env.ANTHROPIC_BASE_URL is missing` (or another key) | That key from the block is not in the file resume read | Check that you edited the file the container mounts, and that the container sees the new content (see the single-file bind mount note) |
| `... still holds the placeholder <AGENT_KEY>; put the agent key there` | The block was copied from the console, which shows a placeholder | Put in the key the CLI printed |
| `... does not hold the key issued for this setup` | The file holds a different key: from an earlier run, or issued from the console | Put in the key printed by this setup (it is in the saved instructions), or a key issued for this agent in the console. Leave live validation enabled for model routing |
| `... is still present; remove it` | A key listed under `Remove these keys if present` is still in the file | Delete it |
| `the pending setup for ... expired and Preloop removed its key` | The setup waited longer than the expiry time | Run `preloop agents onboard` again and apply the new block. The old key no longer works |
| `no manual setup is recorded on this machine for ...` | `~/.preloop` is not writable or not persistent, so the resume state is gone | Pass `--resume-token <token>`, or re-run `preloop agents onboard "<agent>"` |
| `Anthropic rejected the Claude subscription login Preloop imported.` | The imported login is stale, usually because it is shared with another machine | See [How the Claude login reaches the container](#how-the-claude-login-reaches-the-container), then `preloop agents reconnect "Claude Code" --from-local` and resume |
| `... configuration is not writable from here and manual setup is not available for this agent yet` | Read-only configuration is not supported yet for that agent | Nothing was changed. Make the file writable for the onboarding run |
| Exit status 3 | Not a failure: the command is waiting for a manual step (apply the block, or remove it when offboarding) | Make the change, then run the command that was printed. A resume that finds problems, and any real failure, exits with status 1 |

## Claude Team seats without the CLI

A container signed in to a Claude Team or Enterprise seat can be governed by
the organization's managed settings alone (**Settings > Claude
organization**), with no file in the container to change. That route needs
`~/.claude/plugins` to be writable, or the plugin baked into the image with
`CLAUDE_CODE_PLUGIN_SEED_DIR`. A read-only plugins directory without the
seed leaves the seat unchecked, and the console lists it as "plugin could not
install (read-only)". Use the Preloop CLI as described above for those
containers. See
[Claude Code: headless runs, containers and read-only plugin directories](claude-code.md#headless-runs-containers-and-read-only-plugin-directories).

## Organization delivery in read-only images

If your organization delivers the Preloop plugin from claude.ai (Settings >
Claude organization), a container whose `~/.claude/plugins` is read-only does
not load the plugin. The composed block's hooks still run: the seat is told,
and the console lists it as "plugin could not install (read-only)". Claude
still answers, and the device does not appear under Devices until the plugin
itself runs.

**Check:** run `claude plugin list` in the container. If `preloop@preloop` is
missing, the plugin was not installed. If the CLI is in the image,
`preloop agents discover --inventory` reports it too: `claude_org_policy`
carries `org_plugin: missing` when the organization settings enable the
plugin and it is not installed (`present` when it is, `not_expected` when
nothing enables it).

**Fix:** bake the plugin into the image.
[`examples/claude-org-plugin-image`](https://github.com/preloop/preloop/tree/main/examples/claude-org-plugin-image)
has a Dockerfile and two tested recipes:

- **A, organization login:** a plugin seed (`CLAUDE_CODE_PLUGIN_SEED_DIR`)
  with an empty tmpfs on `~/.claude/plugins`. Claude's plugin loader ignores
  a seed when the plugins directory is read-only, so the plugin itself does
  not install. The composed block's hooks still run the scripts from that
  seed, which is what governs the seat before the plugin is loaded.
- **B, endpoint-managed settings:** the marketplace as a directory in the
  image and the plugin's options in a `managed-settings.json` you mount at run
  time. This works with the plugins directory read-only, as long as the
  directory holds an empty `data/preloop-preloop/` (without it, Claude Code
  skips the plugin's hooks).

In both recipes the image holds no key; the options arrive at run time.

What you see in the console:

- **Read-only environment.** The plugin could not write its data directory.
  It claims a token per session, keeps the decision set in a private temp
  directory for that session, and shows no notice.
- **Skipped: container** or **Skipped: read_only.** The background CLI
  install is not attempted in containers, CI, Codespaces, remote sessions or
  read-only homes. It is reported once per device.
- **One row per image.** Set `PRELOOP_DEVICE_REF` to a name for the image or
  pool (the example sets one). Without it, a container with no
  `/etc/machine-id` gets its own row per host name.

If the temp directory is read-only as well, the plugin has no decision cache
and each extension call follows the connection's fail mode, carried by which
plugin the block enables: with **Block extensions until it can**
(`preloop-strict`) skills, commands, subagents and MCP servers are blocked;
with **Allow** (`preloop`) they run.

## A rig that reproduces these setups

[`examples/sandboxed-agent-rig`](https://github.com/preloop/preloop/tree/main/examples/sandboxed-agent-rig) reproduces these setups against a local Preloop stack with a mocked model provider. Nothing in it reaches a real provider.

## Related

- [Claude Code reference](claude-code.md)
- [Subscription credential recovery](subscription-recovery.md)
- [CLI reference](../cli.md#manual-setup-for-read-only-configuration)
- [Troubleshooting](../troubleshooting.md)
