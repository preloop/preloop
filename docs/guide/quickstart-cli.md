# Quick Start: Onboard Local Agents with the CLI

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Run the installer on the machine where your agents run. After you sign in, choose how much to set up. Each choice is an onboarding *level*:

1. **Full onboarding** (default) connects tools, imports eligible existing remote MCP servers, routes supported models for budgets, enables supported live console control and native approval hooks, and installs a Preloop runner on the host. Pass `--no-approvals` or `--no-runner` to skip either step, subject to your organization’s runner policy.
2. **Tools and approval hooks** (`--level native`) connects MCP tools and checks built-in actions such as shell commands and file edits.
3. **MCP tools only** (`--level tools`) adds the Preloop MCP server and turns on remote control (prompts from the console; needs Node.js 20+ and npm, opt out with `--no-agent-control`). Configure its tools and rules in **Console → Tools**.

New accounts start by auto-approving and recording escalated native tool calls. Local denials and explicit Preloop rules still apply. An admin can change the native tool approval default in **Console → Approvals**.

Every level reports the agents and extensions found on the machine by default.
The review shows the counts before setup. Skip with `--no-report-extensions`,
or turn collection off for the account in **Console → Agents → Extensions**.
See [agent discovery reporting](agent-discovery-reporting.md).

For MCP access without installing Preloop, open **Tools → More → Connect an agent** in the New UI or **Tools → Connect an agent** in Classic, choose your agent, create a tool-scoped key and run its command.

!!! tip "60 second flow"
    1. Run the install command.
    2. The CLI scans your machine and lists every supported agent it found.
    3. It opens your browser to sign in or sign up.
    4. Approve the CLI login in the browser, then return to the terminal to finish authentication and onboarding.

---

## Step 1: Install the Preloop CLI

Run this on macOS or Linux:

```bash
curl -fsSL https://preloop.ai/install/cli | sh
```

The installer:

1. Downloads the `preloop` binary into `/usr/local/bin` if it is writable, otherwise `~/.local/bin` (set `INSTALL_DIR` to choose another directory).
2. Runs `preloop agents discover --brief --no-onboard-prompt` so you can see your detected agents, one line each, **before** signing up.
3. Asks one question: sign in (default), sign up, use a self-hosted URL, or not now. To point at your own server later, run `preloop login --url https://preloop.example.com`. Picking sign-up routes the browser to `/register` instead of `/login`.
4. After authentication, runs `preloop agents onboard`. Choose a level and enter the numbers of the agents you want. An empty selection ends setup. Review your choices, then press Enter to set them up, `e` to edit or `n` to cancel.

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/signup_flow.mp4" type="video/mp4">
  </video>
  <figcaption>One command: install, discover, sign up, onboard.</figcaption>
</figure>

!!! info "Unattended installs"
    Set `PRELOOP_CONFIRM=1` (truthy values: `1`, `y`, `yes`, `true`, `on`) for unattended setup and name the agent with `PRELOOP_ONBOARD_AGENT`. Transferring a subscription login still requires interactive approval.

    ```bash
    curl -fsSL https://preloop.ai/install/cli | PRELOOP_CONFIRM=1 PRELOOP_ONBOARD_AGENT=cursor sh
    ```

!!! tip "Agent in a container, or a read-only configuration file?"
    Onboarding tests whether it can write the agent's configuration before it changes anything. When it cannot (a read-only bind mount, another owner, a read-only root filesystem), it prints the exact change for you to make and waits until `preloop agents onboard --resume "<agent>"` has checked it. See [Sandboxed and containerised agents](clients/sandboxed-agents.md).

---

## Step 2: Sign in or sign up

If this is your first time, choose **`s`** (sign up) at the prompt. The CLI opens a browser to `https://preloop.ai/register?…` and remembers the OAuth context it was about to consent to. After you create your account:

1. Preloop signs you in (no detour through the sign-in page).
2. The OAuth consent page resumes where it left off. Choose **Allow** (**Authorize CLI** in the Classic console).
3. With local loopback login, your browser lands on **`https://preloop.ai/console/agents?cli=connected`**. Return to the waiting terminal and look for **Successfully authenticated!**. The terminal waits up to five minutes for browser approval.

If you already have an account, choose **`Y`** (default) and the same flow runs from `/login` instead.

!!! tip "SSH and headless hosts"
    On a headless host the CLI uses the copy/paste flow. Force it with `preloop login --headless` or `preloop signup --headless` to skip the loopback callback. Choose **Allow** (**Authorize CLI** in the Classic console) in the browser, copy the one-time code, and paste it at **Authorization code:** in the waiting terminal. Wait for **Successfully authenticated!**, then close the browser tab. This flow stays on the code page instead of redirecting to Agents.

    The terminal has no input timeout, but the code expires five minutes after approval. If you close the tab before copying the code, reopen the URL printed in the terminal and approve again.

---

### Headless Claude Code

For a non-interactive prompt, place the MCP allow entry **after the prompt**:

```bash
claude -p "List the tools available through Preloop" --allowedTools mcp__preloop
```

This allows the Preloop server for this invocation. Claude Code disables its
claude.ai connectors while an alternate model endpoint and gateway credential
are configured. MCP-only and tools-plus-hooks setup keep the existing model login.

## Step 3: Confirm onboarding in the console

The **Agents** page lists every onboarded agent. The toolbar switches between the list, cards and canvas layouts; the canvas shows each agent connected to its tools and AI models, and you can pan and zoom it to inspect each runtime.

![The Agents page listing onboarded agents with their status, requests and spend](../assets/screenshots/guide/agents-list.png)

<figure>
  <img src="../../assets/animations/quickstart/dark/agents-onboarding.webp" alt="Preloop onboarding all detected agents and refreshing the agents canvas" style="width: 100%; border-radius: 8px;">
  <figcaption>Onboarding all detected agents refreshes the live agents canvas.</figcaption>
</figure>

Each agent shows its **onboarding state**:

| Badge | Meaning |
|-------|---------|
| `Fully onboarded` | The managed MCP entry and model gateway are configured. Only calls routed through that MCP entry reach Preloop. Agent Control still requires a loaded runtime plugin. |
| `Own model login` | The managed MCP entry is configured and model routing was turned off at onboarding: the agent keeps its own model login or key. |
| `MCP only` | The managed MCP entry is configured; no managed model gateway is configured. |
| `Gateway only` | The model gateway is configured; no managed MCP entry is configured. |
| `Waiting for local configuration` | Manual setup is pending: apply the printed change, then run `preloop agents onboard --resume <name>`. |
| `Incomplete` | Detected but not fully managed yet. Run `preloop agents onboard <name>` to connect it. |

An agent can also carry an **unverified** note when its test request through the gateway did not succeed and you kept the Preloop configuration anyway. Without that choice, onboarding restores the agent's previous configuration. Retry the request with `preloop agents validate <name> --live`. The probe does not launch the application; even a successful probe leaves application behavior unverified.

Batch onboarding continues past individual failures. Use `--verbose` for the detailed per-agent results.

You can also start onboarding from **Onboard existing agent** at the top right of the page. The dialog shows the same CLI commands with copy buttons for users who want to step through manually.

---

## Step 4: Useful CLI commands

These are the commands the installer wires up for you. They also work standalone:

```bash
preloop login                  # OAuth login (loopback or copy/paste)
preloop signup                 # Same OAuth flow, but lands on the sign-up page
preloop auth status            # Show the active token + API URL
preloop auth logout            # Forget local credentials

preloop agents discover        # Detect local agents, then offer the onboarding review
preloop agents onboard --all --yes  # Explicitly select all runnable agents
preloop agents onboard <name>  # Explicitly onboard a known agent
preloop agents control enable <name> # Send prompts to a connected agent from the console
preloop agents approvals enable <name> # Add missing approval hooks, nothing else
preloop agents validate <name> # Verify MCP, gateway, and Agent Control readiness

preloop policy list            # List policy versions, newest first
preloop policy validate <file> # Validate YAML before applying
preloop policy apply <file>    # Apply a policy
preloop approvals pending      # List approvals waiting on you
```

To undo setup, run the offboard command printed in the receipt (`preloop agents offboard <name>`). If you skipped the Preloop runner, run `preloop runner setup` to add it later. For the meaning of each level and every flag, see [Onboarding levels](cli.md#onboarding-levels).

---

## What's Next?

<div class="grid cards" markdown>

-   :material-shield-key: **Layer policies on top**

    ---

    Now that your agents go through Preloop, set up allow / deny / approval rules.

    [**Continue to Part 1: Safety Layer**](quickstart.md)

-   :material-flow-chart: **Build agentic flows**

    ---

    Trigger your prelooped tools from event-driven Flows.

    [**Continue to Part 2: Flows**](quickstart-flows.md)

-   :material-cellphone: **Approve from your phone**

    ---

    Install the mobile app to approve risky tool calls on the go.

    [**Mobile apps**](clients/mobile-apps.md)

-   :material-console: **CLI reference**

    ---

    Full reference for every `preloop` subcommand and flag.

    [**CLI Reference**](cli.md)

</div>
