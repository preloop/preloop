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

## Which to use

### Post to a Slack channel

Use a channel when the team needs a shared record of requests and votes.
Everyone who can read the channel can see the post. Only linked Preloop
members eligible for that request, with permission to decide approvals, can
vote. Preloop checks their account, workflow eligibility, and access at the
time they act. Channel membership alone does not grant a vote.

1. [Connect Slack](#connect-a-self-hosted-instance) and invite the bot to the
   channel.
2. In **Tools → Workflows**, edit or create a human workflow. Select **Slack**,
   choose the channel, and save the workflow. Assign the workflow to the rule
   that needs review.
3. Link your Slack identity. Click **Approve**, or click **Decline** and enter
   an optional reason. For a question, click **Answer** and enter the option
   number or your answer. Use **Open in Preloop** for forms, full details, or
   requests that require additional authentication.

The post updates as votes arrive. A quorum workflow can show **1 of 2 approved**.
A closed post shows its outcome and removes the decision buttons.

![A sample Slack channel selected in the workflow editor](../../pr-screenshots/personal-chat-approvals/slack-channel-setup.png)

### Use a standard workflow and send private messages

Use personal chat when each named approver should receive their own prompt.
A standard workflow routes to its named users and the members of its named
teams. Each eligible approver can choose one or more linked chat connections
under **Settings → Notifications**. The private message is queued as soon as the
request is ready for human review, alongside any email or mobile push delivery.

1. Connect the bot in **Settings → Chat connections**. Follow the setup for
   [Slack](#connect-a-self-hosted-instance),
   [Mattermost](../../chat-connections.md#mattermost-setup),
   [Discord](../../chat-connections.md#discord-setup), or
   [Microsoft Teams](../../chat-connections.md#teams-setup).
2. In **Tools → Workflows**, choose a standard workflow and add the users or
   teams who should decide. Assign it to the rule that needs review.
3. Each approver opens **Settings → Notifications → Channels**, turns on the
   desired connection, and follows the private linking instructions if needed.
   Select **Check link status** after the bot confirms the link.
4. Select **Send a test approval to me**. The bot sends a private sample that
   needs no vote. The connection shows the last delivery time and the reason
   for the most recent failure or cancellation, when available.

| Platform | What the bot sends and how to respond |
| --- | --- |
| Slack | A private message with **Approve**, **Decline**, or **Answer** buttons. The question dialog accepts an option number or typed answer. |
| Mattermost | A private post with commands. Reply `approve REQUEST_ID`, `deny REQUEST_ID`, or `answer REQUEST_ID ANSWER`. For a legacy slash-command connection, use the displayed `/preloop` prefix. |
| Discord | A private message with commands. Run the server's `/preloop` command with `/approve REQUEST_ID`, `/deny REQUEST_ID`, or `/answer REQUEST_ID ANSWER` in the `message` field. The bot acknowledges privately. |
| Microsoft Teams | A personal bot message with commands. Reply `approve REQUEST_ID`, `deny REQUEST_ID`, or `answer REQUEST_ID ANSWER`. |

For a question with choices, enter the option number displayed in the message.
Free-text questions accept a typed answer. Open the request in Preloop to fill
a structured form. The bot updates its original prompt as the request closes
or expires. If the platform refuses the update, the bot can send a short
follow-up. You can receive a personal message even when the workflow also posts
in Slack. Turning off the preference keeps your account linked.

![A private Mattermost question with two numbered choices and its reply command](../../pr-screenshots/personal-chat-approvals/mattermost-question.png)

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
