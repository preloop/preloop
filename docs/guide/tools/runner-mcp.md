# Use MCP servers on your computer

Your agent connects to Preloop. A runner on your computer makes the local
call. You can use an installed stdio server or a Streamable HTTP server on
loopback without opening an inbound port.

## Choose a server

Sign in as the member who registered the runner. Start the updated runner
on the computer where the server runs. Keep desktop apps open and signed in.
You need permission to create MCP servers and permission to scan them.

```sh
preloop runner mcp discover
preloop runner mcp add documents
```

Discovery reads the user-level Cursor, Claude Code and Claude Desktop JSON
files and prints supported names. It starts nothing. Add selects exactly
one name. Only choose servers you trust. A command in a client configuration
can run programs with your operating system privileges.

For another client, or if two files contain the same name, supply a JSON file
with an `mcpServers` object. Here are two example entries.

```json
{
  "mcpServers": {
    "documents": {"command": "example-docs", "args": ["mcp"]},
    "notes": {"url": "http://127.0.0.1:8765/mcp"}
  }
}
```

```sh
preloop runner mcp discover --config-file local.json
preloop runner mcp add notes --config-file local.json
```

Use a private file readable only by you. Stdio accepts an `env` object.
HTTP accepts a `headers` object for an app-issued access token. Values are
literal. The runner does no shell or variable expansion. HTTP requires an
explicit port on localhost, 127.0.0.1 or [::1]. Redirects and environment
proxies are disabled. Complete sign-in locally before scanning. Browser OAuth
negotiation with the local app is unavailable.

## Scan and choose who can call

1. Open **Tools** in either console and select the new runner server.
   Check its machine and online state. Save a tool prefix if needed.
2. Select **Scan tools**. Review the published schemas and access rules.
   Disable tools you do not need. Require approval for sensitive actions.
3. Runner servers start private. Use your own OAuth sign-in, personal
   MCP client key or an agent connected exclusively for you through Agent
   Access. The [Only me](external-mcp.md) checks apply at the gateway and
   the runner checks your membership and machine consent on each call.
   Shared keys, shared agents, flows and other members cannot use a private
   server, even through a tool set. For a shared provider where everyone
   needs a separate sign-in, use [Each member signs in](member-connections.md)
   on a remote server instead.
4. To let the account use the server, the owner with permission to manage
   MCP servers chooses **Share with whole account** and confirms the warning.
   **Members and their agents can then run calls on your computer with your
   access.** Set rules before sharing. Choose **Make private** to withdraw
   account access.

Commands, arguments, URLs, environment settings and headers stay in a private
allowlist on the machine. Tool names, schemas, call arguments and results
travel through Preloop. Review the data a tool exposes. Use the same
[access rules](external-mcp.md), redaction and audit controls as for other
servers. The runner blocks literal credential echoes. A trusted program can
still read local data or transform a secret, so only grant the access it needs.

## When the computer sleeps

Preloop lists cached tools. An offline call names the machine and does not
wait for it to reconnect. If the connection drops during a write, check the
app before trying again. An approved call that could not start does not run
on wake. A new request needs its own authorization.

The first version supports tools only. It does not expose resources or prompts,
or accept sampling, elicitation or roots requests. Each request and response
must fit in 512 KiB. Large attachments may exceed the limit.

## Stop sharing

```sh
preloop runner mcp remove documents
```

Remove revokes local consent even while offline. Delete the registration in
Tools to remove the cached inventory. The runner copies settings at add time.
To replace settings or renew consent after a credential rotation, remove the
entry, delete the registration, add it again and review its rules. A removed
runner or an inactive owner cannot serve calls. Restarting a foreground
runner can rotate its token. A normal websocket reconnect keeps it. A policy import can reference
a registered server and restore rules, but cannot enroll a machine or share it.
