# Connect a custom agent

Open **Agents → Deploy new agent → Connect a custom agent**. Give the agent a name, choose its
owner and optionally assign a tool set. Continue to the optional model selection and select **Register agent & mint credential**. Copy the MCP URL and the authorization header. The value following `Bearer` is the credential. Store them as `PRELOOP_MCP_URL` and
`PRELOOP_AGENT_TOKEN` in the agent’s environment. The credential is shown
once. The agent has its own identity in audit records and approval requests.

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

Open the agent’s credential list to revoke or rotate its credential. Its tool set follows the agent across credential changes. Change the assignment under
**Tools → Tool set → Who uses this tool set**.
