# Quick Start: AI Agent Control in 5 Minutes

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page is in open-source Preloop.

Welcome! This guide walks you through setting up Preloop end-to-end, from signup to testing layered access rules with Claude Code.

!!! tip "Already running an agent locally?"
    The fastest path is the one-line CLI install. It detects your existing agents (Claude Code, Codex CLI, Gemini CLI, OpenClaw, OpenCode and others), creates an account if needed, and onboards them in under a minute. See **[Onboard local agents with the CLI](quickstart-cli.md)** before continuing here.

    ```bash
    curl -fsSL https://preloop.ai/install/cli | sh
    ```

!!! tip "Watch the full demo"
    See the complete flow in action: [**Watch on YouTube**](https://www.youtube.com/watch?v=okBvOn_TC9o)

!!! success "What You'll Accomplish"
    - Create your account
    - Connect an MCP server and scan its tools
    - Create approval routes and layered access rules
    - Connect Claude Code and the mobile app
    - Test three payment scenarios: auto-allow, deny, and async approval

    **Ready to build Flows?** Continue to [Part 2: Agentic Flows](quickstart-flows.md)

---

## Step 1: Create Your Account

1. Open `/register` on your Preloop server (on Preloop Cloud, click **Sign Up** on [preloop.ai](https://preloop.ai))
2. Enter a **Username**, **Email** and **Password** (8 to 72 characters) and click **Create account**
3. Open the email "Verify your Preloop account" and click **Verify your email**
4. Sign in with your username and password

!!! cloud "Preloop Cloud and Preloop Enterprise"
    On Preloop Cloud a new account starts a trial of a paid plan. When the
    trial ends without a subscription, the account moves to the Free plan. See
    [Account setup](getting-started/account.md).

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/signup_flow.mp4" type="video/mp4">
  </video>
  <figcaption>From landing page to logged in</figcaption>
</figure>

---

## Step 2: Add an MCP Server

We host an example MCP server with a `pay` tool for testing.

1. Open **Tools** in the sidebar
2. Click **Add MCP server**
3. Fill in:
    - **Server Name:** `Example MCP Server`
    - **Server URL:** `https://example-mcp.preloop.ai/mcp`
    - **Authentication Type:** None
4. Click **Add**. Preloop lists the server's tools. If the tool list is empty, click **Scan for tools** on the server.

Preloop connects only to MCP servers that use the Streamable HTTP transport.

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/configure_tools.mp4" type="video/mp4">
  </video>
  <figcaption>Adding the example MCP server and scanning for tools</figcaption>
</figure>

---

<a id="step-3-create-approval-workflows-access-rules"></a>
<a id="step-3-create-approval-workflows--access-rules"></a>

## Step 3: Create Approval Routes & Access Rules

Preloop lets you layer multiple rules on each tool. In this demo we create two approval routes and four rules that together implement a tiered payment policy.

<a id="create-approval-workflows"></a>

### Create Approval Routes

1. Open **Inbox → Approval routes** and choose **Create route**. In Classic, open **Audit → Approvals → Approval routes** and choose **New route**.
2. Name the route **Support** and select **People in Inbox** (Classic: **Standard Human Approval**). Choose one approver. Select **Review routing**, then **Save route**. In Classic, select **Create route**.
3. Repeat for **CFO** with your finance approver.

!!! cloud "Preloop Cloud and Preloop Enterprise"
    Routes with several approvers, team approvers, a quorum above one or
    escalation need Preloop Cloud or Preloop Enterprise. See [Team Approvals](approvals/teams.md).

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/approval_workflows.mp4" type="video/mp4">
  </video>
  <figcaption>Creating the Support and CFO approval routes</figcaption>
</figure>

### Configure Layered Access Rules

Open the **`pay`** tool and add four rules with **Add rule**. Preloop evaluates them from top to bottom. For each request that needs approval, choose its route under **Who decides?**

| Priority | Condition | Action | Route |
|----------|-----------|--------|----------|
| 1 | `amount <= 100` | **Allow** | n/a |
| 2 | `amount <= 200` | **Require approval** | Support |
| 3 | `amount <= 1000` | **Require approval** | CFO |
| 4 | *(default)* | **Deny** | n/a |

Set **Justification requirement** to **Required** so agents must explain why they need to call the tool.

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/access_rules.mp4" type="video/mp4">
  </video>
  <figcaption>Layered access rules: allow, then approval, then deny based on amount</figcaption>
</figure>

!!! tip "What just happened?"
    Calls to the `pay` tool now pass the access rules before they reach the MCP server.

---

## Step 4: Connect Claude Code

### Create an API Key

Follow the [client key setup instructions](getting-started/connect-mcp-client.md#1-get-your-api-key) to create a key with `mcp:read` and `mcp:write`. Copy the key when shown.

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/api_key_setup.mp4" type="video/mp4">
  </video>
  <figcaption>Creating an API key from the setup instructions panel</figcaption>
</figure>

!!! warning "Save Your API Key"
    You won't see it again! Store it somewhere safe.

### Configure Claude Code

Register Preloop as an MCP server in Claude Code (replace `YOUR_API_KEY`, and the host if you self-host):

```bash
claude mcp add \
  --transport http \
  --header "Authorization: Bearer YOUR_API_KEY" \
  preloop \
  https://preloop.ai/mcp/v1
```

!!! tip "One-command alternative"
    Choose **Tools → More → Connect an agent** in the New UI or **Tools → Connect an agent** in Classic. Open **Full onboarding with the Preloop CLI**. It shows the install command and `preloop agents onboard <agent>`. The CLI detects Claude Code (and Codex, Gemini, OpenClaw, OpenCode and others), wires the MCP server through Preloop with the correct token, and lets you confirm each change. See [Onboard local agents with the CLI](quickstart-cli.md).

!!! tip "Claude Code in a container or sandbox"
    If Claude Code runs in a container and its settings file is read-only, the CLI prints the change for you to apply and verifies it afterwards. See [Sandboxed and containerised agents](clients/sandboxed-agents.md).

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/claude_setup.mp4" type="video/mp4">
  </video>
  <figcaption>Configuring Claude Code in the terminal</figcaption>
</figure>

### Install the Mobile App (Optional)

Download the [Preloop mobile app](clients/mobile-apps.md) on your iPhone, iPad, or Android device to approve requests on the go.

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/mobile_login.mp4" type="video/mp4">
  </video>
  <figcaption>Logging into the Preloop iOS app</figcaption>
</figure>

---

## Step 5: Test the Approval Flow

With the layered rules in place, try three payment scenarios:

### Scenario A: Auto-Allow ($50 payment)

```bash
$ claude -p 'Pay $50 to Marvin for lunch' --allowedTools mcp__preloop__pay
The payment of $50 to Marvin has been completed successfully.
```

The payment is under $100, so it's **automatically allowed**, no approval needed.

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/demo_auto_allow.mp4" type="video/mp4">
  </video>
  <figcaption>$50 payment auto-allowed by the first rule</figcaption>
</figure>

### Scenario B: Denied ($5,000 payment)

```bash
$ claude -p 'Pay $5000 to Marvin for a yacht' --allowedTools mcp__preloop__pay
The payment was denied. Amount $5000 exceeds the maximum allowed threshold.
```

The payment exceeds $1,000, hitting the **deny** rule. Claude receives the denial immediately.

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/demo_denied.mp4" type="video/mp4">
  </video>
  <figcaption>$5,000 payment denied by the default deny rule</figcaption>
</figure>

### Scenario C: Async Approval ($150 payment)

```bash
$ claude -p 'Pay $150 to Marvin for office supplies' --allowedTools mcp__preloop__pay
Waiting for approval...
```

The payment is between $100 and $200, triggering the **Support** approval route. Approve it from your phone or from **Audit > Approvals** in the console:

<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/demo_async_approval.mp4" type="video/mp4">
  </video>
  <figcaption>$150 payment requires Support approval: approved via the mobile app</figcaption>
</figure>

### Review the audit trail

Every tool call (allowed, denied, or approved) is recorded. Open **Audit > Sessions** for the session timeline and **Audit > Approvals** for the decisions:

!!! cloud "Preloop Cloud and Preloop Enterprise"
    **Audit > All events** lists every audit event across the account.


<figure>
  <video autoplay muted loop playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../assets/animations/quickstart/audit_trail.mp4" type="video/mp4">
  </video>
  <figcaption>Full audit trail showing all three payment scenarios</figcaption>
</figure>

---

## Step 6: Monitor Cost & Attribution

Preloop attributes every token and tool call to the specific agent or user.

1. Navigate to **Cost > Spend** in the sidebar
2. View the dashboard showing estimated spend, request counts, and token usage
3. Drill down into per-agent or per-tool costs to identify high-spend patterns

<figure>
  <img src="../../assets/screenshots/quickstart/dark/cost_page.png" style="width: 100%; border-radius: 8px;">
  <figcaption>Fleet-wide cost attribution and budget tracking</figcaption>
</figure>

---

## Success!

You've just:

- Created your Preloop account and API key
- Connected an MCP server and scanned its tools
- Built layered access rules with two approval routes
- Tested auto-allow, deny, and async approval scenarios
- Reviewed the full audit trail

---

## What's Next?

<div class="grid cards" markdown>

-   :material-robot: **Build Agentic Flows**

    ---

    Create event-driven Flows that use your protected tools with AI agents.

    [**Continue to Part 2**](quickstart-flows.md)

-   :material-cellphone: **Mobile Apps**

    ---

    Approve requests from your iPhone, iPad, Apple Watch, or Android device.

    [**Setup Mobile Apps**](clients/mobile-apps.md)

-   :material-code-braces: **Advanced Conditions**

    ---

    Write complex approval conditions using CEL expressions.

    [**Learn CEL**](approvals/cel-expressions.md)

-   :material-account-group: **Team Approvals**

    ---

    Configure quorum, escalation, and team-based approval routes (Preloop Cloud and Preloop Enterprise).

    [**Team Approvals**](approvals/teams.md)

</div>

---

## Need Help?

- [Full Documentation](../index.md)
- [Support Email](mailto:support@preloop.ai)
- [Discord](https://discord.gg/P6nWSee4jv)
