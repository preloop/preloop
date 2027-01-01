# Review the requests inside an execute tool

Some MCP servers expose a search tool and an execute tool. The agent sends the
execute tool a JavaScript snippet. Preloop can read that snippet before
dispatch and use the HTTP methods and paths it finds to decide the **whole tool
call**. Inspection is static. The upstream server executes the code. A decision
covers every request in the snippet, including branches that might never run.

## Add a rule

Choose **Inspect scripts on this tool** to decide each script separately.
It applies to one execute tool. Other tools keep their rules.

- **Classic** · In **Tools**, choose **Protect scripts** on the server or
  **Add a rule** on the execute tool.
- **New** · In **Rules**, choose **Write a rule** and select the execute
  tool in **Match**. Start a new rule without a caller or tool class.

Under **Script inspection presets**, expand **Example calls** to check
the outcomes. Choose **Add** to save. If an earlier rule matches every
call, review its action and choose **Remove and save** to replace it in
the same step. **Cancel** leaves the rules unchanged. Earlier conditional
rules still match first.

To review other tools at the same time, choose [**Review server preset**](external-mcp.md#let-reads-run-without-approval)
and select **Inspect scripts on this tool** beside the executor before
applying. Check the preview. If it says **Every script needs approval**,
even a GET will wait for approval.

| Preset | Decision |
| --- | --- |
| Inspect scripts on this tool | Allow a completely understood set of GET, HEAD and OPTIONS requests. Ask for approval otherwise. |
| Every call needs approval | Ask for approval on every invocation. |
| Deny deletes, approve other writes | Block a snippet with a recognized DELETE, require approval for other writes and allow reads. |

The first rule asks for approval for writes or unreadable scripts
(`code.writes`). The inspector accepts up to 262,144 characters, including
large string literals. It stops after 4,096 parsing and inspection steps,
64 requests or 250 ms of CPU time. Going over a limit requires review.
The second allows verified read-only scripts (`code.read_only`). Approval rules
use the tool's route or the account default. An approval needs a configured
route before the gateway can release the call.

The Cloudflare API MCP server's `execute` tool has a built-in profile for
`cloudflare.request({method, path})` and `fetch`. On other execute tools with a
required string argument named `code`, `script` or `source`, adding a preset
enables the generic JavaScript `fetch` profile. A policy-as-code tool definition
can enable it with `custom_config: {code_inspection: fetch}`.

## Test as a caller

1. [Connect the upstream MCP server](external-mcp.md) and scan its tools.
   In the new console, choose **Protect** beside the executor after scanning.
   For an existing server, open its execute tool under **Tools**. Give the
   agent the Preloop endpoint and remove any direct connection to the provider.
   Set rules for search separately.
2. Choose a preset, check its position against earlier rules and save. Use
   **Every call needs approval** or deny access if Preloop cannot inspect
   the provider's request format. An unrecognized script can still run if
   your saved policy allows it.
3. As an administrator, open **Tools**, select the server and expand its
   executor. Above the saved rules, open **Test as a caller**. Select the agent,
   member, client or key that will use the tool. Choose **Read + write** or
   paste a script without secrets, then select **Test saved rules**.
   Unsaved edits are excluded. The preview sends the source to Preloop for
   evaluation without executing it, contacting the provider or opening an approval.
4. Compare **Policy decision** with **Overall result**. An access rule can
   allow a script even when Preloop cannot verify the server’s shared sign-in.
   In that case, choose **Review connection in Tools** to open the server in
   another tab, or ask your administrator to check the connection.
5. Check the matched rule, tool sets and configured provider identity. The
   provider may still reject a credential or request at runtime. Data policies
   can hide request details. Try **Unknown method** and verify that the
   decision is as restrictive as you intended. If inspection stops early,
   expand **Inspection details** under **Detected in source** for the first
   reason and a line number when available. Check that line even if every
   listed request is a GET.

Here the saved policy requires approval for the entire script. Preloop
cannot confirm the shared sign-in, so the overall result remains uncertain.

![Saved policy decision and connection check](../../assets/screenshots/guide/code-call-connection.png)

[View the same preview on mobile](../../assets/screenshots/guide/code-call-connection-mobile.png)

In this example, a GET and a PUT share one approval. The GET also waits.
Preloop can only govern traffic routed through it.

![Example saved policy holding both requests for approval for the Release agent](../../assets/screenshots/guide/code-call-preview.png)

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
The inspector follows ordinary operations on response data. This example
can run under **Inspect scripts on this tool**. It lists zones, defaults
to an empty list and builds a local result object.

```javascript
async () => {
  const plans = {};
  try {
    const r = await cloudflare.request({ method: "GET", path: "/zones" });
    for (const zone of r.result ?? []) {
      plans[zone.name] = zone.plan?.name;
    }
    return plans;
  } catch (error) {
    return String(error).slice(0, 300);
  }
}
```

A local object or array created with `const` can collect results using
property names, response fields or array indices. The inspector follows
`|| []`, `?? []`, common string and array methods such as `trim`, `filter`
and `map`, and conversions with `String`, `Number`, `Boolean` and
`JSON.stringify`. It checks callback bodies and arguments for additional
calls. For `fetch`, it also follows `response.json()` and `response.text()`.

A local helper can take a path and an optional query object. Each call
appears separately, even if several calls use the same path.

```javascript
async () => {
  const list = (path, query) => cloudflare.request({ method: "GET", path, query });
  await list("/projects/" + projectId + "/jobs");
  return list("/jobs", { limit: 10 });
}
```

The first call appears as `GET /projects/{…}/jobs`. An unknown method or a
wholly unknown path still requires review. The inspector follows calls in
`let` initializers and assignments without relying on a mutable value to
determine a method or path. It also checks calls inside `FormData.append`
and `new Blob(...)` when building an upload. A PUT upload and a
`POST /graphql` both count as writes, even for a GraphQL query document.

An external value can supply query data or part of the body of a known
write. An unknown header or a header that can override the HTTP method
requires review, even when the code says GET.

Keep request options in a separate, unchanged literal. Changing options
through an alias, using a computed call, passing results to an unknown
function or shadowing a built-in requires review. The inspector also holds
indirect writes, prototype access, getters, setters, proxies and custom
conversion hooks. If it cannot establish where an object or key came from,
it asks for review under **Inspect scripts on this tool**.

The fetch profile has no trusted API origin. An absolute fetch URL
therefore requires review under **Inspect scripts on this tool**, even for GET.
Use a root-relative path for a request to the injected API. When a tool has no inspection profile, conditions using `code`
match deny and approval rules and skip allow rules.

## What the reviewer sees

The approval and its chat message list the requests the inspector found.
If the list may be incomplete, you’ll see this warning after it.

> Preloop could not work out every request in this code, so read it before approving.

Expand **Inspection details** in the console for the technical reason and
line number, when available. Line numbers start at one in the submitted
script. The reason omits variable names and argument values. The policy
decision audit includes the methods, paths and reason. Argument redaction
and reference-only storage also withhold the derived request list and reason.

Inspection reads what the code says it will call. It resolves string constants,
templates and direct calls through supported clients. Indirect calls, dynamic
methods, unsupported syntax (including TypeScript annotations and Python), or a
size or processing limit produce an incomplete reading. Preloop does not run or
rewrite the snippet, predict provider-side effects, or enforce each request
inside the provider.
