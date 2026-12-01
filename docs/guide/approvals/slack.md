# Slack: approvals and chat

Connect one Slack workspace in **Settings → Chat connections**. An administrator
installs the bot once. Each member pairs their own Slack and Preloop accounts.
The same bot delivers approval requests and starts conversations with flows.

## Connect on Preloop Cloud

1. Select **Add connection → Slack → Add to Slack**. Choose the workspace
   and allow installation. If your workspace requires app approval, ask a
   Slack administrator to approve the install.
2. Return to the setup tab, select **Refresh installation**, check the workspace,
   and select **Finish**.
3. Invite the app to each channel where you want approval messages or chat.
   In Slack, open the channel and choose **Integrations → Add apps**.

## Connect a self-hosted instance

The API and chat worker need outbound access to Slack. Slack needs public HTTPS
access to the API callback for chat messages, button clicks, and decline modals.
With an internal-only instance you can still post an outgoing incoming-webhook
notification. Members can follow its Review link wherever they can reach Preloop.

1. In **Settings → Chat connections → Add connection**, choose **Slack** and
   **Set up with an app manifest**. Open the **create a Slack app from a
   manifest** link. It includes the YAML for this instance. You can also use
   the copy button and paste the YAML into Slack’s manifest editor.
2. Choose your workspace, review the permissions and create the app. Then open
   **OAuth & Permissions → Install to Workspace** and authorize installation.
   Slack displays the bot token on that page after installation.
3. Paste the **Bot User OAuth Token** from that page, the **Signing Secret**
   from **Basic Information → App Credentials**, and the **Workspace ID** (the
   segment starting with T after `/client/` in the Slack web app URL) into Preloop. Select
   **Discover bot and workspace** and **Finish**. The token must belong to
   the workspace you entered.
4. In Slack, check **Event Subscriptions** and **Interactivity & Shortcuts**.
   Both use the request URL shown in Preloop. If Slack asks to verify the URL
   again, retry after saving the credentials. To add an icon, go to **Basic
   Information → Display Information → App icon**. Invite the app to the channel.

A reserved URL can echo a verification challenge before Slack issues credentials. Chat events and button actions require the signing secret. The status card refreshes automatically while the page is open.

The manifest enables the app’s Messages tab, subscribes to DMs and app mentions,
and enables interactivity. Slack commands in this guide are ordinary messages.
You do not need to register a slash command.

<!-- screencast: slack-setup -->

## Link your account and send a test

Open **Settings → Chat connections → Link my account**. Copy the command and
send it in a **DM to the bot**. The code expires in ten minutes. Refresh the
connection to check **Your account is linked**. You can also start linking
by clicking an approval button and following the private link Slack shows.
Confirm the Slack user and workspace in the console, then click the original
button again. **Unlink my account** revokes the pairing.

An administrator can choose **Send test message** for their linked DM, or enter
a channel ID to test channel delivery. Copy the ID from the bottom of the
channel’s **About** tab. **Test approval** posts a sample using the account’s
default human approval workflow. Its voters, quorum, expiry and audit work
normally. No agent or tool is waiting on the answer.

## Personal approval notifications

Open **Settings → Notifications** and turn on the connection you want under
**Channels**. Each enabled account connection has a switch. If you have not
paired this identity yet, follow the private linking instruction beside the
switch, then select **Check link status**. Existing pairings start with this switch on after
upgrade. An eligible member therefore receives a DM even when a workflow also
posts to a shared Slack channel. New pairings start with the switch off unless
created from this preference.

Your bot sends a private message for requests you can decide, including the
default workflow. **Quiet duplicate alerts** gives mobile push a one-minute
head start when push is available. If you vote, the request closes, or you turn
the switch off before delivery, the personal reminder is skipped. Turning it
off keeps your chat pairing. A workflow can still explicitly send to its
selected Slack channel or DM destination.

### Slack

Use **Approve** or **Decline** in the DM. Slack shows a reason dialog for a
decline and updates the message with quorum progress and the final outcome.

### Mattermost

Follow the command in the private bot message. With the direct-message
connection, send `approve REQUEST_ID` or `deny REQUEST_ID`. A slash-command
installation uses `/preloop /approve REQUEST_ID` or `/preloop /deny REQUEST_ID`.
The original DM updates when the request closes or expires.

### Discord

The bot sends a DM. Use the registered `/preloop` command with the message
`/approve REQUEST_ID` or `/deny REQUEST_ID`. The bot edits its original DM
with the final status.

### Microsoft Teams

Open the Preloop app in personal chat and send `approve REQUEST_ID` or
`deny REQUEST_ID` as shown in the message. The bot updates the original
activity when the request closes or expires.

## Decide an approval

Open **Tools → Workflows**, create or edit a human approval workflow and select
**Slack**. Choose a channel the bot has joined, select **Send to approvers’ DMs**,
or use both. Save the workflow and assign it to the rule that needs review.

Everyone in the channel can read the agent, tool, matched rule, displayed
argument values, expiry, and voting progress. Choose a restricted channel
or DMs for sensitive workflows. **Approve** casts a vote. **Decline** opens a
modal with an optional reason. Preloop checks your linked identity and current
permissions on each decision. **Open in Preloop** opens the authenticated
request for details, structured answers or additional authentication.

All posted copies refresh as votes arrive. A quorum workflow shows progress
such as **1 of 2 approved**. After resolution or expiry the post shows its
outcome and removes the decision buttons. The approval history records the
linked Preloop user and the Slack decision channel.

<!-- screencast: slack-approve -->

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
| Add to Slack is missing | Use the manifest path, or ask the operator to configure the centrally managed app. |
| Slack cannot verify a URL | Check public HTTPS, DNS and ingress routing to the displayed callback. Use the same URL for events and interactivity. Verify again after entering the signing secret. |
| Discovery reports TLS, DNS, a timeout or a refused token | For TLS, check the API host’s trusted certificate authorities. Check DNS and outbound HTTPS for connection errors. For a refused token, complete installation and copy the Bot User OAuth Token from OAuth & Permissions. |
| A message arrives but buttons do nothing | Check Interactivity, the signing secret, and the API host clock. Refresh the app manifest and reinstall when adding scopes. |
| Test message succeeds but test approval or chat is silent | Check **Worker ready**, **Provider event received** and **Your account is linked**. Start the chat worker and check its delivery history. |
| Channel is missing or delivery is refused | Invite the app to the channel. Refresh the channel list or enter the ID from **About**. Reinstall older apps with the current scopes. |
| A click is refused | Link the correct accounts, check workflow voters and quorum, then open the request in Preloop for its live status and account authentication requirements. |
| No flow responds | DM `help`. Check the alias, enabled state, and the sender’s flow permissions. In channels, mention the bot in the original thread. |
| Only a Review link appears | The workflow uses an incoming webhook. For buttons, connect the bot and select its Slack destination. |

### Outgoing webhook only

Open the incoming-webhook manifest link in the workflow form and choose your
workspace. For manual setup, choose **Pick features** and add the
`incoming-webhook` scope under **OAuth & Permissions** and turn on **Activate Incoming Webhooks**.
Open **Incoming Webhooks → Add New Webhook to Workspace**, pick the channel and
allow the install.
The Review button opens the live request. The webhook message stays as sent.
In the workflow select **Other / webhook · Slack incoming webhook**, paste the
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
