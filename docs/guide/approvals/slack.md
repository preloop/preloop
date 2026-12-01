# Slack approvals

Editions: OSS, Cloud, Enterprise. Unless stated otherwise, everything on this page ships in OSS.

After reading this page you can send a workflow's approval requests to a Slack
channel, check that it works, and know what a person in that channel can do
with a request.

## What arrives in Slack

When an agent's call needs approval, Preloop posts one message to the channel:
the request in plain words, the tool and its arguments, and a **Review**
button. **Review** opens the request in Preloop, where an approver approves or
declines it. The message itself has no Approve or Decline buttons (see
[Buttons in Slack](#buttons-in-slack) below).

## Set it up

You need permission to add apps to your Slack workspace.

1. Open Slack's page
   [Sending messages using incoming webhooks](https://api.slack.com/messaging/webhooks)
   and click **Create New App**. Choose to pick features yourself, give the
   app a name such as "Preloop approvals", and pick your workspace.
2. In the app's settings, open **Incoming Webhooks** and turn on
   **Activate Incoming Webhooks**.
3. Click **Add New Webhook to Workspace**, pick the channel where approval
   requests should go, and click **Allow**.
4. Copy the webhook URL. It looks like
   `https://hooks.slack.com/services/` followed by three parts Slack generates.

Then in Preloop:

1. Open **Tools**, click **Workflows**, then **New workflow** (or click **New**
   next to the workflow list when you add a rule).
2. Under **Type**, pick **Slack**.
3. Paste the webhook URL into **Incoming Webhook URL**.
4. Click **Send test message**. A message from Preloop appears in the channel
   you picked. If it does not, the form says what Slack answered.
5. Save the workflow, and pick it in the rules that should ask for approval.

The webhook URL is a secret: anyone who has it can post to that channel.
Preloop stores it encrypted and never shows it to agents.

## In policy YAML

```yaml
approval_workflows:
  - name: Payments approvals
    timeout_seconds: 600
    channel_configs:
      slack:
        webhook_url: <your Slack incoming webhook URL>
```

## Buttons in Slack

Approving or declining without leaving Slack needs a Slack app with
interactivity, not an incoming webhook. Two options exist today:

- **Chat connections** (where your deployment offers them): connect a Slack
  workspace under **Settings, Chat connections**. Linked approvers then get
  approval notices in a direct message and can answer with `approve
  REQUEST_ID` or `deny REQUEST_ID`. See [Chat connections](../../chat-connections.md).
  This needs the chat worker and a public HTTPS address for Preloop.
- **Incoming webhook** (this page): one channel, a **Review** button, the
  decision is made in Preloop.

One-click **Approve** and **Decline** buttons on the channel message are not
available yet.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| "That is not a Slack incoming webhook URL" | Copy the URL from the app's **Incoming Webhooks** page. It starts with `https://hooks.slack.com/services/`. |
| Slack answered `403` or `invalid_token` | The webhook was removed or the app was uninstalled. Add a new webhook and paste the new URL. |
| Slack answered `404` or `channel_not_found` | The channel was archived or deleted. Add a new webhook for another channel. |
| The test message arrives but approval requests do not | Check that the rule uses this workflow: open the tool's rules on the **Tools** page. |
