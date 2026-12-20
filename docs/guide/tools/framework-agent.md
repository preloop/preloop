# Connect a custom agent

Use a managed agent when an application needs its own identity in audit records
and approval requests. For an app that uses your own sign-in or a key you
already have, use [Connect your MCP client](../getting-started/connect-mcp-client.md).

## Choose a setup

- **New UI** — Open **Agents → Connections → Connect an agent**. Start with
  **My Preloop sign-in** and a new app. Choose **Set up a managed agent**
  before continuing. You can also reach this dialog from Home or Find.
  **Agents → Add an agent → Other setups** opens custom registration directly.
- **Classic UI** — Open **Tools → Connect an agent**. In the New UI, the same
  client picker is under **Tools → More → Connect an agent**. Select
  **Custom agent or any MCP client**. To start from a saved limit, first
  choose the set in Classic or expand it in **Tools → Tool sets** in the New UI.
- **Guided setup** — Use **Set up MCP** in Classic or **Tools → More →
  Connection setup** in the New UI. Check the service, select an enabled
  set and complete any required personal sign-in. Under **Connect a client
  app**, choose **Set up a managed agent**.

Registration requires permission to manage your own agents. Only an account
administrator can select another owner or assign a tool set. If you cannot
register under the selected limit, ask an administrator to review it.
Personal sign-in remains available to eligible members.

The New UI also offers **Agents → Add an agent** for a dedicated tools-only
key. This separate flow requires permission to manage your own agents and
to view and manage tools. Review shows the tool endpoint the agent will use
and every chosen tool with what will happen to it, before
**Create agent and key**. The endpoint starts working when you create the
agent; the key is created then and shown once.

Verify offers two snippets for that endpoint: an MCP client configuration
and a terminal check that lists the tools. Both read the key from
`PRELOOP_API_KEY` and never contain it. **First call** shows Connected once a
request on this key reaches the endpoint (listing tools counts), then each
tool call that arrives: allowed, held for approval, refused or failed. Only a
read that runs completes setup. The check reads every 5 seconds for 10
minutes, then every 30 seconds, and stops after an hour; **Check now** reads
at once. While the dialog is open, the address carries the check (never the
key), so reloading the page reopens Verify, where you can replace a lost key.
Closing the dialog removes it from the address.

## Register a custom agent

1. Name the agent. Choose **MCP tools only** to keep model routing unchanged,
   **MCP tools and models** for both sets of instructions, or **Models only**
   for model instructions without MCP setup. The choice guides setup and
   does not restrict the credential's scopes. A selected tool set stays
   assigned in all three modes until you change it. An inherited personal
   endpoint alone does not create a direct assignment.
2. Check the owner and direct assignment under **What this allows**. An
   administrator can also choose **Create tool set** inside the form.
   If a selected set is missing or disabled, reopen setup with an enabled set.
   An unavailable count or a set with no usable tools requires confirmation.
   Other account and owner limits still apply.
3. For a model setup, continue to choose allowed models or configure them
   later. Select **Register agent & mint credential**. Store the credential
   immediately. It appears once and disappears after first use or on exit.
4. For MCP, copy the endpoint and supply the authorization header separately.
   [Discovery mode](external-mcp.md#discovery-mode-for-agents) is optional.
   Check the result of a permitted read in the client. A search alone cannot
   verify tool use. The wizard needs permission to view agents to check the
   issued credential's activity.

## Connect from TypeScript

This example reads the MCP URL from `PRELOOP_MCP_URL` and the credential
from `PRELOOP_AGENT_TOKEN`. Store only the value following `Bearer` there.
Keep credentials out of URLs.

This TypeScript example uses the AI SDK MCP client (`@ai-sdk/mcp`). Its
`tools` result can be passed directly to an agent that accepts AI SDK tools.
Keep the client open while the agent is running.

```typescript
import { createMCPClient } from "@ai-sdk/mcp";

const url = process.env.PRELOOP_MCP_URL;
const token = process.env.PRELOOP_AGENT_TOKEN;
if (!url || !token) throw new Error("Missing Preloop connection details");

const client = await createMCPClient({
  transport: { type: "http", url, headers: { Authorization: `Bearer ${token}` } },
});
try {
  const tools = await client.tools();
  console.log(Object.keys(tools));
} finally {
  await client.close();
}
```

If you leave before copying the credential, open the agent in **Agents**
to manage, revoke or rotate its credentials. The agent's tool set stays
assigned across credential changes. An administrator can review assignments
under **Who uses this tool set** in [Tool sets](tool-sets.md).
