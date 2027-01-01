# Slack: approvals and chat

Connect one Slack workspace in **Settings → Chat connections**. An administrator
installs the bot once. Each member pairs their own Slack and Preloop accounts.
The same bot delivers approval requests and starts conversations with flows.

<a id="connect-on-preloop-cloud"></a>

## Connect on Preloop Cloud with Add to Slack

On Preloop Cloud you install Preloop's own Slack app. You need permission to
install apps in your Slack workspace, or a workspace administrator who approves
the request.

1. In **Settings → Chat connections → Add connection**, choose **Slack** and
   select **Add to Slack**. Slack opens in a new tab. Keep the Preloop tab open:
   it holds your setup until you finish.
2. In Slack, choose the workspace and select **Allow**. Slack returns to a
   Preloop page that says **Slack authorized**. Close it and go back to the
   setup tab. Use the same browser for both steps.
3. Select **Refresh installation**. Check that **Workspace** shows your
   workspace, then select **Finish**. The connection appears as **Enabled** and
   shows **Worker ready**.
4. [Link your account](#link-your-account-and-send-a-test) and select **Send
   test message**.
5. To receive approvals by private message, open **Settings → Notifications**
   and turn on **Slack approvals** for the connection. It starts off.
6. To post approvals in a channel, open the channel details in Slack, choose
   **Agents & apps → Add agents and apps**, and add **Preloop**. Then
   [pick the channel in a route](#post-to-a-slack-channel).

<figure>
  <video controls muted playsinline style="width: 100%; border-radius: 8px;">
    <source src="../../../assets/animations/slack/add-to-slack.mp4" type="video/mp4">
  </video>
  <figcaption>Add to Slack on Preloop Cloud, from Add connection to the first approval</figcaption>
</figure>

### Remove or reinstall the app

When someone removes the Preloop app from the workspace in Slack, Preloop
disables the connection within seconds and stops sending to it. To connect
again, repeat **Add to Slack**. Preloop creates a new connection. Link your
account again, turn on **Slack approvals** in **Settings → Notifications**,
and add the app back to any channels your routes use. The old connection
stays on the page as **Disabled**.

<a id="connect-a-self-hosted-instance"></a>

## Set up Slack with an app manifest

Use this path on a self-hosted instance where the operator has not configured
**Add to Slack**, or on Preloop Cloud when you want your own Slack app. You need
permission to install a Slack app in your workspace. For self-hosted instances, the API and chat worker need outbound
access to Slack, and Slack needs public HTTPS access to the displayed request URL.
An internal-only instance can still use an [outgoing webhook](#outgoing-webhook-only).

1. In **Settings → Chat connections → Add connection**, choose **Slack**. Set
   the **Slack app name** (default **Preloop**) and select **Set up with an app
   manifest**. Open **Create a Slack app from a manifest** to load the YAML for
   this connection. To enter it manually, copy the YAML, choose **Create New App →
   From a manifest** in Slack’s app settings, and paste it into the manifest editor.
2. In Slack, choose your workspace, review the manifest and permissions, and
   select **Create and Install**. If Slack creates the app without installing it,
   open **OAuth & Permissions**, select **Install to &lt;workspace&gt;**, and select
   **Allow**. Ask a Slack workspace administrator for approval if installation
   is restricted.
3. Copy the **Bot User OAuth Token** from **OAuth & Permissions** and the
   **Signing Secret** from **Basic Information → App Credentials**. In the Slack
   web app URL, copy the workspace ID starting with `T` after `/client/`.
   Enter these in Preloop. You can also enter the **App ID** from **App
   Credentials** to distinguish connections with the same name. Select
   **Discover bot and workspace** and **Finish**. The bot token must belong to
   the workspace you entered.
4. Check **Event Subscriptions** and **Interactivity & Shortcuts** in Slack’s
   app settings. Both use the request URL shown in Preloop. If Slack asks to
   verify the URL again, retry after saving the credentials.

The manifest enables the app’s **Messages** tab, subscribes to DMs and app
mentions, and enables interactivity. Slack commands in this guide are ordinary
messages. A reserved URL can echo a verification challenge before Slack issues
credentials. Actual actions and messages require the signing secret.
[Slack app manifests](https://docs.slack.dev/app-manifests/configuring-apps-with-app-manifests/) · [Slack installation and authorization](https://docs.slack.dev/app-management/quickstart-app-settings/#3-installing-and-authorizing-the-app)

### Add to Slack on a self-hosted instance

**Add to Slack** appears when the instance operator configures a managed Slack
app ([`slackOAuth` in Helm](#operator-configuration)). Setup then follows the
[Cloud steps](#connect-on-preloop-cloud). The manifest path stays available.

### Replace a Slack connection

Each Preloop account can have one enabled Slack connection, including when both
apps are in the same workspace. You can disable the old connection first with
**Disable connection** on its card. Or set up the new app, then select **Replace the
existing connection** after **Finish** identifies the active connection. Preloop
disables the old connection, enables the new one, and moves saved Slack routes
to it. If you switch workspaces, select a new channel in each affected route.
Invite the new app to any channels your routes use and have members link their
accounts again.

## Link your account and send a test

In **Settings → Notifications**, turn on **Slack**. If it says **Not connected**,
ask an administrator to select **Connect Slack**. Choose **Open Slack** if
available, or open the Preloop app in Slack. Use **Copy** and send the command
in a direct message to the bot. Keep the code private. It expires in ten minutes.
The switch stays off until the page confirms the link automatically.

You can also press a button on a shared Slack request and follow the private
link. Check the workspace and Slack member shown in **Link Slack account**.
Anyone using that Slack account can decide requests as you. Cancel if you do
not recognize it. Select the optional direct message checkbox if you want
personal alerts, confirm the link, then press the original button again.
Use **Unlink my account** in Chat to revoke access. Both actions are audited.

For a short request, **Approve** allows one call. **Deny** opens an optional
reason. **Review and approve** shows the full permitted values when the
message shortens or omits arguments. Use **Open case** to decide when the
full request cannot fit in Slack. The message updates when another approver acts.

Direct messages show messages, file bodies and code by default. Channels
hide them until an owner or admin turns on **Channels** under **Request text
in chat approvals** in **Settings → Chat** (**Chat connections** in Classic).
**Direct messages** can be turned off there too. Slack stores the text, and
everyone in a channel can read it. The switches do not reveal secrets or
expand reference-only requests. A policy hold keeps its bounded excerpt in
direct messages whichever way the switch is set.

Turning off private alerts stops direct messages even if the route requests
them. Shared channel posts are separate. If both the route and your personal
settings request a direct message, you receive one copy per connection.
With **Quiet duplicate alerts** on, a queued private message normally delays
email by up to one minute. A short deadline reduces that delay. A decision
stops pending alerts, and a delivery failure brings them forward.

An administrator can choose **Send test message** for their linked DM, or enter
a channel ID to test channel delivery. Copy the ID from the bottom of the
channel’s **About** tab. **Test approval** posts a sample using the account’s
default human approval route. Its voters, quorum, expiry and audit work
normally. No agent or tool is waiting on the answer.

## Which to use

Both routes deliver interactive approval requests. Private messages work with
an existing standard route as soon as an eligible approver has linked their
account and turned on the connection. A Slack route can post to a shared
channel and send private messages to linked approvers.

### Post to a Slack channel

Use a channel when the team needs a shared record of requests and votes.
Everyone who can read the channel can see the post. Only linked Preloop
members eligible for that request, with permission to decide approvals, can
vote. Preloop checks their account, route eligibility, and access at the
time they act. Channel membership alone does not grant a vote.

1. Connect Slack ([Cloud](#connect-on-preloop-cloud) or
   [manifest](#set-up-slack-with-an-app-manifest)) and invite the bot to the
   channel. In Slack, open the channel details and add the app from
   **Agents & apps → Add agents and apps**.
2. Open **Inbox → Approval routes** (Classic: **Audit → Approvals → Approval routes**) and edit a human route or choose **Create route** (Classic: **New route**). Select **Slack:
   approve from the message**, choose the channel, keep **Send to approvers’ DMs**
   enabled if you want both deliveries, and save the route. Assign the
   route to the rule that needs review.
3. Link your Slack identity. Click **Approve**, or click **Deny** and enter
   an optional reason. For a question, click **Answer** and enter the option
   number or your answer. Use **Open in Preloop** for forms, full details, or
   requests that require additional authentication.

If an approver [changes the arguments](correct-a-call.md) in the console, a
button of an older post decides nothing and says so.

The post updates as votes arrive. A quorum route can show **1 of 2 approved**.
An unanswered request shows its deadline in the post. When the request closes,
the post shows the outcome and removes the decision buttons.

![A sample Slack channel selected in the route editor](../../assets/screenshots/approvals/slack-channel-setup.png)

<a id="use-a-standard-workflow-and-send-private-messages"></a>

### Use a standard route and send private messages

Use personal chat when each named approver should receive their own prompt.
A standard route notifies the selected users and members of the selected
teams. Each eligible approver can choose one or more linked chat connections
under **Settings → Notifications**. The private message is queued as soon as the
request is ready for human review, alongside any email or mobile push delivery.

1. Connect the bot in **Settings → Chat connections**. Follow the setup for
   Slack ([Cloud](#connect-on-preloop-cloud) or
   [manifest](#set-up-slack-with-an-app-manifest)),
   [Mattermost](../../chat-connections.md#mattermost-setup),
   [Discord](../../chat-connections.md#discord-setup), or
   [Microsoft Teams](../../chat-connections.md#teams-setup).
2. Use the standard route already assigned to your rule. If you are setting
   up a new rule, assign a standard route with the users or teams who should
   decide.
3. Each approver links their account. Then in **Settings → Notifications →
   Channels**, turn on the connection. Its toggle starts off even after linking.
   If you link from this switch, the page checks automatically.
4. Select **Send a test approval to me**. The bot sends a private sample that
   needs no vote. The connection shows the last delivery time and the reason
   for the most recent failure or cancellation, when available.

| Platform | What the bot sends and how to respond |
| --- | --- |
| Slack | A private message with **Approve**, **Review and approve**, **Deny**, or **Answer** buttons. The question dialog accepts an option number or typed answer. |
| Mattermost | Choose **Approve** or **Deny** on the private tool-call post, even when it shows a summary. **Open in Preloop** shows the full request. On instances with an HTTP or loopback URL, **Approve** and **Decline** links open Preloop for confirmation. For questions, reply `answer REQUEST_ID ANSWER` or use the displayed `/preloop /answer` command on a legacy slash-command connection. |
| Discord | A private message with commands. Run the server's `/preloop` command with `/approve REQUEST_ID`, `/deny REQUEST_ID`, or `/answer REQUEST_ID ANSWER` in the `message` field. The bot acknowledges privately. |
| Microsoft Teams | A personal Adaptive Card with **Approve**, **Decline**, and **Open in Preloop**. You can also reply `approve REQUEST_ID`, `deny REQUEST_ID`, or `answer REQUEST_ID ANSWER`. |

Private tool approval messages show the deadline and up to five other members
selected for a private chat notification. Slack displays the deadline in your
local time.

For a question with choices, enter the option number displayed in the message.
Free-text questions accept a typed answer. Open the request in Preloop to fill
a structured form. The bot updates its original prompt as the request closes
or expires. If the platform refuses the update, the bot can send a short
follow-up. You can receive a personal message even when the route also posts
in Slack. Turning off the preference keeps your account linked.

![A private Mattermost question with two numbered choices and its reply command](../../assets/screenshots/approvals/mattermost-question.png)

## Talk to a flow

1. On the connection card select **Add Ask Preloop as default**. With the
   account’s default AI model configured, `ask preloop What needs approval?`
   uses your permissions to read agents, spend, pending approvals and recent
   runs. Account answers arrive privately. For a managed agent, select an
   onboarded agent with Agent Control enabled and choose **Add Ask an onboarded
   agent**. Send `@Preloop ask agent QUESTION` to receive its answer in that
   Slack thread. Each question starts a run.
2. To use your own flow, enable it and give it a **Chat flow alias** under
   **Trigger configuration → Chat trigger**. Enable **Interactive conversation**
   if the flow should accept follow-ups. An administrator can set the
   connection’s **Default chat flow**.
3. DM the bot `help` to see the aliases you can run. Send
   `ask docs Where is the release checklist?`, replacing `docs` with an alias.
   With a default, use `ask QUESTION`. The acknowledgement links to the run
   or conversation in Preloop.
4. For an interactive flow, send follow-ups in the DM. In a channel, start
   with `@Preloop ask docs QUESTION`, then reply **in that thread** with
   `@Preloop FOLLOW-UP`. Mention the bot each time. The member who started
   the thread can continue it. Send `status` or `end` in the same context.
   A one-shot flow returns its result and ends.
5. Plain DM text with no active conversation goes to the account assistant.
   To address an existing managed-agent session explicitly, use
   `message AGENT_ID SESSION_ID TEXT`. Your Preloop permissions apply.

<!-- screencast: slack-chat -->

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Add to Slack is missing | On a self-hosted instance, use the manifest path or ask the operator to configure the centrally managed app. |
| After **Allow**, Preloop shows "Return to the browser that started Slack setup" | Allow was completed in a different browser or profile than the setup tab. Start **Add to Slack** again and finish in the same browser. |
| After Allow, the setup tab starts over | The setup tab was closed or reloaded. Select **Add connection → Slack → Add to Slack** again, select **Allow** in Slack, and continue in the same tab. |
| Slack cannot verify a URL | Check public HTTPS, DNS and ingress routing to the displayed callback. Use the same URL for events and interactivity. Verify again after entering the signing secret. |
| Discovery reports TLS, DNS, a timeout or a refused token | For TLS, check the API host’s trusted certificate authorities. Check DNS and outbound HTTPS for connection errors. For a refused token, complete installation and copy the Bot User OAuth Token from OAuth & Permissions. |
| A message arrives but buttons do nothing | Check Interactivity, the signing secret, and the API host clock. Refresh the app manifest and reinstall when adding scopes. |
| A test approval is missing | Open **Settings → Chat connections**. Check the destination beside **Test approval** and look in that DM or channel. **My delivery history** shows when Slack received the message and whether a decision is still pending. If the test stays queued, check **Worker ready**. |
| Approval delivery failed | Open **Approval requests** to decide pending calls. Follow the delivery warning to **Chat connections**, correct the reported problem, and send another test. |
| Channel is missing or delivery is refused | Invite the app to the channel. Refresh the channel list or enter the ID from **About**. Reinstall older apps with the current scopes. |
| A click is refused | Link the correct accounts, check route voters and quorum, then open the request in Preloop for its live status and account authentication requirements. |
| No flow responds | DM `help`. Check the alias, enabled state, and the sender’s flow permissions. In channels, mention the bot in the original thread. |
| Only a Review link appears | The route uses an incoming webhook. For buttons, connect the bot and select its Slack destination. |

### Outgoing webhook only

Open the incoming-webhook manifest link in the route form and choose your
workspace. For manual setup, open **Incoming Webhooks** in the Slack app settings
and turn on **Activate Incoming Webhooks**.
Open **Incoming Webhooks → Add New Webhook to Workspace**, pick the channel and
allow the install.
The Review button opens the live request. The webhook message stays as sent.
In the route select **Other / webhook · Slack incoming webhook**, paste the
URL, select **Send test message**, then save. Treat the URL as a secret.
[Slack incoming webhooks](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/)

## Operator configuration

Set `PRELOOP_URL` to the canonical HTTPS origin. Apply migrations and configure
the same database, JWT secret, and credential encryption key on the API and
chat worker. For Compose, start the stack with `docker compose --profile chat up -d`
(use the same Compose files as the rest of the installation). In Helm enable
`chatWorker.enabled` and set `environment.preloopUrl`.

For a centrally managed Slack app, use the manifest’s events, scopes and
interactivity with **both request URLs** set to
`https://preloop.example.com/api/v1/chat/slack/events`. Register the OAuth
redirect `https://preloop.example.com/api/v1/chat/setup/slack/callback`.
Replace the example origin throughout. In Compose set
`CHAT_SLACK_OAUTH_ENABLED=true`, `CHAT_SLACK_CLIENT_ID`,
`CHAT_SLACK_CLIENT_SECRET`, `CHAT_SLACK_SIGNING_SECRET` and
`CHAT_SLACK_REDIRECT_URI`. In Helm set `slackOAuth.enabled: true` and
`slackOAuth.existingSecret` to a Kubernetes Secret with the client ID, client
secret and signing secret under those environment variable names. The chart
derives the redirect from the public origin. The worker also needs the client
credentials for rotating installations. Manual apps use the per-connection URLs
in the setup wizard and require no centrally configured credentials.

The managed app also subscribes to the `app_uninstalled` and `tokens_revoked`
bot events. When a workspace removes the app, Preloop disables the connection
that owned it, so the workspace can be connected to another Preloop account. If
that notice was missed, a new installation releases the workspace only after
Slack confirms the old connection's token is revoked. While the old token still
works, the new **Finish** is refused until the workspace is disconnected in the
account that owns it.

If you created the managed app before this release, add the `app_uninstalled`
and `tokens_revoked` bot events under **Event Subscriptions** in the Slack app
settings. Only newly generated manifests include them.
