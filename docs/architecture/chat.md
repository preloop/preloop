# Chat Connections

How chat providers are set up and how authenticated chat operations reach Preloop. User-facing setup is in the [chat connections guide](../chat-connections.md).

## Authenticated chat operations

Chat connections authenticate provider ingress before persisting a tenant-owned
receipt. Expiring single-use proofs bind provider users to Preloop users. The
separate chat worker consumes a leased PostgreSQL ingress/outbox, delegates a
fixed read-tool registry and explicit human commands to existing authorized APIs,
and routes the account default model through the existing gateway. Protected
replies revalidate actor, permissions, resource access, and scoped read snapshots
before private provider delivery. Ambiguous writes become observable uncertain
work rather than automatic duplicate operations. Helm installs can enable the
separate Deployment with `chatWorker.enabled`; it shares API credentials and
operator network/CA settings, while provider health remains connection-specific. See
[Chat connections](../chat-connections.md) for setup and operational limits.

Slack button deliveries share the chat work queue. Each receipt stores the
connection, request, channel and Slack message timestamp. An installation can
have several copies of the same request. The worker reconciles each copy against
its stored votes and expiry until the request reaches a terminal state. Signed
button and modal callbacks use the receipt as their reference. The worker sends
the linked user's vote through the authenticated decision route with a short-lived
channel-action credential. The signed provider claim supplies audit attribution.
[Slack: approvals and chat](../guide/approvals/slack.md)

Each account has one active Slack connection. Replacement disables the old
connection, closes its conversation bindings, enables the new connection, and
moves saved Slack workflow destinations in one transaction. Channel selections
carry over within a workspace. Replacing across workspaces clears those
selections. Members pair their identities with the new connection.

Private approval preferences belong to the paired member and connection.
A link code issued from Notifications carries the opt-in until pairing succeeds.
The approval service queues private delivery before it sends push or email.
Receipts deduplicate by connection, request and recipient. At send time the
worker checks identity, preference, vote, eligibility and request state. It
keeps the provider message address for terminal updates on all four platforms.
Notification preferences read the latest delivery and failure for the signed-in
member. The shared Slack channel has its own receipt.

Approval prompts share their display context across Mattermost, Slack, Teams,
and Discord bot delivery and Slack, Mattermost, and Teams workflow webhooks.
Runner-owner prompts use the stored runner snapshot. Tool-call prompts show
caller attribution, the matched rule, and a bounded preview of redacted
arguments. Review links open the full approval in the console.

Owners and account admins can expand ordinary tool arguments independently
for direct messages and shared channels under **Request text in chat
approvals**. Direct messages default to on and channels to off. `PATCH /api/v1/chat/approval-content`
takes one `destination` (`direct_messages` or `channels`) and a boolean
`enabled`. The account lock serializes changes. The same transaction records
the actor and the old and new booleans. A channel choice also covers Slack,
Mattermost and Teams workflow webhooks. Everyone in the channel can read
the text and the provider stores it.

The chat worker checks permissions, routing and console visibility at
delivery. A shared channel has no member's private consent scope. Chat
webhooks expand in memory before signing each attempt. A receipt records
whether the post could include content, so older posts cannot gain text
on a later update. Slack checks the linked reader again at form open.
Reference records, redacted requests and policy holds cannot be expanded.
The renderers never open sealed arguments for this setting. Short identifiers
such as `message_id` remain visible in either mode.

Slack shows up to 1,800 UTF-16 units per expanded argument. A shortened
message directs the reader to **Review and approve**. The modal only
offers submission when the complete permitted arguments fit. Otherwise
it links to the console. Slack returns the blocks in API responses and
URL-encoded interactions, so these envelopes have a separate size bound.
Mattermost labels shortened fields and links to the request. Teams uses
literal text runs within its 28 KiB card budget. Discord uses an embed.
Expanded arguments stay out of notification fallback text.

Mattermost bot messages carry Approve and Deny as post actions
(`mattermost_approvals`). Mattermost does not sign the callback, and keeps the
action context on its server, so the context holds an HMAC over the workspace,
delivery receipt and action. The ingress route verifies it, matches the post and
member to the receipt, and queues a `mattermost_decision`. The worker decides
through `ChatBroker` as the linked identity, as for Slack.

Interactive chat flows use `ChatConversationBinding` to reserve one connection
and chat address before calling the shared conversation start API. The stable
start request UUID is reserved before the conversation exists. Slack channel
threads bind an owner; all private delivery transports bind the external user.
The broker calls start/send/end/poll as that linked user, while durable ChatWork
observers enqueue deduplicated complete answers and state notices. Every outbox
item rechecks identity and conversation visibility before disclosure. Uncertain
provider writes are never replayed. Console and chat therefore share ownership,
turns, limits and native checkpoint resume rather than separate runtime state.
Teams personal chats use the same binding and lifecycle on OpenCode or DeepSeek
Harness; transport state holds only the validated Microsoft delivery address.

The public `/api/v1/features` payload reports an explicit `oss`, `cloud`, or
`enterprise` edition and the running backend `server_version`. Hosted instances
are Cloud; self-hosted proprietary installations are Enterprise; other installs
are OSS. Runtime deployment detection wins over static plugin declarations; plugin counts
never determine the edition.
Feature flags remain the authority for individual capability gates. The console
reuses its cached features payload for the header help menu; documentation,
release notes, and issue/support destinations come from brand URL configuration.

Provider inference-hook setup and health use an OSS Lit lazy view gated by
`anthropic_inference_hooks` and the existing `manage_policies` permission.
Commercial plugins own tenant authorization, encrypted secret custody and
callback evaluation. The console accepts write-only secrets, clears them after
submission/disconnection, and preserves unverified coverage and pending pilot
states even when callbacks are observed. It creates no grants or policy DSL.

The weekly governance review's policy document, version history and review
settings render as a "Governance policy" tab on the Policies page, an OSS Lit
component gated by the `governance_review` capability. `view_policies` reads,
`manage_policies` edits; the extension plugin owns storage and rule compilation.

## Chat setup and optional Cloud support

Chat provider discovery uses encrypted actor/account-bound expiring drafts. IDs
reserve stable callback URLs before installation; completion rechecks management
permission and provider identity/workspace. Mattermost DM listeners use database
leases and canonical post/channel/member lookups. HTTP and sockets pin approved
DNS addresses and share the instance outbound CIDR policy. Disconnected commands
are not replayed. Accepted events use the existing durable ChatWork queue.

Teams uses the same broker with an own-bot, single-tenant REST transport. Fixed
Microsoft OpenID metadata supplies cached RS256 keys; issuer, audience, validity,
channel endorsement, recipient, both tenant fields and the service URL are checked
before work is queued. A linked identity's nullable `provider_state` remembers
validated personal delivery addresses. Queued activity addresses use
`provider_conversation_id`, separate from broker conversation identifiers. Sends
recheck the host allow-list before attaching bearer credentials. Definite 412/429
rejections return to pending with bounded retries; ambiguous writes stay uncertain.
Setup packages contain only a personal-scope manifest and brand icons, never
credentials. Teams Workflows approval cards use the existing webhook outbox and
need no bot. Microsoft tenant compatibility remains subject to the first-install
checklist in the setup guide.

Core SupportConversation/Message/Outbox/Quota models and CRUD provide generic
ordered support persistence. Ownership generations fence both staged browser
answers and outbox delivery. Cloud-only retrieval, independent gateway funding,
scoped diagnostics and the private Mattermost operator bridge are supplied by
a Preloop Enterprise plugin. The Lit widget and operator view are lazily loaded,
capability-gated open source code; public landing content stays in the light DOM.
See [Chat connections](../chat-connections.md) for configuration. Recovery
policies for the hosted support bridge are in the Preloop Cloud operator guide
(not part of this repository).
