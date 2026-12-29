# MCP Code Mode worker

The standard Linux API and flow-worker images include the runtime. Each
`execute` starts a fresh QuickJS process inside the existing container and
reaps it when the invocation ends. No extra service, Docker socket, Kubernetes
Job, privileged pod or public port is needed. Native MCP remains the default
presentation. Clients select `/mcp/v1/code` for `search` and `execute`.

## Deployment

| Install | Default | Disable |
| --- | --- | --- |
| Helm | `mcpCode.runtime: local` | `--set-string mcpCode.runtime=off` |
| Compose | `PRELOOP_CODE_RUNTIME=local` | Set `PRELOOP_CODE_RUNTIME=off` in `.env` and recreate services |
| Other | `local` when unset | Export `PRELOOP_CODE_RUNTIME=off` on API, scheduler and workers |

Install migrations and roll all replicas with matching settings. The switch
stops new execution on updated processes. Drain active invocations before
upgrading. A failed runtime probe disables Code Mode without affecting native
MCP. There is no fallback to another engine. To verify the runtime inside each
API and flow-worker image as its service user, run

```sh
python -c 'from preloop.services.mcp_code_worker import worker_available; raise SystemExit(int(not worker_available()))'
```

Read access starts **off** for every account, including built-ins. With
neither `PRELOOP_CODE_READS` nor `PRELOOP_CODE_WRITES` set, the account's
[read selection](#enable-reviewed-reads) applies. Setting either variable
replaces that selection on **all accounts** and locks the editor. An empty
JSON object grants nothing for that map. Unsetting both restores saved
selections. The runtime switch takes precedence over both mechanisms.
Reviewed writes and saved flows require separate activation.

## Local isolation

Linux x86-64 and arm64 require the pinned quickjs-ng package, libseccomp2
and permission to install a stricter syscall filter. Root processes must be
able to drop to UID and GID 65534. A non-root container needs no added
capabilities. The child starts with isolated Python, an empty environment
and private pipes. It receives no credentials from the parent. The gateway
owns tenant identity, authorization, deadlines and upstream dispatch.
Client-side per-tool prompts cannot inspect the individual calls.

Before reading guest data the child limits CPU, address space and core
dumps, sets no-new-privileges and installs a default-kill syscall filter.
Only input from stdin, output to stdout, restricted memory operations, time
and exit are permitted. QuickJS exposes no host callbacks. The process shares
its container's kernel and resource budget. Size each replica for concurrent
children plus normal application load. Do not rely on a separate container
memory limit for each local script. Test custom images and pod security
profiles with the probe before rollout.

## Alternative Docker engine

For an existing isolated Docker installation set `PRELOOP_CODE_RUNTIME=docker`.
This requires a custom image with the CLI or a prepared host.

Use a dedicated host or VM with a current Linux Docker Engine, a local Docker
CLI context, seccomp and enforced cgroup CPU, memory, swap and PID controls.
The health probe admits Linux arm64 and x86-64 daemons. Local validation used
arm64. Prefer rootless Docker with delegated cgroups. Docker access is
privileged. Never expose the daemon socket to scripts or mount a shared
production Docker socket into an API container. Leave Code Mode disabled
where the gateway cannot safely launch disposable containers.

Provision the pinned Node 24 Bookworm multi-platform image before enabling
the presentation. The launcher always uses `--pull=never`. From the project
root with the virtual environment active, verify the worker as the gateway
service account.

```sh
docker pull node@sha256:94e2ee3f505eff24c7ce2b866a6df9285f9652c42c9beefd1070ec3effc13e1f
export PRELOOP_DISABLE_TELEMETRY=true PYTHONPATH=$PWD/backend
python -c 'from preloop.services.mcp_code_worker import worker_available; raise SystemExit(int(not worker_available()))'
PRELOOP_TEST_MCP_WORKER=1 pytest -q backend/tests/services/test_mcp_code_worker.py
```

The probe launches a synthetic script with the same image and restrictions.
Its status is cached for 30 seconds per gateway process. Missing assets,
unsupported daemon settings or startup failures deny execution. There is no
in-process fallback. Native MCP needs no Docker access. Monitor worker errors
and check for abandoned containers with `docker ps --filter name=preloop-code-`
after daemon outages. Container removal is best effort when Docker is down.

The Node permission model denies filesystem access, child processes, worker
threads and native add-ons by default. A fresh VM context has no host
callbacks, process, imports, network client or environment. Dynamic string
and WebAssembly compilation are disabled. Node VM contexts alone offer no
security boundary. Docker runs an unprivileged UID with no capabilities,
no new privileges, a read-only root, no host mounts, no network, no shared
IPC and an explicit syscall allowlist. The filter permits thread creation
and denies sockets and process forks. Docker logging and core dumps are
disabled. The container shares the Docker host kernel. Keep the kernel,
Docker and Node patched. For Node updates, review the new image digest,
update the launcher and provisioning command together, and run the real
container suite on each target architecture before rollout.

A single cold no-op invocation on Linux arm64 with the image present took
828 ms from Docker CLI launch through exit. Node 24.24.0 reported 43,184 KiB
peak RSS via `process.resourceUsage().maxRSS`. This excludes the separate
health probe and daemon memory. Benchmark on the deployment host before
choosing capacity.

## Protocol and limits

Search first with `{"query":"builds"}`. Use the returned tool ID and its
input schema. For example, if the tool takes no arguments and returns a
structured object with an `items` array, these sources return the same count.

```js
async (tools) => (await tools.call("ID", {})).items.length
```

```js
const builds = await tools.call("ID", {})
return builds.items.length
```

An expression or an immediately invoked function also works. Statements
can end in an expression whose value is returned automatically. Use an
explicit async function for syntax the bounded parser cannot classify.
A single text reply is a string. Multiple content blocks are an array.
Aggregate inside the script to keep the returned JSON small. Check the
receipt before retrying a failed script, since earlier calls may have run.

The gateway hashes the exact function sent to the worker. Saving a flow
applies the same normalization to the submitted source and checks that
digest. The review shows the resulting function.

Standard input and output carry newline-delimited UTF-8 JSON. Version 1
uses a new random 128-bit handle for every turn on invocation-private pipes.
The gateway sends source and inputs, then a value after each broker turn.
Each frame carries the version, handle and remaining width. Worker replies
echo the version and handle with `{type:"call", id, args}`,
`{type:"batch", calls:[{id, args}, ...]}`, `{type:"done", value}` or
`{type:"error"}`. Batch replies carry `batch: true` and an ordered array of
values. The frame bounds apply to the entire batch in each direction.
Handles correlate messages only. The broker must reauthorise each call.
A malformed frame, wrong handle, broker exception or worker death terminates
the invocation. Cancelling the gateway task cancels the awaited broker and
reaps the worker. The broker never replays a failed batch.

Defaults are hard ceilings. Admission rejects excess work immediately.

| Resource | Limit |
| --- | --- |
| Active runs per gateway process | 2 per tenant, 8 total |
| Source | 16 KiB UTF-8 |
| Worker frame including arguments or final result | 64 KiB |
| Gateway frame including broker result | 256 KiB |
| Read calls | 80 per script, up to 4 at once, serial under an explicit transfer policy |
| Read wall clock | 45 seconds including worker startup and broker waits, after health check |
| CPU | 3 seconds soft and 4 seconds hard per process |
| Memory | Local worker has 32 MiB QuickJS heap and 128 MiB address space. Docker has 32 MiB V8 old space and 128 MiB container memory |
| Docker tasks and open files | 20 tasks, 64 descriptors per process |

Use `Promise.all` for independent reads. Sequential awaits stay sequential.
For example, after replacing `ID` with a search result that accepts a numeric
`id` and returns a structured record, count open items inside the script.

```js
async tools => {
  const rows = await Promise.all([1, 2, 3, 4].map(id => tools.call("ID", {id})));
  return rows.filter(row => row.status === "open").length;
}
```

The gateway reserves each child in order and rechecks the caller, route,
tool set, assignments, credentials and policy. A read that needs approval
or fails a rule stops the script. Already dispatched siblings may finish.
The worker receives no partial batch on failure. Each child has its own
receipt. Reviewed modes retain 32 serial calls and 100 seconds. A saved
read flow pinned to earlier limits needs a new reviewed version before use.

A local synthetic test made 400 reads across five 80-call scripts on Linux
QuickJS. With 100 to 400 ms upstream latency the same aggregate took 135.79 s
serially, 84.17 s at width two and 52.75 s at width four. Four was the
fastest width tested. The longest serial block took 29.69 s. A 45 s deadline
allows about 50% headroom for slower reads and startup. With 16 calls the
same work needs at least 25 scripts, and 15 s would cut off each serial
80-call block. Results depend on upstream latency and gateway load.

Hard CPU kills can produce the same generic worker failure as an OOM kill.
A broker must honour asyncio cancellation. Cleanup and the health check may
add latency. Across replicas, capacity scales with gateway process count.
Use a single gateway process per tenant or enforce aggregate admission at
the deployment boundary if a fleet-wide cap is required.

## Enable reviewed reads

A person with **Manage tools** can open **Tools > More > Code Mode reads**
or **Tools > Code Mode reads** in Classic. Select only independently verified
reads and save. **Clear all** and save to turn account reads off. Changes
are audited. Reload after a conflicting edit.

The choices include the built-in `get_issue` and `get_pull_request` plus
active, unshadowed tools from the account's own HTTP or SSE MCP servers.
External tools must advertise `readOnlyHint: true`, have a recognizable
read operation and have no destructive hint or conflicting write verb.
Unclassified tools and writes are excluded. Review each server yourself.
An annotation is a claim by the upstream. A script can pass results to
other selected tools and to the model. The selection grants no new caller
permissions. A changed schema or server grant revision requires reviewing
the selection again. Save to remove unavailable choices permanently. An exact
match can become eligible again until then. The gateway also checks the
live schema and read hints before sending the call.

For an operator-managed list, set `PRELOOP_CODE_READS` on all gateways
and workers and restart. The JSON maps each account UUID to server UUIDs
and exact upstream operation names. The reserved server `builtin` supports
`get_issue` and `get_pull_request`. For example, using synthetic IDs,

```json
{
  "550e8400-e29b-41d4-a716-446655440000": {
    "builtin": ["get_issue"],
    "550e8400-e29b-41d4-a716-446655440001": ["list_builds"]
  }
}
```

Include only independently reviewed, non-interactive reads whose results may
flow freely to every other listed route and the model. Never include generic
execution, payment, nested orchestration or sensitive reads. Reassess the
list on integration changes.
Choose Code Mode in connection setup or append `/code` to the native set
URL. See the [v1 protocol](architecture/mcp.md#mcp-presentation-contract-v1).

Use the account kill switch to stop new dispatch immediately. To retire the
runtime across all accounts, set `PRELOOP_CODE_RUNTIME=off` on every API,
scheduler and worker replica using the [deployment settings](#deployment).
Roll or recreate the services, verify each replica has the value `off`, then
reconnect clients to their native or discovery URLs. Unsetting the variable
restores the local runtime.

To follow a running request, send a fresh UUIDv4 as `request_id`. Open
`/console/code-executions/{execution_id}` as the originating user. The
authenticated status and cancellation endpoints are available even after
the worker is disabled. Cancellation stops new claims. Already claimed calls
may complete. The timeline stores a digest and ordered operation metadata for
30 days. Read receipts omit source, arguments and results. Individual
tool audits still follow the installation's ordinary retention and redaction
policy. See [measurements and limitations](mcp-presentation-benchmark.md).

## Connect a client

In Claude Code, substitute your gateway URL and register the HTTP endpoint.
Use `/mcp` to authenticate and confirm that `search` and `execute` appear.
Reconnect after changing eligibility. For a tool set, use
`/mcp/v1/sets/<slug>/code`. A scoped key needs both `mcp:read` and
`mcp:write` for dispatch. Store credentials in the client's secret store.

```sh
claude mcp add --transport http preloop https://example.com/mcp/v1/code
```

[Capy's public MCP documentation](https://docs.capy.ai/integrations/mcp)
describes Streamable HTTP, OAuth sign-in and an `Authorization` header
with `Bearer <token>` for API keys. Use the same URL with a personal
connection or per-member sign-in to preserve caller identity. This is a
transport compatibility assessment. We have not tested a live session there.

## Enable reviewed changes

Writes are disabled by default. A write-only tenant can omit the read map. Start with a test tenant. Configure
`PRELOOP_CODE_WRITES` as a JSON map of account to server to upstream
operation to required version field. For example,

```json
{
  "550e8400-e29b-41d4-a716-446655440000": {
    "550e8400-e29b-41d4-a716-446655440001": {"close_issue": "version"}
  }
}
```

Only allow operations that atomically reject stale versions, declare the
version field, accept non-secret JSON arguments and can be reviewed from
the exact proposed arguments. The gateway cannot verify the server's
implementation. Never configure a write as a read. Exclude general-purpose
executors, payments and tools needing a second approval route. Existing
policy remains authoritative. By default each mutation workflow is confined to one upstream.
Use an explicit [transfer policy](mcp-code-policy.md) for cross-server
changes and per-execution byte or call limits. Use an agent API key or OAuth client with a human owner.

1. Generate a fresh canonical UUIDv4 as `request_id`. Keep it for recovery.
   Open the console execution URL with this ID. Send `execute` with that ID,
   the source and an explicit mode. Reads remain the default.
2. In `plan` mode, call `await tools.propose(id, args)` for each concrete
   change. Proposals return no tool result. Return a JSON value from the
   function. The worker exits before the signed-in owner can approve the
   ordered plan. The gateway preflights all rows, then rechecks each at apply.
3. For dependent writes choose `interactive`. Each `await tools.call(id, args)`
   for a write pauses until the owner decides. Only an approved operation
   can supply the next result. The console sends the current digest and
   decision to `POST /api/v1/mcp/executions/{execution_id}/decision`.
4. Each decision has up to 60 seconds. Once approved, revalidation and
   dispatch can use the remaining workflow time. The whole workflow has 100 seconds
   and 32 operations including reads. The worker slot stays reserved during
   review. Disconnecting does not signal cancellation. Cancel explicitly.
   Process loss ends the live continuation. Poll status to reconcile it.
5. A refreshed OAuth token for the same owner and client can retrieve or
   cancel a receipt. Live calls still verify the original credential.
   The same request ID and inputs return a receipt. Conflicting requests
   fail. Never retry an unknown write with a different ID. Inspect the
   destination and reconcile the affected rows using their correlation IDs.
   Earlier effects can remain after a denial, cancellation or failure.
   There is no distributed rollback.

The receipt store seals concrete review arguments using the deployment's
existing encryption configuration. It retains a reservation for retired
mutation IDs after stripping review content. Keep the encryption key stable
across replicas. Set the runtime to `off` to retire the feature. Removing both route variables restores the default reads.

## Deployment and audit limitations

If caller reauthentication fails before a child claim, the execution ends
with a denial. The timeline retains earlier claims and adds no child for
that attempt because the gateway could not establish a trusted tool identity.
Mandatory sensitive data checks, identity metadata and policy denial
notifications still apply. Receipt filtering cannot hide timing or effects
observable outside the gateway.

## Save a reviewed flow

This optional feature needs the Code Mode worker on every flow runner.
Migrate through `20270313_mcp_code_flows`, configure stable encryption keys,
and set `PRELOOP_CODE_FLOWS=1` on API, scheduler and workers along with the
same allowlists and transfer policy. Enable it first on a test account.
Removing the flag prevents further admissions and dispatch on updated
processes. Disable active versions before taking the feature offline.

1. Write a script with defaults for the second argument. For example,
   replace the placeholder with the ID from search and run this as a read.

   ```js
   async (tools, inputs) => {
     const issue = inputs.issue ?? 1
     return await tools.call("REPLACE_WITH_TOOL_ID", {issue})
   }
   ```

2. On the completed execution page choose **Save as flow**. Supply the
   exact original script. The execution retained only a digest. The owner
   can set scalar JSON inputs such as `{"issue":17}` up to 8 KiB. Use strings
   for large identifiers. Keep credentials out of names, code and inputs.
   Pattern checks cannot identify every secret. The ordinary flow name,
   operation names and schedule are visible to other authorized viewers.
3. Review the saved source, inputs, trigger, tools and limits on
   `/console/code-flows/{flow_id}`. Preview never runs the script. Activation
   applies to that version and revision. Manual starts require the owner.
   A queued schedule tick for an earlier revision is discarded. Changing
   inputs or restoring a version creates a new disabled draft. Disable stops
   future calls. Already dispatched changes may still complete.
4. Follow the execution link to the owner timeline. Every write needs a
   fresh decision **in the console**. There is no separate notification
   for these holds. Budget 60 seconds per decision and 100 seconds total.
   An unanswered hold expires. Schedule writes only with an operator present.
5. The flow delivers a receipt only. Returned data is discarded, including
   for read-only reports. For protected receipts, runner success means delivery
   completed. The underlying operation outcome is withheld. Check the owner
   timeline and reconcile the destination before any retry.

The encrypted version binds the source, owner, mode, observed tool IDs,
names, schemas, effects, servers and limits. It contains no grants or prior
decisions. A fresh, short-lived execution key is revoked after each run.
The gateway checks the active revision, owner access and current tool bindings
again at dispatch. A different script or changed tool binding needs another
successful execution and explicit promotion. The runner uses no model.
