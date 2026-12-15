# Review the requests inside an execute tool

Some MCP servers expose a search tool and an execute tool. The agent sends the
execute tool a JavaScript snippet. Preloop can read that snippet before
dispatch and use the HTTP methods and paths it finds to decide the **whole tool
call**. Inspection is static. The upstream server executes the code. A decision
covers every request in the snippet, including branches that might never run.

## Add a rule

Open **API Catalog**, open the server's actions menu and choose **Write
rules for multiple tools**. You can also choose **Add a rule** in the execute tool’s decision ladder on **Tools**. Under **Code inspection presets**, expand **Example
calls** under a preset to see how reads, updates, deletes and an indirect call
would be decided. Existing higher-priority rules match first.

| Preset | Decision |
| --- | --- |
| Reads run, writes need approval | Allow a completely understood set of GET, HEAD and OPTIONS requests. Ask for approval otherwise. |
| Every call needs approval | Ask for approval on every invocation. |
| Deny deletes, approve other writes | Block a snippet with a recognized DELETE, require approval for other writes and allow reads. |

Anything Preloop cannot read for certain is treated as a write. Approval rules
use the tool's workflow or the account default. An approval needs a configured
workflow before the gateway can release the call.

The Cloudflare API MCP server's `execute` tool has a built-in profile for
`cloudflare.request({method, path})` and `fetch`. On other execute tools with a
required string argument named `code`, `script` or `source`, adding a preset
enables the generic JavaScript `fetch` profile. A policy-as-code tool definition
can enable it with `custom_config: {code_inspection: fetch}`.

## Write a condition

Use `code.writes` to match both writes and uncertainty. Use `code.read_only` to
match completely read GET, HEAD and OPTIONS requests. Each element of
`code.requests` has a `method`, `path` and `resolved` flag.

```cel
code.requests.exists(r, r.method == "DELETE")
```

```cel
code.requests.exists(r, r.path.startsWith("/zones/") && r.method != "GET")
```

Pair a path-specific rule with a lower-priority `code.writes` approval rule to
cover calls whose target is unknown. A dynamic segment appears as `{…}`; for
example a literal prefix followed by an account identifier might appear as
`PUT /accounts/{…}/workers/scripts/example`. Query parameters and fragments
are omitted. A literal GET, HEAD or OPTIONS with a response-derived segment
keeps its static prefix and remains a read. For example, after a GET to
`/accounts`, a GET to `/accounts/${id}/storage/kv/namespaces` is reported as
`GET /accounts/{…}/storage/kv/namespaces`. A PUT to that path remains a write.
The inspector follows ordinary operations on response data, including
`result.map(zone => zone.name)` and `result.map(zone => Boolean(zone.id))`.
It checks callback bodies and arguments for further calls. Shadowing a built-in
or calling an unknown function requires review under the reads preset.
The fetch profile has no trusted API origin. An absolute fetch URL
therefore requires review under the reads-and-writes preset, even for GET.
Use a root-relative path for a request to the injected API. When a tool has no inspection profile, conditions using `code`
match deny and approval rules and skip allow rules.

## What the reviewer sees

The approval and its chat message list the requests the inspector found. An
incomplete reading is labeled **could not be fully read**. The policy decision
audit includes the same methods and paths. Argument redaction and
reference-only storage also withhold the derived request list.

Inspection reads what the code says it will call. It resolves string constants,
templates and direct calls through supported clients. Indirect calls, dynamic
methods, unsupported syntax (including TypeScript annotations and Python), or a
size or processing limit produce an incomplete reading. Preloop does not run or
rewrite the snippet, predict provider-side effects, or enforce each request
inside the provider.
