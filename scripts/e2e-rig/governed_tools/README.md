# Governed tools acceptance tests

From the repository root, run the following command on a disposable checkout.

```sh
scripts/e2e-rig/governed_tools/run.sh
```

Install the [native development dependencies](../../../docs/native-dev.md)
first, including the editable dev package in `.venv` and `npm ci` in
`frontend`. Install the browser with
`PRELOOP_DISABLE_TELEMETRY=true .venv/bin/playwright install chromium`.
The launcher also needs Bash, curl, OpenSSL with `-addext`, and Docker
Compose 2.24.4 or newer. Leave loopback ports 15439, 18439 and 19371 free.
Use a clean shell without provider credentials or a deployment environment file.

The launcher builds the local runtime image, starts a separate Compose project
with PostgreSQL, NATS, the chat worker and a TLS chat fake, then runs the
native database initializer, API and Vite console. Set `JOURNEY_IMAGE` to an
existing compatible Preloop runtime image to reuse installed dependencies.
The worker imports the current checkout's backend. The fake uses the delivery
and signed callback protocol in `backend/tests/services/test_slack_interactivity.py`.
Only the disposable network has the provider alias. The worker trusts the
temporary test certificate. No host DNS or trust store changes are needed.

Each test registers a fresh account. The tests use personal API keys,
Streamable HTTP MCP clients, real browser redirects and the REST audit log.
The four upstreams record calls and identify synthetic credentials in memory.
They never evaluate submitted JavaScript. The restart test omits built-ins and checks that only the original caller
can poll its held requests. The strict set case uses a local inspection profile
and verifies that uncertain code never enters the approval queue.

For acceptance on a build that should have all features, use
`JOURNEY_STRICT=1 scripts/e2e-rig/governed_tools/run.sh`. Missing feature
routes and catalog support then fail the selected cases. The default allows
feature skips so the suite can also run on earlier builds. A teardown failure
returns a nonzero exit code even if the tests passed.

Run serially. Pass pytest options such as `-k restart` to select cases.
The launcher prints the directory containing console screenshots and JSON
records of calls and audit events. Set `JOURNEY_EVIDENCE` to an absolute path
outside the checkout to choose it. Keep these records private. The launcher
removes its temporary services and database on exit.

## Other test environments

Setting `JOURNEY_URL` skips local stack creation and cleanup. External runs
require `JOURNEY_RESTART`, `JOURNEY_CHAT` and `JOURNEY_CHAT_CA`. The launcher
checks all three before contacting the deployment. Use only a
disposable test deployment with registration open, sufficient signup quota,
telemetry disabled, no real provider credentials and an isolated chat worker.
It retains test accounts and rules. The console must proxy `/api`, and
`PRELOOP_URL` on the instance must match the browser origin.

| Variable | Purpose |
| --- | --- |
| `JOURNEY_URL` | Console origin, also the default API and MCP origin |
| `JOURNEY_API` | Separate API origin if needed |
| `JOURNEY_FAKE` | Origin routing to the test process from both the browser and API, default `http://127.0.0.1:19371` |
| `JOURNEY_BIND`, `JOURNEY_PORT` | Local fake listener, default loopback and the fake URL port or 19371 |
| `JOURNEY_RESTART` | Executable that restarts only the test API and waits for health |
| `JOURNEY_CHAT`, `JOURNEY_CHAT_CA` | HTTPS origin of the isolated chat fake and path to its test CA certificate |

Route the worker's Slack HTTPS traffic to `chat_fake:app` as in the launcher.
Keep its card endpoint private. For loopback OAuth, allow only the fake
address in the test API's `MCP_OAUTH_ALLOWED_CIDRS`. Use a private test
network for forwarded ports.

Older builds skip scenarios missing the tool-set callers route, the
upstream connections route or the catalog's `endpoint_options` field shipped
with the long-argument editor and URL variants. Missing infrastructure and
authentication errors fail the run. This suite is manual and has no CI or
deployment gate.
