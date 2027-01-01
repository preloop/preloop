# Connect Your MCP Client

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page is in open-source Preloop.

Use Connection setup to connect your MCP client to the Preloop gateway.
Keep your existing model login and apply Preloop's tool rules, approvals
and audit trail.

## MCP connection setup

In the New UI, open **Tools → More → Connection setup**. In Classic, choose
**Tools → Set up MCP**. Both open `/console/tools?setup=mcp`.

1. Choose a service. If it uses individual sign-in, choose **Sign in** or **Reconnect**. Choose **Manage my provider sign-in** to review an existing connection. A successful discovery sign-in lets the account list tools. You still need your own provider authorization.
2. Check **Limit tool access**. Administrators can use **Open Tool sets** to create an enabled set of individual tools from this service. In New, choose **Continue connection setup** to return. In Classic, return to the guide on the same page and choose **Refresh setup status**. Select the saved set for this client.
3. Choose your client app and copy its configuration. All your direct and team limits still apply. Use the URL shown in setup if it differs from the account URL below.
4. Sign in from the app and list tools. Choose **Check client activity** to see whether Preloop received an authenticated request. Authorization alone does not verify use. Check the client result and audit log for the outcome of a call.

## Sign in to Preloop

In the New UI, open **Agents → Connections → Connect an agent**. Choose
**My Preloop sign-in**, the app and an available tool set or your current
inherited access. Confirm the provider accounts, review the endpoint and
follow the client instructions. The same dialog is available from Home and
Find. If you manage your own agents, **Existing agent key** lets you reuse
an active binding. Supply the key separately in your app.

For client instructions alone, open **Tools → More → Connect an agent** in
New or **Tools → Connect an agent** in Classic. Choose your client and follow
**MCP tools only, without the Preloop CLI**. To register a separate identity,
see [Connect a custom agent](../tools/framework-agent.md).

Use the full URL shown for your instance in place of
`https://preloop.example.com/mcp/v1` in the examples. Keep any tool set
path and optional [discovery suffix](../tools/external-mcp.md#discovery-mode-for-agents).
Activity confirms a request reached Preloop. Check the result in your client.

Preloop attributes tool calls to the MCP client and the Preloop user who signs
in. Setup uses no Preloop API key or client secret. Your client manages the OAuth
tokens.

### Claude Code

From your project directory, run:

```bash
claude mcp add --transport http --scope project preloop https://preloop.example.com/mcp/v1
```

Project scope writes the server URL to `.mcp.json`, which you can share with the
project. Each person signs in separately. Use `--scope user` to make the server
available to your user across projects. If Claude Code displays **New MCP server
found**, select an option that uses the server. The default leaves it disabled.
In Claude Code, open **/mcp → preloop → Authenticate** and sign in to Preloop.
[Claude Code MCP documentation](https://code.claude.com/docs/en/mcp)

### Codex CLI

Run `codex mcp add preloop --url https://preloop.example.com/mcp/v1` and
`codex mcp login preloop`. Complete sign-in in your browser.
[Codex MCP documentation](https://developers.openai.com/codex/mcp)

### Cursor

Run the install command from **Connect an agent**, or add the URL as the
`url` of an entry under `mcpServers` in `.cursor/mcp.json` for the project or
`~/.cursor/mcp.json` for your user. Select **Connect** in Cursor to sign in.
[Cursor MCP documentation](https://cursor.com/docs/mcp)

### VS Code

Run the `code --add-mcp` command from **Connect an agent**, or add a server
with `"type": "http"` and the Preloop URL under `servers` in the workspace's
`.vscode/mcp.json`. Open **MCP: List Servers**, start Preloop, and sign in when
prompted. [VS Code MCP documentation](https://code.visualstudio.com/docs/agent-customization/mcp-servers)

### Gemini CLI

Run `gemini mcp add --transport http --scope user preloop https://preloop.example.com/mcp/v1`.
In Gemini CLI, run `/mcp auth preloop` and sign in.
[Gemini CLI MCP documentation](https://geminicli.com/docs/tools/mcp-server/)

### Claude Desktop and Claude web

In **Customize → Connectors**, add a **Custom → Web** connector named Preloop.
Paste your full MCP URL, choose **Sign in now** and **Register automatically**,
then connect. This route requires a Preloop endpoint reachable over public
HTTPS because Anthropic's cloud connects to it. Your Claude plan and workspace
permissions govern who can add custom connectors.
[Claude custom connector documentation](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)

## API key setup

For headless setup, or for a client that accepts bearer headers, create a
tool-scoped key. In the **Tools** client picker, open **Use a tool-scoped key for headless
setup** to generate a client-specific command. Keep the key private. Preloop
attributes calls to the key and its owner.

### 1. Get Your API Key

Open `/console/settings/api-keys?purpose=mcp_client` and choose **Create API key**.

- **New UI** — Enter a **Key name** for your client and keep **Integration** as the purpose. **Read only · MCP** allows discovery. To make calls, select **Read and call tools · MCP**, then **Review access** and **Create API key**.
- **Classic UI** — In **Create MCP client key**, enter a **Key name** and choose **Create**. This grants `mcp:read` and `mcp:write`.

Copy the key when it appears. It is shown only once. An interactive MCP
client key uses your personal upstream sign-in. A managed agent needs its
own [upstream assignment](../tools/upstream-connection-modes.md#agents-and-api-keys).

To create a read and call key through the API, sign in with `preloop auth login` and run:

```bash
curl --fail-with-body -X POST "$PRELOOP_URL/api/v1/auth/api-keys" \
  -H "Authorization: Bearer $(preloop auth token)" \
  -H "Content-Type: application/json" \
  -d '{"name":"MCP client","purpose":"mcp_client"}'
```

Use the returned `key` value in the client's bearer header.

### 2. Add the bearer header

Use `https://preloop.example.com/mcp/v1` and set
`Authorization: Bearer YOUR_API_KEY` in the client. For guided examples, see
[Cline](#cline-vs-code), [Zed](#zed-editor), or [custom clients](#custom-clients).

## Cline (VS Code)

**Cline** is a popular VS Code extension for AI-powered coding assistance with MCP support.

### Installation

1. Open VS Code
2. Go to Extensions (Cmd+Shift+X or Ctrl+Shift+X)
3. Search for "Cline"
4. Click **Install**


### Configuration

#### Method 1: Via Settings UI

1. Open Cline settings:
   - Click Cline icon in sidebar
   - Click gear icon (⚙️) in top-right
   - Go to "MCP Servers" tab

2. Click **+ Add MCP Server**

3. Fill in the form:
  ```
  Name: Preloop
  URL: https://preloop.example.com/mcp/v1
  Transport: http-streaming
  Authentication Type: Bearer Token
  Token: YOUR_API_KEY_HERE
  ```

4. Click **Save** and **Test Connection**


#### Method 2: Via Configuration File

1. Open VS Code settings.json:
  - Cmd+Shift+P (or Ctrl+Shift+P)
  - Type "Preferences: Open Settings (JSON)"

2. Add MCP server configuration:

```json
{
  "cline.mcpServers": {
    "preloop": {
      "url": "https://preloop.example.com/mcp/v1",
      "transport": "http-streaming",
      "headers": {
        "Authorization": "Bearer YOUR_API_KEY_HERE"
      }
    }
  }
}
```

3. Save and reload VS Code

### Verify Connection

1. Open Cline panel (click Cline icon in sidebar)
2. Look for "Connected MCP Servers" section
3. You should see "Preloop" with green status
4. Click to expand and verify tools are listed


### Usage

In the Cline chat:

```
Using tools from Preloop, pay alice@example.com $500
```

Or reference specific tools:

```
Use the 'pay' tool to send $500 to alice@example.com
```

---

## Zed Editor

**Zed** is a modern code editor with native MCP support built-in.

### Installation

Download from [zed.dev](https://zed.dev)

**macOS:**
```bash
brew install zed
```

**Linux:**
```bash
curl https://zed.dev/install.sh | sh
```

**Windows:**
Download installer from [zed.dev/download](https://zed.dev/download)

### Configuration

1. Open Zed
2. Go to **Zed** → **Settings** (or Cmd+, / Ctrl+,)
3. Click **MCP Servers** in the sidebar
4. Click **+ Add Server**
5. Fill in the form:

```
Name: Preloop
URL: https://preloop.example.com/mcp/v1
Transport: http-streaming
Headers:
  Authorization: Bearer YOUR_API_KEY_HERE
```

6. Click **Save**


#### Alternative: Configuration File

Zed stores MCP config in `~/.config/zed/mcp.json`:

```json
{
  "servers": {
    "preloop": {
      "url": "https://preloop.example.com/mcp/v1",
      "transport": "http-streaming",
      "headers": {
        "Authorization": "Bearer YOUR_API_KEY_HERE"
      }
    }
  }
}
```

### Verify Connection

1. Open Command Palette: Cmd+Shift+P (or Ctrl+Shift+P)
2. Type "MCP: List Servers"
3. You should see "preloop" with status "Connected"
4. Type "MCP: List Tools"
5. Select "preloop"
6. Verify tools are shown


### Usage

Zed's AI assistant can use MCP tools:

1. Open AI panel: Cmd+Shift+A (or Ctrl+Shift+A)
2. In the chat:

```
Using Preloop tools, pay alice@example.com $500
```

Or invoke tools directly:

```
Execute the 'pay' tool with recipient=alice@example.com and amount=500
```

---

## Custom Clients

A client that signs members in with OAuth must use PKCE with the `S256` method.
Send `code_challenge` to `/oauth/authorize` and `code_verifier` to
`/oauth/token`. Without a challenge, authorization returns the OAuth error
`invalid_request`.

Building your own MCP client or using a different MCP-compatible tool?

`https://preloop.example.com/mcp/v1` is a single streamable-HTTP MCP endpoint speaking JSON-RPC 2.0. Any MCP SDK client (Python `mcp`, TypeScript `@modelcontextprotocol/sdk`, etc.) works against it: point the SDK's streamable-HTTP transport at the URL and set an `Authorization: Bearer YOUR_API_KEY` header. There are no REST-style sub-paths; all methods (`initialize`, `tools/list`, `tools/call`, ...) are JSON-RPC messages POSTed to the same URL.

### Minimal curl Example

The endpoint is stateless: `initialize` returns no `Mcp-Session-Id` header, and later requests carry no session id.

Initialize:

```bash
curl -X POST https://preloop.example.com/mcp/v1 \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"my-client","version":"1.0"}}}'
```

Then call a tool. Send the same headers, with no session header:

```bash
curl -X POST https://preloop.example.com/mcp/v1 \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"request_approval","arguments":{"operation":"Test call","context":"Custom MCP client","reasoning":"Testing my custom MCP client"}}}'
```

`request_approval` requires `operation`, `context` and `reasoning`. If a tool has an approval route, the call blocks until the approval is granted or declined: approval enforcement happens server-side, and your client just sees the final tool result (or an error if declined).

## Next Steps

**Next:** [Test Your Workflow](test-workflow.md) - Verify your setup works correctly.
