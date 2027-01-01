# Multi-Channel Notifications

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Approval routes can post to a Slack channel, send a webhook, or notify individual approvers. See [Which to use](slack.md#which-to-use) for shared Slack posts and private bot messages.

!!! info "Edition notes"
    All notification channels (**email, mobile push, Slack, Mattermost, Discord, Microsoft Teams, and webhooks**) are available in the **open-source** edition. The mobile and watch apps are proprietary clients, but they work against self-hosted open-source servers.

---

## Overview

When an approval is required, Preloop notifies through two kinds of channels:

- **Per-user channels** include email, mobile push, and private messages from linked Slack, Mattermost, Discord, and Microsoft Teams bots. Each approver controls these in their notification preferences.
- **Per-route channels**: Slack, Mattermost, and webhooks, configured on the approval route via `channel_configs`

Slack approval channels and incoming webhooks show the recorded client and
signed-in member together. Everyone who can read the channel or open its
webhook review link can see that label. Choose a channel with the intended
audience. Other shared chat channels omit the member's name. Private
notifications can include the member when the recipient can see the requester.

The web dashboard always shows pending requests in real time regardless of channel configuration.

### Email and Push Interplay

By default, linked private chats and mobile push start together. With
**Quiet duplicate alerts** on, email follows after at most a minute if
another personal channel is available. If only a minute remains on the
request, email is due after 30 seconds. A failed delivery brings forward
the remaining channels for that person. A shared channel post alone never
delays email.

In **Settings → Notifications**, account managers can open **Notification
order and timing**. Enter seconds from the request for each channel. Zero
means immediately. Equal times send together. A blank field inherits the
setting. For example, enter 0 for Slack, 10 for push and 40 for email.
If you answer in Slack after five seconds, the later alerts stop. If only
a short time remains, Preloop shortens the delays together to leave time
for a reply.

Use the same controls on a route or flow to override individual values.
Preloop uses the flow choice first, then the route, then the account.
You can also turn off alerts for a type of request at each level.
The request still waits in the Inbox. Your own channel switches and mutes
apply even when an administrator enables alerts.

Preloop checks the request again before sending. Your vote stops your own
alerts while other reviewers may still need to vote. A decision or expiry
ends the remaining alerts. A message accepted by a provider can still
arrive after the decision. An automatic decision does not start a new
delivery sequence.

Preloop collects new reviews, pricing gaps, assignments, overdue flow holds
and undelivered answers for 30 seconds. Each person gets at most one
summary per category and UTC day on each enabled channel. A discovery
summary names the computer, lists the kinds of items found and explains
whether the rule blocks calls. **Review in Preloop** opens the Inbox.
Agent types and extensions share one message. Later items
appear in the Inbox immediately and join the next day's summary if they
still need attention. Opening the Inbox doesn't trigger a reminder.
Approvals, questions (including worker questions), sign-ins and access or
connection requests keep their individual delivery schedules.

Open a request or expand its Inbox row to see **Notifications for you**.
A queued alert is still waiting. A sent alert was accepted by the provider.
**Sent in summary** means the provider accepted a message that included
this item in its count. **Queued for summary** means the item will be
checked again before the summary goes out.
A disconnected destination needs setup. The owner can see a warning when
all personal channels failed or were skipped. Other reviewers' individual
settings remain private.

In **Settings → Notifications**, look for **Slack**. If it says **Not connected**, an administrator can select **Connect Slack** to open setup. If it says **Not delivering**, check worker readiness and the latest failure in Chat. [Link Slack and send a test](slack.md#link-your-account-and-send-a-test).

---

## Per-User Preferences

Each user can configure delivery in **Settings → Notifications**.

![Settings > Notifications with email and mobile push channels](../../assets/screenshots/guide/notif.png)

| Setting | Values | Description |
|---------|--------|-------------|
| `preferred_channel` | `email`, `mobile_push` | Saved for compatibility. Timing follows the settings above. |
| `enable_email` | on/off | Receive approval emails |
| `enable_mobile_push` | on/off | Receive push notifications on registered devices |

Each linked chat connection has its own approval switch, delivery history,
and test button. In New and Classic, **Test email** uses your verified
address and **Test push** uses your paired devices. A browser alert test
runs in this tab after you grant permission. A webhook test goes to the
saved endpoint and is available only to its managers. The Webhooks page
shows the result of a queued test.

An account owner or admin can choose what appears in chat approvals under
**Settings → Chat → Request text in chat approvals**. In Classic, open
**Chat connections**. **Direct messages** starts on and **Channels** starts
off. Each includes the message, body or code in ordinary tool requests while
it is on. The provider stores this text. Everyone in a channel
can read it, including people who cannot vote. The channel setting also
applies to chat webhooks. Open the request in Preloop if the preview is
shortened or a value is withheld.

New access and connection requests, worker questions, extension reviews,
plan assignments and sign-in reminders use link-only messages. You must
still have permission to act when the message is delivered. A chat link
opens the Inbox. It gives the chat app no new decision rights. Existing
items are not replayed when you change settings. Reports, budgets and
failure notices keep their own subscriptions.

**Rule proposals** use these same private chat switches, email and mobile push
settings. You can receive a Slack direct message even when the default route
has no webhook. A configured default route webhook also gets the review link.
Preloop contacts policy editors other than the proposer, checking additional
permissions for tool sets, approval routes and personal rules.

The notice shows the proposer, rule counts, access risk and expiry. Open the
link to review the change in the signed-in console. You cannot decide from
the message. Preloop reminds reviewers once after 12 hours if the proposal
is still pending. When it is applied, declined, withdrawn or expires after
24 hours, Preloop follows up on the channels that reached reviewers and
sends the proposer the result through their own enabled channels.

**Who decides a member's Ask calls?** An account owner can open a member's
**Access** tab in **People** (in Classic, **Settings → Users**), then turn on
**Let this member decide their own Ask calls**. Only a signed-in owner can
change it. Policy imports, proposals, API keys and CLI sessions cannot.
The switch is off by default.

When on, the member receives individual Ask requests in their Inbox and
through their personal channels. They can approve their own calls and their
agents' calls without a second reviewer. This includes named single-reviewer
rules, tool sets, native tools, tool defaults, unlisted tools that ask on
each call, sensitive data checks and model prompts and responses.
A new tool review that grants access for the entire account stays with its
usual reviewers. So do external consent, escalation routes and routes
requiring multiple approvals or stages. Separate requests such as desktop
control, rule proposals and questions addressed to a person keep their
own recipients.

The member must be active, able to sign in and have **View approvals** and
**Decide approvals**. Otherwise Preloop uses the usual route. The credential
that made the call cannot decide it. Use a separate sign-in. Members cannot
approve their own rule proposals.

The original decision window still applies, including any tool or flow
override and the account limit. The personal route declines on expiry.
Changing the switch affects future requests. The audit log records changes
and the request details show when the owner let a member decide their own
call.

---

## Email

Standard tool approval emails include the tool name, redacted arguments, the
agent's reasoning when available, and a review link. Policy holds use the
[held-content rules below](#policy-held-content). See
[Redaction](../../security/redaction.md).

```
Subject: Approval Required: pay

Tool Call: pay
Arguments:
  - recipient: alice@example.com
  - amount: $1,000

[Review Request]
```

## Policy-held content

Model I/O and sensitive-data holds show the approval question, matched rule
and reason across channels.

| Channel | What the approver sees |
|---------|------------------------|
| Console | The full held prompt, response, tool arguments or tool result while the request is pending, subject to approval access. |
| Slack DM | Linked, eligible approvers receive a bounded excerpt with the flagged span highlighted and a link to the console. The **Direct messages** choice does not change this. |
| Mobile and watch push | Devices paired with an active decision-capable credential can receive an excerpt in the push body, with brackets around the flagged span where available. Tapping the notification opens the request. Other registered devices get metadata. Display length and mirroring depend on the device and notification settings. |
| Email | The question, rule, reason and a sign-in link by default. Eligible recipients can receive a bounded excerpt when their account opts in. |
| Public link | The question, rule and reason. Sign in to the console to review the held content. |

Accounts can opt in to email excerpts with
`PATCH /api/v1/account/details` and `{"approval_email_held_content": true}`.
The setting requires account management permission. Set it to `false` to
stop including excerpts in new emails. Mailboxes can keep, forward and archive
messages after the decision. Use `approver_view: redacted` on a policy rule
to keep the original out of all approval views and notifications.

Preloop removes the encrypted original from the approval record when the request
resolves. Slack and push providers and devices may retain notification copies
beyond that point. Excerpts may also be visible in lock-screen and watch
previews according to device settings. Slack DM updates remove the excerpt from
the active message when the worker reconciles the decision, subject to provider
availability and retention.

---

## Mobile Push

Available on iPhone, iPad, Apple Watch, and Android.

Client and proxy integrations use the [request notification payload](../../question-notification-payload.md).

1. Approval request created
2. Push sent to all registered devices immediately
3. Choose Approve or Decline in the notification, or tap it to open the request

Every request is sent for immediate delivery, whatever its priority. When the
notification shows a summary, or a shortened part of the call, it starts with
"Summary only. Open for the full call." Approve and Decline stay available. When
Preloop masked or kept back part of the call, or an external service decides,
the notification only opens the request.

### Setup

1. Install the app: [App Store](https://apps.apple.com/us/app/preloop/id6757803021) or [Google Play](https://play.google.com/store/apps/details?id=ai.spacecode.preloop)
2. Self-hosted deployment? Enter your server URL before signing in
3. Sign in and grant notification permissions

See [Mobile Apps](../clients/mobile-apps.md) for the full setup flow.

### Server configuration for iOS push

A self-hosted server sends iOS pushes either with its own APNs key or
through the hosted push proxy.

With your own key, set `APNS_TEAM_ID`, `APNS_KEY_ID`, `APNS_AUTH_KEY` (or
`APNS_AUTH_KEY_PATH`) and, if you ship your own build, `APNS_BUNDLE_ID`.
One `.p8` key works for both APNs environments.

Apple issues device tokens from two environments. App Store and TestFlight
builds get production tokens; builds installed from Xcode get sandbox
tokens. Each environment rejects the other's tokens with `BadDeviceToken`.
The iOS app reports `apns_environment` (`sandbox` or `production`) when it
registers, the server stores it with the token and sends each push to the
matching APNs host, so development and release builds both receive pushes
from the same server.

`APNS_USE_SANDBOX=true` only changes where tokens from older app versions,
which do not report an environment, are sent. Leave it unset (production)
unless every unlabeled device is a development build.

Without a key, set `PUSH_PROXY_URL` and `PUSH_PROXY_API_KEY`; the server
forwards the environment with each iOS push.

---

## Slack and Mattermost

Link-only Slack and Mattermost notifications post to an **incoming webhook**
configured per approval route. **Review** (Slack) or **Review this request**
(Mattermost) opens the approval page. A webhook does not say who pressed a
button, so it cannot record a decision. Policy holds direct reviewers to the
signed-in console.

Tool-call messages show the requesting agent or API key, the tool, a short
preview of redacted arguments, and the matched rule and explanation when
available. Runner-owner messages show what the flow will run, the runner and
its operating system, the harness and model, how the flow started, its
publication permissions, and the time limit.

Connect a Slack bot to receive interactive decisions in channels and approvers’ DMs. [Slack: approvals and chat](slack.md)

A connected Mattermost bot sends ordinary tool calls in a private message with
**Approve** and **Deny** buttons. If a value is hidden or shortened, or the call
has more than eight arguments, the message names the affected arguments and
labels the post as a summary. Both buttons still act on the full call. Choose
**Open in Preloop** to review the request before voting.
[Set up Mattermost](../../chat-connections.md#mattermost-setup)

Configure via `channel_configs` on the route, in policy YAML:

```yaml
approval_routes:
  - name: deploy-review
    approvals_required: 1
    approver_teams: [sre-team]
    channel_configs:
      slack:
        webhook_url: "https://hooks.slack.com/services/T000/B000/XXXX"
```

For interactive Slack delivery, choose `slack_bot` in place of the link-only
`slack` destination. Use the connected workspace’s connection UUID and the
channel ID from Slack. Set `dms: true` to also send private messages to linked
approvers. For DMs only, omit `channel_id`.

```yaml
    channel_configs:
      slack_bot:
        connection_id: "00000000-0000-4000-8000-000000000001"
        channel_id: "CEXAMPLE"
        dms: true
```

Mattermost is identical: use the `mattermost` key with your Mattermost incoming webhook URL:

```yaml
    channel_configs:
      mattermost:
        webhook_url: "https://mattermost.example.com/hooks/XXXX"
```

Because each route carries its own `channel_configs`, you can point different routes at different channels (deployments to `#deploys`, payments to `#finance`) by creating a webhook per channel and one route per audience.

---

## Webhooks

Send approval events to your own service. Configure the `webhook` key on the route:

```yaml
    channel_configs:
      webhook:
        url: "https://my-service.example.com/approvals"
```

A route has one webhook destination: when several of `webhook`, `slack`, `mattermost` and `teams` are set, `webhook` wins, then `slack`, then `mattermost`. The URL key is `url`; `webhook_url` is accepted as a synonym. Custom request headers are not sent; authenticate deliveries by their signature instead.

Webhook URLs, tokens and other credentials of a route are write-only. The API,
the console, policy exports and the CLI show `••••••••` for a stored value and
never the value. An update of `channel_configs` or `approval_config` that omits
the value or sends `••••••••` back keeps it. Send `null` to remove it. A channel
you leave out of `channel_configs` is removed with its credentials.

Every delivery is signed with HMAC-SHA256. Check the `X-Preloop-Signature` header (`t=<timestamp>,v1=<hex>`, computed over `"<timestamp>.<raw body>"`) as described in [Verifying the signature](../webhooks.md#verifying-the-signature). The route's signing secret is returned once, in `webhook_secret`, when you create the route through the API; later reads show only `webhook_secret_hint`. For a route created from policy YAML, or if you lost the secret, rotate it with `POST /api/v1/approval-routes/{id}/webhook-secret/rotate`, which returns the new secret once.

Preloop POSTs a JSON payload:

```json
{
  "type": "approval_request",
  "request_id": "6f1c0d2e-0000-4000-8000-000000000001",
  "tool_name": "deploy",
  "summary": "Deploy to production",
  "tool_args": {"environment": "production"},
  "agent_reasoning": "…",
  "status": "pending",
  "requested_at": "2026-07-17T20:00:00Z",
  "expires_at": "2026-07-17T20:10:00Z",
  "actions": {
    "review": "https://preloop.example.com/console/approval/6f1c…?token=TOKEN",
    "approve": "…same as review…",
    "decline": "…same as review…",
    "view": "…same as review…"
  },
  "decision": {
    "method": "POST",
    "approve_url": "https://preloop.example.com/approval/6f1c…/approve?token=TOKEN",
    "decline_url": "https://preloop.example.com/approval/6f1c…/decline?token=TOKEN"
  }
}
```

There are two kinds of URL in the payload:

- **`actions`** are pages for a person. Every key opens the same approval page in a browser (`GET`). They do not decide anything. `approve`, `decline` and `view` are deprecated aliases of `review`, kept for receivers that read them.
- **`decision`** is for a system. `POST` to `approve_url` or `decline_url` to record the decision. The token in the query string is the only credential: send no `Authorization` header. The body is optional; send `{"comment": "..."}` to record why.

`summary` is the one-line ask to show a person. It is never null: when no model summary is available it is built from the tool name and its redacted arguments.

The timeline records where the decision was made. Decisions made through a
linked bot use `slack`, `mattermost`, `discord` or `teams`. New decisions also
use those names in `answered_via`. If you follow a chat link and decide in a
signed-in browser, the channel is `console`.

Other timeline channels include `api` for API keys, `cli` for the CLI signed in
with a user session, `token_url` for decision URLs or review links used without
signing in, and `mobile` for the mobile app. The CLI uses `api` when you
authenticate with an API key.

Sensitive argument values are [redacted](../../security/redaction.md). The token in these URLs decides the request, so treat the payload as a secret.

### Worked example: payload in, decision back

Your service receives the payload above, asks whoever must decide, and answers with one call:

```bash
# Approve, with a comment
curl -X POST "$(jq -r .decision.approve_url payload.json)" \
  -H "Content-Type: application/json" \
  -d '{"comment": "Confirmed by the account owner"}'

# Or decline (the body is optional)
curl -X POST "$(jq -r .decision.decline_url payload.json)"
```

A `200` returns the request with its new `status` (`approved` or `declined`). A `400` means it was already decided or expired; a `404` means the id or token is wrong.

The decision URL includes its own request-specific credential. A receiver can
use it directly. If it also supplies a bearer token, both credentials must be
valid for the decision.

For automated decisions, sign in with `preloop auth login` and create a separate
key with the explicit `decide_approvals` scope. Set `PRELOOP_URL` to your instance.

```bash
curl --fail-with-body -X POST "$PRELOOP_URL/api/v1/auth/api-keys" \
  -H "Authorization: Bearer $(preloop auth token)" \
  -H "Content-Type: application/json" \
  -d '{"name":"Approval decisions","scopes":["decide_approvals"]}'
```

Use the returned `key` as `PRELOOP_API_KEY` in the decision call below.
Keys created with `purpose: "mcp_client"` are limited to MCP scopes.
Decisions also require the user's approval permission.
A user signed into the console, mobile app or CLI can decide requests from their
own agent. For mobile devices paired by QR code before this change, pair again
from a signed-in session to grant approval decisions. If an older pending
request has no recorded requester, sign in again or use a decision key issued
after the request. The authenticated routes take the same bodies:

```bash
curl -X POST "https://preloop.example.com/api/v1/approval-requests/$REQUEST_ID/approve" \
  -H "Authorization: Bearer $PRELOOP_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"comment": "Confirmed by the account owner"}'
```

`/approve` and `/decline` need no body. `/decide` takes `{"approved": true|false, "comment": "..."}` and requires `approved`. The CLI does the same with `preloop approvals approve <id> --reason "..."` and `preloop approvals deny <id> --reason "..."`.

---

## Web Dashboard

The red badge on the bell counts unread notifications in this browser session.
Open the bell to read them. Use **Older** and **Newer** to move between pages.
The menu also shows active runs and pending requests. Select a request to see
its arguments, timeline, and decision buttons. New requests and status changes
arrive over WebSocket.

The **Attention** link beside the bell opens the queue of items that need
review, including pending approvals and open findings. An extension finding
can remain there until you resolve or dismiss it, even after you have read
every notification.

---

## Testing Your Setup

1. Configure a test tool with approval required
2. Call the tool from your MCP client
3. Verify notifications arrive on each configured channel
4. Approve from one channel
5. Verify the others reflect the decision, and, if you have push enabled, that the delayed email was skipped

---

## Related Pages

- [Async Approvals](async-approvals.md): non-blocking approvals with polling
- [Teams in Approval Routes](teams.md): routing to groups of approvers
- [Per-Tool Justification](justification.md): agent reasoning in notifications
- [Native Tool Approvals](ai-approvals.md#native-tool-approvals): approvals for agents' shell and file operations, delivered over the same channels

## Decisions on an external service

A route with `approval_config.external_approval_link: true` waits for its
signed webhook's response before notifying people. When that response supplies
a valid `external_url`, email, private chat, push payloads and the console carry
that URL unchanged and identify the external service as the place to decide.
Preloop's own decision buttons are hidden for the request. The external service
posts the outcome using the existing token or API decision endpoints.

See [External approval hand-off](../webhooks.md#external-approval-hand-off) for
host allow-lists, structured results, failure behavior and comment privacy.
