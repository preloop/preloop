# Dedicated keys on a per-member OAuth server

One MCP server owns the tool inventory, rules, approvals and tool sets.
The server’s OAuth grant lists tools. The gateway chooses a credential for
each call after resolving the authenticated principal.

| Caller selection | Credential sent upstream |
| --- | --- |
| Member or interactive client | The member’s OAuth access token |
| Assigned member with consent | The selected member’s OAuth access token |
| Dedicated account | The caller’s confirmed OAuth grant |
| Dedicated API key | The caller’s restricted key in the server’s agent key header |
| Missing, incomplete or rejected grant | No call |

## Storage and replacement

A service assignment without a token starts the existing OAuth flow. With a
token, the CRUD layer encrypts the key on the caller’s connection and sets
`is_service_key`. The flag defaults to false for existing grants. The console
reads the method without opening the encrypted credential. A member cannot
submit a key on an OAuth server.

Replacement deletes the previous assignment, grant and pending authorization
transactions under the server lock. A late OAuth callback cannot replace a key.
Disconnect also removes the caller’s authority. Neither operation revokes a
member’s personal grant.

## Dispatch

`agent_key_header` defaults to `Authorization`, which uses Bearer authentication.
A custom name such as `X-API-Key` sends the raw key. Changing this field advances
the server grant revision so an in-flight call must pass the dispatch check
again. Existing provider connections remain valid.

The gateway uses the selected credential for grant introspection when configured.
Only OAuth grants enter the refresh flow. A rejected key requires replacement.
Tool-call audit metadata records `agent_owned` or `key_owned` and
`credential_kind` of `key`. Policy exports include the header name and exclude
caller credentials.
