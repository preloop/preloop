# Preloop Architecture

Preloop is an open-source, responsible AI automation platform. It can proxy tools from MCP servers, optionally adding a human approval layer with configurable policies. It provides event-driven agentic flows to intelligently automate common tasks using the agent harnesses registered in `preloop.agents.factory`: OpenHands, Aider, Codex CLI, Gemini CLI, OpenCode, Pi and DeepSeek Harness. It integrates with issue and code tracking systems such as Jira, GitHub, GitLab, Bitbucket Cloud and Azure DevOps, both for listening to events and for ingesting issues, comments, documentation and code. By leveraging vector-based similarity search, Preloop detects duplicate and overlapping issues, detects unmapped dependencies, evaluates compliance metrics, and offers intelligent suggestions to streamline workflows. The architecture now also includes Preloop-owned model-gateway surfaces so managed runtimes can route model traffic through a central enforcement point for telemetry, budgets, session observability, and secret custody. The architecture emphasizes flexibility, performance, and ease of integration, providing access via a REST API, a web UI, and an MCP server for various clients.

ARCHITECTURE.md is the map. Read one chapter under `docs/architecture/` for the subsystem you are changing. Do not load every chapter for context.

Execution credential fingerprints are shared by output persistence and the model
gateway. Container and runner capture mask the same issued values before delivery;
see [agent isolation](docs/security/agent-isolation.md) for credential visibility
and lifetime limits.

Custom agent setup checks the issued credential through
`GET /api/v1/agents/{agent_id}/credentials/{credential_id}/first-use`.
**Models only** requires a successful model gateway request. **MCP tools only**
requires a successful tool call, even without a runtime session. **Both** accepts
either and names the confirmed path. Only completed calls for that key and agent
since issuance count. Authentication, discovery, pending approval and failed
calls cannot finish setup. Agent activity totals still include failed calls.

Agent list, control and detail reads check agent visibility independently of
session and cost access. A restricted agent keeps its identity. When
`cost_withheld` is true, the summary's `estimated_cost`, price coverage and
subscription estimate are null. Detail returns a null aggregate and no model
rows. A permitted session keeps its token counts with `cost_is_known=false`,
`cost_withheld=true` and null cost and USD savings. When `sessions_withheld`
is true, discard cached sessions and activity. Their arrays are empty and
`session_total` is null.

A null amount without withholding means pricing is unavailable or unread.
A positive unpriced request count marks missing prices. Null coverage means
it was unchecked or withheld. Clients must preserve these distinctions on
refresh. Older numeric decoders may reject null, and readers that substitute
zero can display a false price.

Standalone session reads apply the same cost decision after checking session
access and ownership. A reader without cost access keeps the permitted
sessions, request counts, tokens and captured content. Cost ordering falls
back to last activity before pagination. Detail, interactions, activity,
requests and stored gateway events withhold structured prices and savings.
For these readers, keyword matches, ranks and previews use gateway text
without generated charge fields. User messages and tool inputs stay intact.
Readers must discard cached amounts on a withheld response, including amounts
on related sessions and earlier pages. A session end event shared across
the account always withholds cost. An authorized reader can refresh the
session to get its current amount.

Policy variable references are resolved by the CLI from the operator's local
environment before upload. API validation, application, and version restore
preserve submitted values; the shared policy applier does no environment
substitution. See [Policy-as-code](docs/guide/concepts/policy-as-code.md).

Refused CI triggers and agent permission checks use durable minute counters;
closed counters join the existing audit hash chain. Session-end lifecycle writes
are idempotent. See [refusal counters and chain sealing](docs/architecture/security.md#refusal-counters-and-chain-sealing).

The console keeps contribution consent and delivery evidence in a private
journal. The API execution monitor reads local host observations for confirmed
requests. The default installation supplies no publisher or observation
authority. See the [contribution host contract](TESTING.md#contribution-host-contract).

## High-Level Architecture

```mermaid
%%{init: {"flowchart": { "htmlLabels": false}} }%%
graph LR
    subgraph "External Systems"
        direction TB
        MCP_Clients["MCP Clients (e.g., Claude Code)"]
        Issue_Trackers["Issue Trackers (Jira, GitHub, GitLab, Bitbucket Cloud, Azure DevOps)"]
        Browser["Browser"]
    end
    subgraph "Preloop Platform"
        subgraph "Main Repository"
            direction LR
            API["Preloop REST API"]
            Gateway["Model Gateway (OpenAI / Anthropic / Gemini)"]
            subgraph "Sub projects"
                direction LR
                preloop.models["Preloop Models (Data Layer)"]
                subgraph "Preloop Sync (Data Sync Service)"
                    Scheduler["Preloop Sync Scheduler"]
                    Worker["Preloop Sync Worker"]
                end
                PreloopConsole["Preloop Console (Frontend)"]
            end
        end
        subgraph "Services"
            direction RL
            DB["PostgreSQL + PGVector"]
            NATS["NATS (Internal Task Queue)"]
        end
        ChatWorker["Chat Worker (optional)"]
    end
    Browser --> PreloopConsole
    preloop.models --> DB
    API --> Gateway
    Scheduler --> NATS
    NATS --> Worker
    Worker --> Issue_Trackers
    API --> Issue_Trackers
    ChatWorker --> DB

    MCP_Clients -- HTTP --> API
    PreloopConsole --> API
```

## Chapters

| Chapter | What it covers |
|---|---|
| [Overview](docs/architecture/overview.md) | High-level layout, key components, and the REST search path. Start here for how the API, console, sync, and gateway fit together. |
| [Frontend](docs/architecture/frontend.md) | Console structure (Lit, Vite, TypeScript, Shoelace), the opt-in frame, its `/api/v1/console` preference and navigation endpoints, and [scoped Find and Add](docs/architecture/frontend.md#find-and-add). Tracker detail, tools page, and cost views. |
| [Model gateway](docs/architecture/gateway.md) | OpenAI-, Anthropic- and Gemini-compatible ingress (`/openai/v1`, `/anthropic/v1`, `/gemini/v1beta`), accounting, [budget checks and Inbox notices](docs/architecture/gateway.md#budget-checks-and-inbox-notices), [OpenRouter routing and usage records](docs/architecture/gateway.md#effective-upstream-requests-and-openrouter-routing), terminal provider refusals, and runtime session identity. |
| [Governance](docs/architecture/governance.md) | Subject-scoped allowed models, tool access rules, and tool output filters. |
| [Account access rules](docs/architecture/account-access-rules.md) | Closed policy syntax, audited CRUD/snapshots, committed H4 invalidation, and H3 resource sharing integration. Includes the portable exact-resource selector and resource requirement contract. Core owns atomic storage, reference validation and generation invalidation; Enterprise owns preview authorization and enforcement of independent local gates. |
| [Approvals](docs/architecture/approvals.md) | Tool configuration, [account and per-tool justification](docs/guide/approvals/justification.md), [SQL](docs/guide/tools/sql-inspection.md) and [JavaScript](docs/guide/tools/code-call-inspection.md) inspection, human-in-the-loop approval workflows, [timeout decisions](docs/guide/approvals/timeout-decisions.md), [external consent hand-off](docs/guide/webhooks.md#external-approval-hand-off), `ask_user` and opt-in human items (`/agents/items`), and native-tool permission checks with hooks on by default in full CLI onboarding. New accounts auto-approve and record escalations, and explicit rules still apply. |
| [Claude Code enrollment](docs/guide/clients/claude-code.md) | Tool governance setup, organization-wide MCP delivery, optional seat routing, per-device enrollment with credential import and audited revocation, and the [organization plugin](runtime-plugins/claude-org-governance/README.md) (`preloop` and `preloop-strict`, enabled from claude.ai and published to `preloop/claude-plugins`) whose shell and PowerShell hooks report inventory, cache extension decisions and start the CLI bootstrap. Once the CLI is enrolled the hooks hand over to `preloop agents plugin-hook` (same decisions, no network in PreToolUse); the CLI download is pinned by the instance's [CLI manifest](docs/release-verification.md#the-cli-manifest-an-instance-pins). The composed block also registers the plugin's hooks itself (`services/claude_org_hooks.py`): Claude Code applies organization settings after loading plugins, so only managed hooks reach `claude -p`, a container's first session and seats that cannot install the plugin; those report `POST /claude-org/devices/plugin-missing` with the enrollment key. Under Block the decision set denies every extension a device reported that has no decision. Where the plugin data directory is read-only the hooks run stateless (a claim per session, decisions cached in a private temp directory, reports marked `stateless`), and images bake the plugin in with a seed ([`examples/claude-org-plugin-image`](examples/claude-org-plugin-image/README.md)). |
| [Managed bundles](docs/architecture/managed-bundles.md) | Account-scoped bundle revisions, verified Claude Code extension overlays and durable control expectations for optional evidence-based fleet generation. |
| [Agent Control](docs/architecture/agent-control.md) | Native Talk prompt delivery and resume routing, subsession supervision, host checkout selection, connection-bound sidecar capabilities, immutable launch directories, operator notes delivered at model/tool boundaries through the gateway, carrying permission hooks, or native lifecycle/model-input hooks; non-carrying approval hooks leave notes pending, CLI/desktop enrollment, [custom agent first-use checks](docs/architecture/agent-control.md#custom-agent-first-use-checks), mobile/watch voice contact, persistent flow execution, and opt-in herdr terminal location and state observations. |
| [Cost](docs/architecture/cost.md) | `ApiUsage` ledger, [agent and session visibility](docs/architecture/cost.md#agent-and-session-visibility), OSS spend and budget-health surfaces, and the Enterprise plugin boundary. |
| [API traffic and account health](docs/operations/api-traffic-and-account-health.md) | Per-minute REST traffic rollups and individual 4xx/5xx events for every credential kind, the operator account health read, and run-scoped key maintenance. |
| [Plugin health](docs/plugin-health.md) | Eager plugin discovery, fatal extension failures, authenticated fleet status and durable job completion evidence. |
| [Sync](docs/architecture/sync.md) | Tracker polling, NATS scheduler/worker, issue tracker clients, and tracker scope rules. |
| [Data model](docs/architecture/data-model.md) | `preloop.models`, PostgreSQL + PGVector, schema, and backend project layout. |
| [MCP](docs/architecture/mcp.md) | FastMCP integration, [tool sets, intersecting caller assignments and tool set rules](docs/guide/tools/tool-sets.md), a side-effect-free [effective access preview](docs/guide/tools/tool-sets.md#preview-effective-access) built from the runtime checks, dynamic tool filtering, scoped flow inspection, execution history, verified proposals and audited human decisions, the HTTP MCP request path, and signed-in client observation and revocation. |
| [MCP protocol compatibility](docs/architecture/mcp-protocol-compatibility.md) | SDK 2 / FastMCP 4 APIs, modern and legacy transport matrix, validation and no-replay boundary. |
| [Realtime](docs/architecture/realtime.md) | Unified WebSocket, account-scoped pub/sub, execution snapshots and durable sequence cursors, and bounded flow lifecycle startup. |
| [Security](docs/architecture/security.md) | Auth and tenancy, optional account sign-in strength hooks and enrollment-only sessions, generation-based session revocation and live WebSocket teardown across replicas, account-scoped member sign-out, separate machine credentials, restricted CI identities, owned review execution admission, principal-bound callbacks, redaction, secret custody, audit integrity and `preloop.security`. |
| [Decisions](docs/architecture/decisions.md) | Why FastAPI, Python, and PostgreSQL, and how the stack is deployed (Compose, Helm, service roles). |
| [Flows](docs/architecture/flows.md) | Event-driven agentic flows, explicit Azure review requests, interactive hosted conversations, remote runners, matrix/batch fan-out, delegation and execution trees, flows chained on another flow's result, label-based model routing, eval artifacts, bound review context and command inspection, authoritative terminal events, durable review completion evidence, named failure outcomes, evidence packs, prompt `truncate(N)`, the chunked agent launch-payload environment, and mounted Delivery Report setup files. |
| [Callback receipts](docs/architecture/callback-receipts.md) | `complete_once` receipts for signed provider callbacks, without storing request content. |
| [Review and status posted by Preloop](docs/architecture/platform-posted-review.md) | The control plane posts a validated read-only review and a commit status with a one-repository lease, admits fork event reviews only with a GitHub-verified maintainer label, attempts deferred reviews at the evidence settle deadline, and recovers lost timers through the monitor sweep. Human-authorized stored-answer re-finalization, preview/apply digests, audit, publication gates, threat model and tests. |
| [Shared review flows for restricted CI](docs/architecture/shared-ci-review-flows.md) | One read-only review flow serving several projects with one project per CI identity: the allowlist, how an execution's project is resolved, the threat model with its tests, and what is not included. |
| [MCP dispatch provenance](docs/architecture/mcp-dispatch-provenance.md) | The identity-only extension event for completed proxied calls. Optional plugins own inventory interpretation; hook labels and mutable tool-name maps cannot establish server identity. |
| [Upstream MCP OAuth](docs/architecture/upstream-mcp-oauth.md) | External MCP server authorization, including [member, agent and API key connections](docs/guide/tools/upstream-connection-modes.md). On an OAuth server, [dedicated keys](DESIGN.md) use the configured header while discovery and members keep their own OAuth grants. The resolver rechecks the selected grant and assignment before dispatch. Tool-call audit events retain both the caller and the upstream identity. |
| [Inbound MCP sign-in](docs/guide/getting-started/connect-mcp-client.md#sign-in-to-preloop) | MCP client OAuth associates a tool call with the registered client and signed-in member for approvals and audit. The member remains the authorization subject. |
| [Subscription credential recovery](docs/guide/clients/subscription-recovery.md) | Claude renewal after tool completion, access-only gateway copies, dedicated tokens, and credential retention and local-store recovery during offboarding. |
| [Managed tracker OAuth storage](docs/architecture/managed-oauth-storage.md) | Provider-neutral storage contract for managed tracker OAuth credentials. |
| [Runners and remote sessions](docs/architecture/runners.md) | Private runner capabilities, daily read-only discovery with scoped reporting and opt-outs, owner consent, native host-profile publication and continuation, remote harness sessions and workspace policy. |
| [Runner-proxied local models](docs/architecture/runner-local-models.md) | Local models proxied through a private runner (#1833), with request keepalives and configurable deadlines bounded by the flow. |
| [Identity, membership and SSO](docs/architecture/identity.md) | Canonical person identities, users, teams, edition overlays, enterprise sign-on persistence, session assurance and offboarding. |
| [Chat connections](docs/architecture/chat.md) | Chat provider setup (including single-tenant Teams REST transport), signed Slack approval interactions, authenticated operations, durable chat-triggered flow replies, and bindings to shared interactive conversations. |
| [Discovery source observations](docs/architecture/discovery.md) | Versioned discovery evidence, Codex managed policy, correlation boundaries and console presentation. |
| [Telemetry and activity](docs/architecture/telemetry.md) | OpenTelemetry export and ingest, activity and analytics primitives, vendor activity imports, recording timeline sync. |
| [Similar sessions](docs/architecture/similar-sessions.md) | Finding sessions similar to the one being viewed. |
| [Session search and navigation](docs/operations/session-search.md) | Identity and content search, scoped turn-page cursors, and deep links into captured activity. |
| [Platform operations](docs/architecture/operations.md) | Release publication gate, database connection pools, upgrade acceptance, API diagnostics and shared request rate limiting. |

User authentication includes optional TOTP and hashed recovery codes, with
single-use challenges and fresh-authentication checks for factor management.
See [security architecture](docs/architecture/security.md) and the
[operator guide](docs/operations/mfa.md). Account policy enforcement is an
edition extension.

[Extension discovery](docs/architecture/discovery.md#extension-inventory-and-content)
keeps bounded inventory metadata apart from authenticated load evidence, records
reviews atomically and routes opt-in follow-up through Inbox. Collection and
audited content reads are covered there, with
[expected devices](docs/architecture/discovery.md#expected-device-inventory), the
[content contract](docs/guide/agent-discovery-reporting.md#extension-content)
and [session identity](docs/architecture/gateway.md#runtime-session-identity).

Unmatched MCP tool calls read account policy defaults. With approve-once enabled,
the account-owned `tool_registry_entry` records a decision per proxy server UUID
or direct-hook server label and exposed tool name. CRUD serializes first sightings
and approval attachment in one transaction; approval resolution updates the route
decision, and async replays recheck the current policy before dispatch. Native
agent tools retain their client-decision fallback. See
[policy defaults](docs/guide/concepts/policy-as-code.md#unlisted-tools).

**Request rate limiting.** `backend/preloop/services/rate_limit.py` enforces
fixed-window budgets for auth, OAuth, public approvals, passkey challenges,
verification and password-reset email, OTLP ingest, and test pushes. PostgreSQL
counters updated through CRUD share budgets across replicas and survive restarts;
a store outage logs an error and falls back to per-process enforcement. Refusals
return 429 with `Retry-After` and increment `preloop_rate_limit_hits_total{rule}`.
JSON APIs carry `rate_limited`; OTLP retains its protocol envelope. Operator notes
and desktop views separately count persisted rows over a rolling hour. See the
[architecture chapter](docs/architecture/operations.md#request-rate-limiting),
[rules and audit behavior](docs/operations/rate-limiting.md), and the supported
[Helm extraEnv configuration](helm/preloop/README.md#request-rate-limiting), which
keeps backend defaults authoritative across deployment methods.
