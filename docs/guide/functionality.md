# What Preloop includes

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Preloop has three surfaces: the web console, the API (MCP endpoint and model gateway), and the mobile and watch apps. Contributors looking for internals should read the [architecture chapters](../architecture/overview.md).

## Console

The **Console** is the web-based interface where you manage your organization, configure tools, monitor agent activity, and inspect model traffic. It provides a unified view of your issue trackers, automation flows, managed agents, runtime sessions, and governance state.

*   **Overview**: Metrics including active runtime sessions, recent tool-call volume, daily model spend, and system status.
*   **Cost**: Spend trends, attribution by model/agent/session, and budget-health signals (Preloop Cloud and Preloop Enterprise add budget-policy configuration behind feature flags).
*   **Audit > Sessions and optimization**: Per-session timelines with the session-optimization loop (analyze, one-click apply, replay-verify) in the **Optimize** tab.
*   **Trackers**: Connect issue trackers (Jira, GitHub, GitLab) that flows and tools work against.
*   **Flows**: Create and configure event-driven agentic workflows.
*   **Agents**: Inspect enrolled agents, recent sessions, captured gateway interactions, operator-driven session lifecycle actions, and live Agent Control presence/commands where the runtime adapter is connected.
*   **Models**: Configure reusable models, secret-backed credentials, gateway routing, and per-model usage visibility.
*   **Tools** and **Rules**: The tool catalogue and access rules. Choose who decides requests in **Inbox → Approval routes**.
*   **Settings**: Account, records retention, API keys, runners, webhooks, notifications and the emergency kill switch.

!!! cloud "Preloop Cloud and Preloop Enterprise"
    **Users**, **Teams** and **Invitations** appear in the console when user and team management are enabled.

## API

The **API** serves as the gateway for all interactions. It implements the **Model Context Protocol (MCP)** for tool use and the model-gateway endpoints for managed model traffic.

*   **MCP Server**: Securely exposes tools to AI agents.
*   **Model Gateway**: Provides OpenAI-compatible and Anthropic-compatible ingress so managed runtimes can send model traffic through Preloop instead of using direct provider credentials.
*   **Approval Engine**: Intercepts sensitive tool calls and routes them for human approval based on defined policies.
*   **Subject-Scoped Governance**: Evaluates account defaults together with managed-agent and API-key scope for tool visibility, tool rules, and allowed models.
*   **Authentication**: Handles user sessions, API tokens, and short-lived runtime credentials with runtime-principal attribution.
*   **Observability**: Records gateway usage, execution-scoped gateway events, runtime-session activity, and audit trails for operator review.
*   **Agent Control**: Provides the managed-agent WebSocket and operator command endpoint. The CLI provisions credentials/config and installs or verifies native runtime plugins via `preloop agents install-plugin`. Live agent behavior requires OpenClaw, Hermes, or another runtime to load the plugin that owns reconnect/backoff, heartbeat/status events, capability advertisement, command receipt, and message execution/injection into the active session.

## Mobile and watch apps

Stay connected and manage approvals on the go with the **Preloop** native applications.

These apps are **not open source**, but they work with Preloop Cloud and with self-hosted Preloop and Preloop Enterprise deployments.

*   **iPhone App**: Full access to your dashboard, issues, approval requests, and scaffolded Agent Control voice turns. Push notifications ensure you never miss a critical decision.
*   **Apple Watch App**: Quick approvals, status checks, and scaffolded dictation for short Agent Control messages right from your wrist.
*   **Android App**: Approval review, push notifications, and scaffolded Agent Control voice turns. Google Assistant/App Actions are invocation or deep-link handoff surfaces, not arbitrary background voice transports.

## Editions

Unqualified **Preloop** is the open-source edition (Apache 2.0, self-hosted). **Preloop Cloud** is the hosted service at [preloop.ai](https://preloop.ai). **Preloop Enterprise** is the commercial self-hosted edition. Cloud and Enterprise include support plans.

Governance itself is open source: every model provider, flows, private runners, session search, operator notes, the audit trail, single-approver workflows and budgets scoped to the account, a flow, an API key or a managed agent. What is commercial is the organizational layer on top:

| Feature | Preloop (open source) | Preloop Cloud / Preloop Enterprise |
|---|:---:|:---:|
| Audit collection, query API, and console | Yes | Yes |
| Audit hash chain and verification, retention, legal holds, signed exports (Settings > Records) | Yes | Yes |
| Multiple users, invitations, teams and team membership | Yes | Yes |
| Membership offboarding with personal credential revocation and retained account automation | Yes | Yes |
| Per-user devices, runners and agents; basic approvals and usage views | Yes | Yes |
| Isolation between accounts | Yes | Yes |
| Roles, owner protection, RBAC/ABAC, resource access rules and sharing | No | Yes |
| Subaccounts, pooled billing, fleet findings | No | Yes |
| Authenticator-app two-factor sign-in, recovery codes and passkeys | Yes | Yes |
| Single sign-on (OIDC, SAML), verified domains, IdP group mapping, SSO enforcement with owner break-glass | No | Yes |
| Governance reviews, advanced reporting | No | Yes |
| Budgets scoped to a user or a team, budget notification routing | No | Yes |
| Multi-approver routing, quorum, escalations | No | Yes |

Preloop (open source) supports multiple users on one account, with no access controls between them: every user of an account can do everything in that account, including inviting and removing colleagues and managing teams. Accounts stay isolated from each other. Public signup, if enabled, creates a separate account. All access control (roles, owner protection, RBAC/ABAC) is in Preloop Cloud and Preloop Enterprise.

On Preloop Cloud, billing owners can compare usage from the previous three completed months in Account settings before requesting a plan-change quote.

## For Contributors

The main repository ships a scripted end-to-end rig at
[`scripts/e2e-rig`](https://github.com/preloop/preloop/tree/main/scripts/e2e-rig):
it installs a pinned open-source release on a VM behind TLS, onboards every
discoverable agent with the CLI, exercises the gateway and optimization loop,
then offboards and asserts each agent's config was restored, recording
browser and terminal footage along the way. See its README for requirements
and usage; it always runs with `PRELOOP_DISABLE_TELEMETRY=true`.
