# Create and manage API keys

API keys let a client call the Preloop model gateway and MCP endpoints. Send
the key in the `Authorization: Bearer <key>` header.

API keys are part of every edition: Preloop, Preloop Cloud and Preloop
Enterprise.

## Open the API keys page

1. In the console sidebar, open **Settings**.
2. Under **Developers**, click **API keys**.

The page opens at `/console/settings/api-keys`.

## Create a key

1. Click **Create API key**.
2. Enter a **Key name**, for example `ci-runner`. Names must be unique in
   the account.
3. Pick a **Key Expiry**: **Never**, **7 Days**, **30 Days** or **90 Days**.
   The default is Never.
4. Click **Create**.
5. Click **Copy key**, store the key somewhere safe, then click **I have
   copied my key**.

You can see the key only once. If you lose it, revoke it and create a new
one.

Test the key with curl:

```bash
curl -H "Authorization: Bearer $PRELOOP_API_KEY" \
  https://preloop.example.com/api/v1/auth/api-keys
```

## Keys for agents and flows

Do not create agent keys here. Open **Agents**, choose the agent, and use its
**Credentials** tab.

Two kinds of keys appear in the list without you creating them:

- Keys with an **Agent** badge were created when an agent was onboarded.
- Flow execution keys are created for one flow run and revoked when the run
  ends.

## Read the key list

| Column | Meaning |
| --- | --- |
| **Name** | The key name. Click it to open the key. |
| **Status** | **Active now**, **Recently active**, **Idle**, **Expired** or **Revoked**. |
| **Created** | When the key was created. |
| **Last activity** | The last time the key was used, or Never. |
| **Recent usage** | Recent model calls and tool calls made with the key. |
| **Expires** | When the key expires, or Never. |

![Settings > API keys with agent keys and their recent usage](../assets/screenshots/guide/apikeys.png)

Use **Search keys** to find a key by name. Revoked and expired keys are
hidden. Click **Show all** under the table to see them, and **Hide them** to
hide them again.

## Limit what a key can do

Click a key name to open its page. Next to its status, dates and spend, the
page has these sections:

- **Session observer** shows the sessions that used the key.
- **Allowed models and spend**: turn on **Restrict to selected models** to
  limit the key to the models you pick. When it is off, the key can call any
  model on the account.
- **Budget policy** sets a spending limit for the key.
- **Tool policies** sets tool rules that apply only to calls made with this
  key.

## Revoke a key

1. Open the row menu on the key.
2. Click **Revoke key**, then confirm.

Anything that still uses the key stops working at once. This cannot be undone.

If something still tries a deleted key, the top of this page names the key, the
number of refused attempts and the time of the last one. The first attempt is
also in the audit log, as **Stopped keys still tried**. Later attempts are only
counted.

To revoke several keys, select their rows and click **Revoke**. Revoked and
expired keys cannot be selected.

## Related pages

- [Connect an MCP client](getting-started/connect-mcp-client.md)
- [Agent credentials](agent-credentials.md)
- [API](api.md)
