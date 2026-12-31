# REST APIs

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Everything on this page ships in open-source Preloop.

Add an API that has no MCP server. Preloop calls the API itself, and each operation you select becomes a tool. Agents see it in `tools/list` and call it with `tools/call`, like a tool of an MCP server. Access rules, approvals, tool sets, audit events and connection modes apply unchanged.

## Add an API

You need permission to add MCP servers. **Each member's own** credential also needs an account administrator.

1. Open **Tools** and choose **Add MCP server**. In the New UI, open **Tools → Servers** and choose **Connect a server**.
2. Choose **REST API**.
3. Say where the operations are described:
    - **OpenAPI document at an address**: OpenAPI 3.x, JSON or YAML, up to 5 MB. Preloop reads it without a credential. An address with a user name, token or key in it is refused, because everyone who can view the service sees the address. Upload the document instead.
    - **OpenAPI file**: the same document, uploaded.
    - **I enter them by hand**: a method, a path such as `/v1/items/{id}`, parameters and an optional JSON Schema for the body.
4. Check the name, the base URL and the authentication. Preloop fills them in from the document when it names them.
5. Select the operations. The list shows the method, path, tool name and purpose of each one, and the host that receives the requests. Nothing is selected for you. **Select all reads** selects every GET and HEAD operation.
6. Choose **Add**.

Operations that are not selected are never visible to agents.

A document can describe requests that Preloop does not send, such as file uploads. Those operations are listed as **Not available** with the reason.

## Reads, writes and Read-only

GET and HEAD operations are reads. They carry `readOnlyHint: true`, so **Server preset · All enabled tools** lets them run by default. Every other method is marked **Can change data** and carries `readOnlyHint: false`.

**Read-only** is on for a new API. While it is on, Preloop refuses every method except GET and HEAD when the tool is called, even if a rule allows the call. Turn it off to let selected writes run, subject to your rules.

The HTTP method decides what counts as a read. If an API changes data on GET, do not select that operation, or hold it with a rule.

## Authentication

| Authentication | What Preloop sends |
| --- | --- |
| None | Nothing |
| Bearer token | `Authorization: Bearer …` |
| API key | The key in a header or a query parameter that you name |
| Username and password | HTTP basic authentication |

Credentials are stored encrypted, like those of MCP servers. The console and the API never return them.

- With **One shared credential**, every permitted caller uses the same one.
- With **Each member's own**, members enter theirs under [their connections](member-connections.md). For basic authentication they enter `user:password`. Agents and API keys need an assignment. See [connection modes](upstream-connection-modes.md).

A credential belongs to one host. If you change the base URL to another host, enter the credential again.

Preloop compares the host of the base URL with the servers the document names. If they differ, the document names none, or the base URL uses `http` where the document uses `https`, the form shows both hosts and asks you to confirm before it saves. The API and the command line save the settings and return a warning. If you go back and choose another document, the form starts again with its base URL and authentication, and the credential and the selected operations are cleared.

Prefer a header over a query parameter when the API offers both. Addresses with a key in them can end up in the logs of the API's own servers.

## What Preloop sends and returns

- Path arguments are encoded, so a value always stays inside its path segment. Values that contain `.` or `..` as a segment are refused.
- An argument can set only the query parameters, headers and body that you reviewed. It cannot add a credential or replace the HTTP method.
- A call sends one request. Preloop never repeats it. If the answer to a write is lost, the tool says that the change may have happened.
- Redirects are not followed, because they could take the credential to another host.
- A request may take 30 seconds, and an answer 60 seconds in total.
- Answers are JSON or text up to 1 MB. Larger and binary answers are described instead of returned.
- If the API repeats the credential in an answer, it is masked.

## When the document changes

Choose **Edit connection**, then **Refresh from document**. For an uploaded document, choose the newer file. **Scan for tools** also reads the address again.

Preloop marks operations as **New**, **Changed** or **Removed** and says what changed. Agents keep the operations you reviewed until you save. New operations start unselected. The base URL stays as you saved it. If the document now names other servers, the form asks you to confirm the host.

If the document cannot be read, the published operations keep working.

## Private networks

Preloop refuses loopback, private and link-local addresses, including host names that resolve to them. The check runs on every call. Plain `http` is refused as well.

On a self-hosted instance the operator can list the ranges that REST APIs may use:

```bash
REST_API_ALLOWED_CIDRS=10.20.0.0/16,192.168.10.5/32
```

Set it on the API service. Plain `http` is accepted only for addresses in these ranges. For a host name such as `localhost` that also has an IPv6 address, list that one too, for example `::1/128`. Link-local addresses and the metadata services of cloud providers are always refused.

## Policy as code

A policy file carries the published operations. Applying it does not contact the API.

```yaml
mcp_servers:
  - name: crm
    url: https://api.example.com
    transport: rest-api
    auth_type: bearer
    tool_prefix: crm
    rest_api:
      read_only: true
      spec_url: https://api.example.com/openapi.json
      operations:
        - method: GET
          path: /v1/profiles/{id}
          name: get_profile
          description: Read a profile
          parameters:
            - name: id
              in: path
              required: true
              schema:
                type: string
```

Exports leave out credentials and operations that are not published.

## Command line

```bash
# Print the operations. Nothing is saved.
preloop mcp-servers add-rest --openapi https://api.example.com/openapi.json

# Publish the reads.
preloop mcp-servers add-rest --name crm \
  --openapi https://api.example.com/openapi.json \
  --bearer-token "$TOKEN" --all-reads

# After the document changed.
preloop mcp-servers scan crm
preloop mcp-servers operations crm
preloop mcp-servers select-operations crm --operation "GET /v1/profiles"
```

`select-operations` publishes exactly the operations you name and withdraws the others.
