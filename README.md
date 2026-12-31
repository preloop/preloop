# <img alt="Preloop Logo" src="frontend/public/assets/preloop-badge.png" style="height: 22px;" height="22px" /> Preloop

[![CI](https://img.shields.io/github/actions/workflow/status/preloop/preloop/ci.yml?branch=main&label=CI)](https://github.com/preloop/preloop/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/preloop/preloop)](https://github.com/preloop/preloop/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/preloop)](https://pypi.org/project/preloop/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/15223/badge)](https://www.bestpractices.dev/projects/15223)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/preloop/preloop/badge)](https://scorecard.dev/viewer/?uri=github.com/preloop/preloop)
[![Preloop MCP connector](https://glama.ai/mcp/connectors/io.github.preloop/preloop/badges/score.svg)](https://glama.ai/mcp/connectors/io.github.preloop/preloop)

**The open-source AI agent control plane and software factory.**

Preloop sits between your AI agents and the tools and models they use. You see what each agent does and what it costs, you set what it may do, and you are asked before it does something risky. The same service runs agents for you when an issue or a pull request arrives, under the same rules.

Apache 2.0. Self-host it with Docker Compose or Helm, or start on [Preloop Cloud](https://preloop.ai).

<p align="center">
  <a href="#quickstart"><b>Quickstart</b></a> ·
  <a href="https://docs.preloop.ai"><b>Docs</b></a> ·
  <a href="https://www.youtube.com/watch?v=AK2OMIHdjow"><b>Preloop in 100 seconds</b></a> ·
  <a href="https://preloop.ai"><b>Preloop Cloud</b></a> ·
  <a href="https://discord.gg/P6nWSee4jv"><b>Discord</b></a>
</p>

<p align="center">
  <a href="frontend/public/assets/screenshots/quickstart/dark/overview.webp"><img alt="The Preloop console on our own account: gateway and tool traffic, agents with their token use and spend, and a monthly budget" src="frontend/public/assets/screenshots/quickstart/dark/overview.webp" style="width: 100%; max-width: 1135px; border-radius: 12px;" /></a>
</p>

## What you get

- **See every agent.** One command finds the agents already on a machine and routes them through Preloop. Each session becomes one timeline of tool calls, model calls, policy decisions, approvals and spend.
- **Know what they cost, and cap it.** An OpenAI-, Anthropic- and Gemini-compatible gateway attributes every model call to an agent, session, API key or flow. Budgets warn at a soft limit and stop at a hard one.
- **Choose which tools an agent sees.** Group servers and individual tools under a named MCP endpoint. Add read-only or per-tool rules and assign the tool set to a member, team, agent, key or signed-in client. An API without an MCP server can be [added from its OpenAPI document](docs/guide/tools/rest-api.md). [Tool sets](docs/guide/tools/tool-sets.md) · [Search tools on demand](docs/guide/tools/external-mcp.md#discovery-mode-for-agents) · [Select read tools for Code Mode](docs/mcp-code-worker.md#enable-reviewed-reads) · [Save a reviewed flow](docs/mcp-code-worker.md#save-a-reviewed-flow) · [Prefix built-in tools](docs/guide/tools/external-mcp.md#prefix-built-in-tools)
- **Check a script before it runs.** [Describe the rules in English](docs/guide/tools/policy-generation.md#describe-rules-for-an-executor) and review example decisions. [Test an upstream MCP executor as a caller](docs/guide/tools/code-call-inspection.md#test-as-a-caller) to see which saved rule applies to the whole script.
- **Use local MCP tools.** [Connect a server on your computer](docs/guide/tools/runner-mcp.md) through the runner. It starts private to you.
- **Choose the upstream identity.** Use OAuth for members and a restricted key or dedicated account for each agent on the same MCP server. An agent can also use a member’s connection with consent. [Upstream connections](docs/guide/tools/upstream-connection-modes.md)
- **Set what agents may do.** Allow, deny or hold any tool call. [Scope a restriction to one member, agent or signed-in MCP client](docs/guide/tools/external-mcp.md#choose-who-a-rule-applies-to). Rules are YAML with CEL conditions that read the arguments, not only the tool name. They cover MCP tools and, for agents with hooks, built-in tools such as `Bash` and `Edit`.
- **Decide from wherever you are.** A held call reaches you on your phone, watch, Slack, Mattermost, Teams, email, a webhook or the CLI, with its arguments and the rule that stopped it.
- **Put agents to work.** Flows start an agent when an issue, pull request, webhook, schedule or CI job fires. The work comes back as a pull request you review, and every step is governed and on the same timeline.

No SDK and no changes to agent code. Works with Claude Code, Codex CLI, OpenCode, Cursor, Gemini CLI, Copilot CLI, Pi, DeepSeek Harness, Hermes, OpenClaw, Devin and any MCP client (connect it to `/mcp`). [What each agent supports](docs/guide/cli.md#support-levels).

## Quickstart

### Your team uses Claude Team or Enterprise

Open **Settings > Claude organization** in Preloop. Connect the organization, choose **Discovery and enforcement**, then have a Claude owner merge one block into managed settings in claude.ai. Members get extension inventory and checks when they start Claude Code with the organization login. No CLI install is needed. [Set up the organization and check coverage](docs/guide/clients/claude-organization.md).

### Anything else

For other agents, seats outside the organization login, or a developer who wants local routing or flows, run the installer in a terminal. Set `PRELOOP_URL` to your own instance for self-hosting.

```bash
curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL=https://preloop.ai sh
```

The installer stops if the CLI download fails its checksum check. It offers to sign you in and onboard the agents it finds. Full onboarding backs up settings and offers supported approval hooks, model spend tracking and a runner.

On Windows, use PowerShell.

```powershell
$env:PRELOOP_URL = 'https://preloop.ai'
irm https://preloop.ai/install/cli.ps1 | iex
```

<p align="center">
  <img alt="Preloop onboarding local agents: Claude Code, Codex CLI, Cursor, Gemini CLI, Hermes and OpenClaw appear on the agents canvas as they connect" src="frontend/public/assets/screenshots/quickstart/dark/agents-onboarding.webp" style="width: 100%; max-width: 720px; border-radius: 12px;" />
</p>

**Self-host instead.** Your data stays on your machine:

```bash
# 1. The stack, with Docker Compose
curl -fsSL https://preloop.ai/install/oss | sh

# 2. The CLI, pointed at your stack
curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL=http://localhost:3000 sh
```

The console is at `http://localhost:3000`. New users start in the [new console](docs/architecture/frontend.md#new-console-frame-srcviewsauthedconsole-shellts-srcutilsconsole-preferencests). Existing users keep their current console. Anyone can switch between New and Classic from the person menu. For TLS, SMTP, upgrades and Kubernetes see [Install the OSS stack](https://docs.preloop.ai/self-hosting/installation/), the Helm chart in [`helm/preloop`](helm/preloop) and the [compatibility policy](docs/compatibility.md).
Public password signups can require [self-hosted ALTCHA proof of work](helm/preloop/README.md#registration-proof-of-work).

More ways in: [CLI quickstart](docs/guide/quickstart-cli.md) · [scripted and unattended onboarding](docs/guide/cli.md#agents) · [Claude Code on a subscription login](docs/guide/clients/claude-code.md) · [Claude organization settings](docs/guide/clients/claude-organization.md) · [rollout through MDM](docs/operations/mdm-recipes.md)

### Which path covers what

| Coverage | Organization plugin | Plugin + background agent | CLI onboarding | MDM |
| --- | --- | --- | --- | --- |
| Claude Code extensions | Skills, commands, subagents, plugins | Also hooks and MCP servers | Full inventory | With a collector |
| Other agents | No | Inventory, including Codex extensions | Selected agents | As deployed |
| Scans with editor closed | No | Daily by default | With runner | Scheduled by IT |
| Runtime denial | Claude extensions | Also checks local pins at use | With supported hooks | With deployed controls |
| Model routing | Optional for Claude | Same organization option | Per agent | As configured |
| Human approval | Preloop MCP tools | Also built-in tools with opt-in local setup | Also supported built-in tools | With provisioned hooks |
| API key or cloud-provider seats | No | No | Yes | Yes |

Claude Code hooks have time limits. If a decision arrives too late, the developer may need to retry.


## Three things to try first

**1. Look at what your agents spend.** After onboarding, open the console. The Overview shows tokens and estimated spend per agent, and **Cost** breaks it down by model, session, API key and flow. Set a monthly budget there. [Cost and budgets](docs/guide/concepts/cost-analytics.md)

**2. Hold a risky command for approval.** Rules decide what agents can do. [Approval routes](docs/guide/concepts/safety-layer.md#approval-routes) decide who reviews a request and what happens if nobody answers. Flows are automations Preloop runs.

In **Inbox → Approval routes** (Classic: **Audit → Approvals → Approval routes**), create a route and select it under **Who decides?** in the rule editor. You can also use a policy file. This example holds deployment commands for review and asks the agent to explain why it needs to run them.

```yaml
version: "1.0"
metadata:
  name: "Production safeguards"

approval_routes:
  - name: "deploy-approval"
    timeout_seconds: 600
    timeout_decision: decline
    approvals_required: 1

tools:
  - name: "bash"
    source: builtin
    approval_route: "deploy-approval"
    justification: required
    conditions:
      - expression: "args.command.contains('deploy') && args.command.contains('production')"
        action: require_approval
        condition_type: cel
```

```bash
preloop policy apply production-safeguards.yaml
```

Use [Ask agents why](docs/guide/approvals/justification.md) to set an account default and override it for individual tools. The request arrives where you are. If nobody answers within ten minutes, the call is declined. [Policy as code](docs/guide/concepts/policy-as-code.md) · [Propose policy changes over MCP](docs/guide/tools/management.md) · [Approval channels](docs/guide/approvals/notifications.md) · [Timeout decisions](docs/guide/approvals/timeout-decisions.md)

<p align="center">
  <img alt="An approval request on a phone: the payment and its arguments, how long it waits, a comment field, Approve and Deny" src="frontend/public/assets/screenshots/quickstart/dark/approval-phone.webp" style="width: 100%; max-width: 390px; border-radius: 12px;" />
</p>

**3. Put a reviewer on every pull request.** Connect a repository, create a flow from the Pull Request Reviewer preset and pick a model. Each pull request then gets one summary comment and inline comments, which are resolved as the findings are fixed. [Pull Request Reviewer](docs/guide/flows/pull-request-review.md) · [Create a flow](docs/guide/flows/creating-flows.md)

## The software factory

A software factory, as we mean it: agents wired to your tracker and your CI, doing bounded work that people sign off.

Each step in it is a loop: something starts an agent, its work is checked, and it retries or stops. Designing those loops is what people now call loop engineering. Loop engineering is the practice, the software factory is what you get when the loops are connected, and Preloop runs both: every loop gets a trigger, a budget, a tool policy and a record.

1. An issue or pull request event arrives from GitHub, GitLab, Bitbucket, Jira or Azure DevOps. A webhook, a schedule or a CI job works too.
2. A flow starts an agent on your own runner, or in a container the server starts.
3. Every tool call passes the same firewall and approvals as your own agents. Every model call counts against the flow's budget. A flow can [try another model](docs/guide/flows/model-routing.md#fallback-models) when a provider is unavailable.
4. The agent opens a pull request. The reviewer flow reviews it, and review or CI feedback resumes the work on the same branch.
5. You review and merge. You can steer a running agent with a note from the console or your phone at any point.

[25 presets](backend/presets/README.md) ship in this repository. Some of them:

- [Review every pull request](docs/guide/flows/pull-request-review.md)
- [Implement an issue and act on review feedback](docs/guide/flows/automated-issue-implementation.md)
- [Triage new issues](docs/guide/flows/issue-triage.md)
- [Check CI every day and repair what keeps breaking](docs/guide/flows/daily-ci-qa-review.md)
- [Report every week on what landed](docs/guide/flows/delivery-report.md)
- [Verify an SBOM and check it against known exploits](docs/guide/flows/security-audit-presets.md)

Or write your own: [flows quickstart](docs/guide/quickstart-flows.md) · [triggers](docs/guide/flows/flow-triggers.md) · [private runners](docs/guide/runners/your-machine.md) · [run a flow from GitHub Actions](docs/guide/flows/github-actions.md)

We build Preloop this way. Pull requests in this repository are reviewed by the Pull Request Reviewer flow: look for the `preloop` comments on any recent one. [Watch the loop on video](https://www.youtube.com/watch?v=SsoNWnH__ZQ).

## What is inside

One Apache 2.0 stack for jobs that teams otherwise buy from several vendors.

| | What it does | Instead of |
|---|---|---|
| **[MCP firewall](docs/guide/concepts/safety-layer.md)** | Allow, deny, hold for approval or require a justification on any tool call. Ordered rules in YAML and CEL. [Let read-only SQL queries run](docs/guide/tools/sql-inspection.md) and hold writes for approval. Apply approval rules across a server’s tools and review or revoke signed-in MCP clients. | MCP gateways |
| **[AI model gateway](docs/guide/concepts/model-gateway.md)** | OpenAI-, Anthropic- and Gemini-compatible endpoints. Allowed-model lists, token accounting, attribution. | LiteLLM, Kong AI |
| **[Cost and budgets](docs/guide/concepts/cost-analytics.md)** | Spend by model, agent, session, API key and flow. Budgets on the account, a flow, an API key or an agent. A [session optimizer](docs/guide/cost/session-optimization.md) that checks each saving with a replay. | FinOps dashboards, vendor billing exports |
| **[Human approvals](docs/guide/approvals/notifications.md)** | Phone, watch, Slack, Mattermost, Teams, email, webhook or `preloop approvals`. [Correct a call](docs/guide/approvals/correct-a-call.md) before you approve it. Agents can also ask you a question with `ask_user`, or with opt-in human items file a question with a kind and a due date and pick the answer up in a later session. | Custom Slack bots |
| **[Session timeline](docs/guide/concepts/runtime-sessions.md)** | Tool calls, model calls, policy decisions, approvals, spend and outcomes for every session, searchable. | Langfuse, LangSmith, AgentOps |
| **[Flows](docs/guide/quickstart-flows.md)** | Start an agent from a tracker event, a webhook, a schedule or a CI job, with the same firewall, approvals and budgets. | Custom CI glue, AgentCore Runtime |
| **[Private runners](docs/guide/runners/your-machine.md)** | Run flow agents on your own machines over an outbound WebSocket. | Self-managed CI runners |
| **[Agent Control](docs/guide/operator-notes.md)** | Talk to running agents and steer them with operator notes from the console, phone or watch. | Terminal access |
| **[Subsession supervision](cli/README.md#supervise-worker-processes)** | Launch workers under a session, wait for their results, and inspect or stop the process tree. | CLI and Sessions |
| **[Fleet map](docs/guide/fleet-map.md)** | People, devices, agents, models and observed work in one map. | Spreadsheets |
| **[Audit and evidence](docs/guide/flows/security-audit-presets.md)** | A hash-chained audit trail with retention, legal holds and signed exports. Presets that write evidence packs for CRA- and EU AI Act-style reviews. Evidence, not a certification. | Custom GRC folders |

```text
AI agent → Preloop → [Policy]  → allow / deny / hold for approval → tool
                   → [Gateway] → budget + attribution             → model
                   → [Session] → timeline, spend, audit trail
```

Also in the box: [OpenAI, Anthropic, Google, Bedrock, Azure OpenAI, OpenRouter and local models](docs/guide/providers/index.md) · [chat in Slack, Mattermost, Discord and Teams](docs/chat-connections.md) · [account kill switch](docs/guide/account-kill-switch.md) · [restricted CI identity](docs/guide/flows/restricted-ci.md) · [session search](docs/guide/session-saved-searches.md) · [OTLP export](docs/guide/observability-otlp.md) · [DORA exports](docs/guide/dora-agent-slice.md) · [runtime plugins](docs/guide/integrations/agent-control-runtime-adapters.md) · [everything else](docs/guide/functionality.md)

## Open-source alternative to AWS Bedrock AgentCore

Same core jobs (runtime, gateway, identity, observability, policy), vendor-neutral and self-hostable. Full comparison: [preloop.ai/vs/aws-agentcore](https://preloop.ai/vs/aws-agentcore).

| | Preloop | AWS Bedrock AgentCore |
|---|:---:|:---:|
| Open source (Apache 2.0) | Yes | No |
| Self-hostable (VPC / on-prem) | Yes | No |
| Policy-as-code (YAML + CEL) | Yes | Limited |
| MCP-native tool governance | Yes | Partial |
| Human approvals (mobile, Slack, webhook) | Yes | Limited |
| Onboard existing local agents (`preloop agents discover`) | Yes | No |

Also compare: [LiteLLM](https://preloop.ai/vs/litellm), [Portkey](https://preloop.ai/vs/portkey), [Helicone](https://preloop.ai/vs/helicone), [MintMCP](https://preloop.ai/vs/mintmcp), [Lunar](https://preloop.ai/vs/lunar), [Runlayer](https://preloop.ai/vs/runlayer), [Zenity](https://preloop.ai/vs/zenity).

## Open source and editions

Governance itself is open source: the firewall, the gateway, every model provider, flows, private runners, single-approver workflows, budgets, session search and the audit trail. **Preloop** is this repository. It supports several users and teams on one account, with no roles between them.

**Preloop Cloud** (hosted at [preloop.ai](https://preloop.ai)) and **Preloop Enterprise** (self-hosted, commercial) add the organizational layer and include support plans:

| | Preloop | Cloud / Enterprise |
|---|:---:|:---:|
| Firewall, gateway, flows, runners, approvals, budgets, audit trail | Yes | Yes |
| Several users, invitations and teams on one account | Yes | Yes |
| Custom roles, RBAC/ABAC and resource access rules | No | Yes |
| Single sign-on (OIDC, SAML) with IdP group mapping | No | Yes |
| Budgets per user or team; multi-approver routing, quorum and escalations | No | Yes |
| Subaccounts, pooled billing, governance reviews, advanced reporting | No | Yes |

[Full edition comparison](docs/guide/functionality.md#editions) · [Pricing](https://preloop.ai/pricing)

**Your data.** Self-hosted, nothing leaves your network except a daily pseudonymous version check, which `PRELOOP_DISABLE_TELEMETRY=true` turns off. On Preloop Cloud, sessions are stored only to give you search, audit trails, cost reports and policy enforcement. They are not used to train models and are not sold or shared. [Security and privacy](docs/security/security-privacy.md#your-data)

## Docs and community

| If you need | Read |
|---|---|
| Guides for operators and every supported agent | [docs.preloop.ai](https://docs.preloop.ai) |
| How the system fits together | [ARCHITECTURE.md](ARCHITECTURE.md), then one chapter under [`docs/architecture/`](docs/architecture/) |
| Commands, DB/CRUD rules, the Lit frontend | [AGENTS.md](AGENTS.md) |
| The pull request process | [CONTRIBUTING.md](CONTRIBUTING.md); maintainers follow the [release process](./docs/releasing.md) |
| Help, feedback and the founder's build log | [Discord](https://discord.gg/P6nWSee4jv) |
| To report a vulnerability | [SECURITY.md](SECURITY.md) |

Windows CI tests run in the scheduled nightly dispatch. Final releases require Windows
Defender validation of the release binaries, and prereleases can publish if
that validation fails. See the [GitHub Actions runner guide](.github/self-hosted-runners.md).

## License

[Apache License 2.0](LICENSE). Copyright (c) 2026 Spacecode AI Inc.

Release assets carry signed Sigstore build provenance and checksums ([verification](./docs/release-verification.md)), and every release image passes an [SBOM audit gate](./docs/release-sbom-audit.md). Windows binaries follow the [code signing policy](./docs/code-signing-policy.md). Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).
