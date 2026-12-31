# Security & Privacy

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in the open source Preloop.

This page explains what Preloop sees and stores, and how to deploy it securely.

## Your data

Preloop is open source under [Apache 2.0](https://github.com/preloop/preloop/blob/main/LICENSE). You can read every line that touches your data, and you can run it on your own infrastructure ([Deployment Options](#deployment-options)).

**Self-hosted (open source or Enterprise):** your tool calls, model traffic and audit records stay in your network. The server and CLI make separate [version check-ins](#version-check-ins) to preloop.ai, each with its own opt-out.

**Preloop Cloud:** we store your sessions to give you search, audit trails, cost reports and policy enforcement. We use them for nothing else. We do not train models on them, and we do not sell or share them. Where Preloop Cloud runs and which subprocessors handle your data: [Hosting and subprocessors](hosting.md).

**You decide what is stored.** Message content is stored with [pattern redaction](redaction.md#pattern-redaction), or not at all if you turn content capture off ([Reducing what Preloop stores](#reducing-what-preloop-stores)). Retention is yours to set ([Data Retention](#data-retention)), and [legal holds](../guide/artifacts.md#retention-legal-hold-budget-and-eviction) keep records longer only when you place them.

**When content goes to a model for AI approvals, you chose the model**: the request goes only to that model's provider ([AI-Driven Approvals](#ai-driven-approvals)). Semantic search embeddings are off until an account opts in ([session embedding](../operations/session-embedding.md)).

Credentials for your MCP servers and model providers are encrypted at the application level. Cloud data is encrypted in transit and at rest ([Encryption](#encryption)).

## How the MCP Proxy Works

Preloop sits between your AI agent and your MCP servers:

```
AI Agent → Preloop Proxy → Your MCP Servers
```

When an agent calls a tool:

1. **Preloop receives the tool call**: the tool name, arguments, and metadata
2. **Policy evaluation**: Preloop checks access rules and approval routes
3. **If allowed**, the call is forwarded to your actual MCP server
4. **If approval required**, the call is held until a human approves or denies
5. **If denied**, the agent receives an access denied response
6. **The result** from the MCP server passes back through Preloop to the agent

## What Preloop Sees

| Data | Access | Notes |
|------|--------|-------|
| **Tool names** | ✅ Read | Needed for policy evaluation |
| **Tool arguments** | ✅ Read | Needed for policy evaluation and audit |
| **Tool results** | ✅ Pass-through | Forwarded to the agent; optionally logged for audit |
| **Agent identity** | ✅ Read | API key or runtime credential identifies the agent |
| **Model prompts and completions, MCP-only usage** | ❌ None | If an agent only uses the MCP endpoint, its model traffic goes straight to the provider. Tool arguments and results are recorded with [field-name redaction](redaction.md#field-name-redaction) |
| **Model prompts and completions, through the model gateway** | ✅ Stored, redacted | Preloop sees the whole conversation and, while `MODEL_GATEWAY_CAPTURE_CONTENT` is `true` (the default), stores a [pattern-redacted](redaction.md#pattern-redaction) copy: previews up to `MODEL_GATEWAY_MAX_PREVIEW_CHARS` (default 32768) per message, request and response bodies up to `MODEL_GATEWAY_ACTIVITY_MAX_BODY_CHARS` (default 8192) per string. Set it to `false` to store no content |
| **Your source code** | ❌ None through the MCP endpoint | Only tool call arguments and results are visible. Flows clone repositories into their own execution workspace |
| **Your MCP server credentials** | ✅ Stored (encrypted) | Required to connect to your MCP servers |

## What Preloop Stores

- **Tool call logs**: Tool name, arguments (field-name redacted), result status, timestamps, and who approved or denied
- **Model gateway events**: model, tokens, cost, attribution and, by default, the redacted conversation content described above
- **Approval requests**: Pending, approved, and denied requests with approver comments
- **Audit trail**: Complete history of all tool calls and approvals for compliance
- **User accounts**: Email, hashed passwords, notification preferences
- **Configuration**: MCP server connections, access rules, approval routes

### Data Retention

- Retention periods are set in the console under **Settings > Records**
- Each stored model call keeps only the messages new to that call; how that
  works, and the optional removal of old conversation content, is on
  [Gateway activity storage](../operations/gateway-activity-storage.md)

### Regulatory Evidence Packs

Separate from the audit trail, four flow presets produce per-run evidence
packs from a CI-emitted SBOM: a versioned `result.json` plus human-readable
reports you retain. [Security audit presets (CRA evidence packs)](../guide/flows/security-audit-presets.md)
documents that contract, its verdicts, and its limits. The packs are
machine-generated evidence for a human assessor. They are not a conformity
assessment, not a certification, and not legal advice.

## Reducing what Preloop stores

| Setting | Effect |
| --- | --- |
| `MODEL_GATEWAY_CAPTURE_CONTENT=false` | Gateway events keep usage, cost and metadata but no message content |
| `MODEL_GATEWAY_MAX_PREVIEW_CHARS` | Shorter messages in live events and stored content (default 32768) |
| `MODEL_GATEWAY_ACTIVITY_MAX_BODY_CHARS` | Shorter request and response bodies in live events (default 8192). Stored content keeps the larger of this and the setting above |
| `MODEL_GATEWAY_ACTIVITY_MAX_STORED_BYTES` | Smaller cap for one stored model call (default 8388608) |
| `GATEWAY_ACTIVITY_BODY_RETENTION_ENABLED=true` | Conversation content older than the plan history window is removed; for flow executions, content older than the evidence retention period |
| `MODEL_GATEWAY_AUTO_INDEX_INTERACTIONS=false` | Gateway interactions are not indexed for session search |
| Shorter retention under **Settings > Records** | Records are purged sooner |

What is and is not redacted, per surface, is on the [Redaction](redaction.md)
page. The OWASP page states the same posture under
[Sensitive Information Disclosure](owasp-top-10-coverage.md#sensitive-information-disclosure).

## Deployment Options

### Cloud Hosted (preloop.ai)

!!! cloud "Cloud"
    - Run by Preloop, encrypted in transit and at rest
    - Sign up at [preloop.ai](https://preloop.ai)

### Self-Hosted (Open Source)

- **Full control**: Deploy on your own infrastructure
- **Your data stays yours**: tool calls, model traffic, and audit data never leave your network
- **Optional version check-ins**: The server checks in with preloop.ai at
  startup and daily to power its update notice. See [Version check-ins](#version-check-ins).
- **Docker Compose** or **Kubernetes (Helm)** deployment

```bash
# Self-hosted deployment
curl -fsSL https://preloop.ai/install/oss | sh
```

See [Install the OSS Stack](../operations/installation.md).

### Enterprise Self-Hosted

!!! cloud "Enterprise"
    Everything in self-hosted, plus users, roles, teams, multi-approver and
    quorum approvals, AI-driven approvals, and per-user and per-team budgets.
    Contact [sales@preloop.ai](mailto:sales@preloop.ai).

CEL conditions on access rules ship in OSS.

## Version check-ins

The server and CLI send separate POST requests to `preloop.ai`.

**Server** (`/api/v1/version`). The body includes `instance_uuid` (a random
instance ID), `version`, `edition` and `metadata`. An Enterprise server also
sends `product_version`, its Enterprise release, because updates are compared
with that. The metadata holds only the fields named here. It can include
`version_check` (`latest_version`,
`update_available`, `update_url`, `changelog_url` and `checked_at`) and the
timestamp recording delivery of the install marker
(`install_completed_emitted_at`). It also includes `install_completed: true`
until the marker is first delivered, with `install_started_at` and
`install_completed_at` when supplied by the installer, and `ci: true` when
the server runs in CI.

**CLI** (`/api/v1/cli/version-check`). The body includes `client_id` (a random
installation ID), `version`, `os` and `arch`. Optional `metadata` includes
`first_run: true` when the CLI creates the installation ID and
`cmd_<category>` counts for top-level commands, without arguments or command
contents. The CLI also sends `User-Agent` with its version and platform, and
`X-Client-Version` with its version.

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

Set `PRELOOP_DISABLE_TELEMETRY=true` or the legacy `DISABLE_VERSION_CHECK=true`
in the environment of the process whose check-in you want to disable. The
server opt-out disables the server check-in only. Set the variable in the CLI
process environment separately to disable its check-ins and update notices.
See [Upgrading Preloop](../operations/upgrade.md#disabling-telemetry-internaltest-installs).

## Encryption

| Layer | Method |
|-------|--------|
| **In transit** | TLS (HTTPS): terminate with the [installer's TLS overlay or your own reverse proxy](../operations/tls.md) on self-hosted deployments |
| **At rest** | Preloop Cloud: encrypted at rest. Self-hosted: use your platform's disk/volume encryption, the default Docker Compose stack does not encrypt the Postgres volume for you |
| **MCP server & provider credentials** | Stored via the secret service, encrypted with an application-level key derived from `SECRET_KEY` |
| **Passwords** | Bcrypt hashed |

## Network Architecture

Preloop needs outbound access to:

- **Your MCP servers**: to forward tool calls
- **Email provider** (SMTP), for approval notifications
- **APNs / FCM**: for mobile push notifications (optional)
- **Slack / Mattermost**: for chat notifications (optional, webhook-based)

Preloop does **not** need access to:

- Your LLM provider (unless using the AI Model Gateway)
- Your source code repositories (unless using the GitHub App integration)
- Any third-party analytics service. See [Version check-ins](#version-check-ins)
  for the server and CLI requests to preloop.ai.

## AI-Driven Approvals

!!! cloud "Cloud and Enterprise"
    - An AI model evaluates approval requests against your guidelines
    - The decision and reasoning are recorded with the approval
    - Below the workflow's confidence threshold, or when the model cannot
      decide, the configured fallback applies: escalate to a human, deny, or
      approve
    - You choose the model; the request goes only to that model's provider

## Reporting Security Issues

If you discover a security vulnerability, please report it responsibly:

- Email [security@preloop.ai](mailto:security@preloop.ai) with the details listed in
  [SECURITY.md](https://github.com/preloop/preloop/blob/main/SECURITY.md)
- We acknowledge receipt as soon as possible and agree disclosure timing with you
