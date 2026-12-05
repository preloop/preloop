# Browser integration tests

The shared Playwright configuration has an `e2e-ci` project. Its existing
`npm run test:e2e:ci` command requires a running backend and PostgreSQL; the
custom-agent journey additionally needs the fake upstream described in its spec.
The main CI workflow runs frontend unit tests and the CSP sweep, rather than
automatically starting the full browser integration stack.

## Local TOTP journey

`.github/workflows/totp-e2e.yml` runs the TOTP journey on relevant pull requests
(including stacked PRs), pushes to main, and manual dispatch. It starts isolated
PostgreSQL and NATS, migrates the database, builds the CLI, and runs:

```sh
PRELOOP_DISABLE_TELEMETRY=true npx playwright test --config playwright.totp.config.ts
```

For a local run, use a disposable PostgreSQL database and NATS instance. From the
repository root, create a clone-local venv and install the app with its dev extra.
Export `PYTHONPATH="$PWD/backend"`, `DATABASE_URL`, `NATS_URL`, a synthetic
`SECRET_KEY`, `TESTING=true`, `REGISTRATION_ENABLED=true`,
`PRELOOP_DISABLE_TELEMETRY=true`, `MODEL_PRICE_LIVE_LOOKUP_ENABLED=false`,
`WEBAUTHN_RP_ID=localhost` and `WEBAUTHN_ORIGIN=http://localhost:5173`.
Create a private temporary directory and export its absolute path as
`PRELOOP_E2E_DIR`. Create `outbox/` and `cli-home/` inside it and initialize `clock`
with a Unix timestamp rounded down to a 30-second boundary. Then run:

```sh
.venv/bin/python scripts/init_db.py --force
make -C cli build
PRELOOP_E2E_PYTHON="$PWD/.venv/bin/python" \
  .venv/bin/python -m tests.e2e_support.totp_server serve
# In another terminal with the same environment:
cd frontend
npm ci
npx playwright install chromium
PRELOOP_E2E_PYTHON="$(cd .. && pwd)/.venv/bin/python" \
  npx playwright test --config playwright.totp.config.ts
```

The configuration extends the existing browser harness and starts a local Vite
server with the instance's `/oauth` proxy for CLI sign-in. For unused local ports,
set `PRELOOP_E2E_FRONTEND_PORT`, `WEBAUTHN_ORIGIN`, `PRELOOP_E2E_API_URL` and
`VITE_API_PROXY_TARGET`, and pass the API port to `totp_server serve --port`.
Stop the server and dispose of this test stack afterward.

The standalone test server replaces the MFA and request-limiter clocks with a
file reader and SMTP delivery with a private outbox. The driver advances time explicitly and
generates proofs with the independent `pyotp` library, including guaranteed
invalid codes. It never waits for a TOTP rollover, an hour boundary, or a ten-minute
step-up window. JWT expiry still runs normally. There are no test control routes,
and production server code is unchanged. Test-only approval fixtures use CRUD;
email-link proofs and operator recovery use existing core helpers/scripts.

Coverage includes enrollment/QR/recovery display, actual console sign-out, both
password transports, wrong codes, replay, challenge and user lockouts, next-hour
recovery, one-time/replaced recovery codes, factor step-up, email/password reset,
real CLI OAuth, challenge token typing, API-key and approval-link exemptions,
member isolation, disable, operator reset, revocation, and audit event/privacy
assertions. WebAuthn uses Chromium's software authenticator; there are no live
model providers, external identity providers or edition policy plugins.

One narrowly scoped expected failure records a current defect: enabling
passkey-only sign-in after password plus OTP returns a token pair immediately
refused with `password_login_disabled`, despite the documented promise that the
current session stays signed in. Its setup remains ordinary assertions; only the
final current-session assertion is marked as an expected failure. A fix produces
an unexpected pass, prompting removal of the marker. D1 is documented in
[the test PR](https://github.com/preloop/preloop/pull/2343), with the originating
feature in [#2299](https://github.com/preloop/preloop/pull/2299). No issue was
opened under this test brief, and no product fix is included.

Screenshots mask secrets, QR images, recovery lists and proof inputs. Traces,
videos and automatic screenshots are disabled for these tests; CI uploads only
the explicitly masked PNG evidence, never the private outbox or CLI HOME.
Helper and startup failures report traceback locations and exception classes;
raw messages and bound parameters are omitted because they can contain proofs.

### Extension inventory

The isolated spec in `tests/extensions` is excluded from the shared e2e project
directories. `playwright.extensions.config.ts` runs the real CLI report path, PostgreSQL
inventory/approval endpoints, and the Lit extension table against loopback-only
servers. The rig supplies a synthetic identity and profile enumeration; it does
not test sign-in or operating-system user enumeration. The fixture plants a
secret in plugin metadata and the CLI asserts it is absent from output. Separate
collector tests inspect both offline and report serialization.

Create and migrate an isolated local database whose name contains
`extension_inventory`, then run from `frontend/`:

```sh
PRELOOP_DISABLE_TELEMETRY=true TZ=UTC \
DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/extension_inventory_test \
npx playwright test --config playwright.extensions.config.ts
```

The backend requires the clone-local `.venv` (or `PRELOOP_E2E_PYTHON`); Go and
Chromium must be installed. `PRELOOP_EXTENSION_API_PORT` and
`PRELOOP_EXTENSION_FRONTEND_PORT` override the default loopback ports. No real
agent credentials, provider calls or external services are used.

### Flow change proposal review

`.github/workflows/flow-review-e2e.yml` runs `tests/flow-review` when the review
endpoints, flow definition tools, runtime tokens or the proposals view change.
The config starts the real application and a Vite server. After startup the spec
seeds a synthetic account through CRUD: a reviewing flow, a target flow with one
recorded run, a running execution and the runtime token that
`create_flow_runtime_token` issues for it. The spec then calls
`propose_flow_change` over the streamable HTTP MCP endpoint with that token,
signs in with a password, reviews the diff and evidence at
`/console/flows/proposals`, accepts it, and confirms the applied revision through
the console and `list_flow_change_decisions`. No agent or model provider runs.

Create and migrate a local database whose name contains `flow_review`, start
NATS, then run from `frontend/`:

```sh
PRELOOP_DISABLE_TELEMETRY=true \
DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/flow_review_test \
NATS_URL=nats://127.0.0.1:4222 SECRET_KEY=synthetic-flow-review-key \
npx playwright test --config playwright.flow-review.config.ts
```

`PRELOOP_FLOW_REVIEW_API_PORT` and `PRELOOP_FLOW_REVIEW_FRONTEND_PORT` override
the default loopback ports.
