# Preloop Testing Strategy

This document outlines the testing strategy for the Preloop application, covering unit, integration, and production smoke tests.

## Unit Tests

Unit tests are designed to test individual components in isolation. They are written using `pytest` for the backend and Web Test Runner for the frontend.

### Coverage

The GitHub Actions **CI** job reports combined backend unit-test coverage.
It enforces a 60% minimum on whole-suite backend runs. Selective backend runs
report coverage without applying that minimum.

### Running Tests

```bash
# Backend (requires DATABASE_URL and PostgreSQL)
export DATABASE_URL="postgresql://postgres:postgres@localhost:5432/preloop"
pytest -m "not integration" -v

# With coverage
pytest -m "not integration" --cov=preloop --cov-report=term-missing --cov-report=html

# Quick unit tests (no database; use mocks)
pytest backend/tests/utils backend/tests/schemas backend/tests/models/test_db_session.py backend/tests/test_tokens_util.py -v

# Frontend
cd frontend && npm run test
```

### Patching session getters

A module with `from preloop.models.db.session import get_session_factory` at the
top copies the function when it is first imported. `backend/tests/conftest.py`
imports all such modules before the first test, so a patched getter cannot stay
in one of them after its test ends. Patch the getter where the code under test
looks it up: the module's own name for a top-level import, or
`preloop.models.db.session` for an import inside a function.

### Preloop agent release fixture

Run the complete fixture on every release candidate and after changing a
model adapter, policy evaluator, tool or renderer. Use an isolated, migrated
local PostgreSQL database with system roles. The tests supply synthetic
memberships and fake transports. A skipped case, a missing suite or a failed
assertion leaves release verification incomplete. The
`agent_release_fixture` plugin maps each required case of the release test
to the tests that prove it and fails the run if any mapped test is missing,
deselected, skipped or failed.

The browser half runs under Web Test Runner and, for the console forms, under
Playwright. Both fail on any failed test.
The manifest test checks before it that each required browser case named in
`BROWSER_REQUIRED` exists by exact title and that no suite skips or focuses a
test. Pytest cannot see the browser results, so run all three commands and
treat the fixture as passed only when each exits 0. The seed uses synthetic
personas: an owner, an approver and a member with read access only, with
roles enforced, plus a second account. A green run is local evidence only. It
does not show that a deployment, adapter or forge is installed or live.

```bash
export PRELOOP_DISABLE_TELEMETRY=true
export MODEL_PRICE_LIVE_LOOKUP_ENABLED=false LITELLM_LOCAL_MODEL_COST_MAP=true
PYTHONPATH="$PWD/backend" .venv/bin/pytest -q \
  -p tests.services.agent_release_fixture \
  backend/tests/services/test_agent_release_manifest.py \
  backend/tests/services/test_agent_injection.py \
  backend/tests/services/test_agent_panel.py \
  backend/tests/services/test_action_plans.py \
  backend/tests/services/test_plan_workflows.py \
  backend/tests/services/test_contribution.py \
  backend/tests/services/test_agent_acting.py \
  backend/tests/services/test_operation_classes.py \
  backend/tests/services/test_agent_guiding.py \
  backend/tests/services/test_capabilities.py \
  backend/tests/services/test_contribution_text.py \
  backend/tests/services/test_agent_read_sweep.py \
  backend/tests/services/test_contribution_publishing.py \
  backend/tests/services/test_contribution_boundaries.py
(cd frontend && ./node_modules/.bin/web-test-runner \
  src/views/authed/agent-injection.test.ts \
  src/components/preloop-agent-panel.test.ts \
  src/components/agent-plan.test.ts \
  src/components/contribution-confirm.test.ts \
  src/components/agent-fill.test.ts \
  src/components/agent-guide.test.ts)
# Opens every form the agent may send a person to, in the production build.
(cd frontend && npm run test:csp -- tests/csp/agent-guides.spec.ts)
```

The publishing tests script GitHub's answers and use a fake runner. No test
calls GitHub, opens an issue or a pull request, or starts a model.

### Publishing contributions as the person

A person can send an issue or a pull request to the public repository from a
conversation with the Preloop agent. The agent only prepares a private
proposal. A person reviews the exact text, and for a pull request the exact
change, and presses the last button.

Publishing is off until both switches are on:

| Setting | Who sets it | Default |
| --- | --- | --- |
| `PRELOOP_AGENT_PUBLISH=true` | The operator of the installation | Off |
| **Publish to Preloop as me** in the agent's settings | An administrator of the account | Off |

With either switch off, an issue opens GitHub's own new-issue form with the
approved text, and a pull request cannot be started.

The server publishes through the Preloop Contributions GitHub App with the
person's own authorisation. These settings rarely need to change:

| Setting | Meaning | Default |
| --- | --- | --- |
| `PRELOOP_CONTRIBUTIONS_REPOSITORY` | The repository issues and pull requests go to | `preloop/preloop` |
| `PRELOOP_CONTRIBUTIONS_CLIENT_ID` | The app's public client id | Preloop Contributions |
| `PRELOOP_CONTRIBUTIONS_APP_ID` | The app's numeric id | Preloop Contributions |
| `PRELOOP_CONTRIBUTIONS_APP_SLUG` | The app's name in its install link | `preloop-contributions` |
| `PRELOOP_CONTRIBUTIONS_RUN_USD` | The most one run may cost | `2.00` |
| `PRELOOP_CONTRIBUTIONS_READ_TOKEN` | A read-only GitHub token for public data, used only to read what was published | None |

The server holds no secret of the app. In the review the person names the
GitHub account they publish under, and at the last confirmation they enter a
short code on GitHub. The server receives a token for that person, uses it for
that one publication and drops it when the request ends. Nothing is written
unless GitHub names the account the person approved. Publishing under another
account than the last time has to be confirmed in the review. Only the pending
code is stored, for at most 15 minutes, encrypted with the server's key and
with a key that only the tab that approved holds, so only that tab can go on.
No refresh token is kept and the sign-in token is never used.

Afterwards the server reads the public state of what was published, less often
as it ages: every 5 minutes in the first hour, every 15 minutes in the first
day, hourly in the first week and every 6 hours after that. All open items of
one repository are read with one list request, and a pull request is read on
its own only when the list shows that it changed. Without
`PRELOOP_CONTRIBUTIONS_READ_TOKEN` these reads are anonymous and count against
GitHub's limit for the server's address. Set a fine-grained token with no
repository permissions (public repositories, read-only) when that limit is
shared. The token is never used to publish.

Requests to GitHub for publishing and for these reads do not use proxy or
certificate settings from the environment (`HTTPS_PROXY`, `SSL_CERT_FILE` and
the like). The server needs a direct route to `github.com` and
`api.github.com` to publish from here. Without one, people still post issues
on GitHub's own form.

To try the whole path without touching the public repository, point a test
installation at a scratch repository:

1. Create a public scratch repository and install the app on it. With another
   app, also set the client id, app id and slug.
2. Set `PRELOOP_AGENT_PUBLISH=true` and
   `PRELOOP_CONTRIBUTIONS_REPOSITORY=<owner>/<scratch>` and restart.
3. Turn on **Publish to Preloop as me** in the agent's settings.
4. Sign in to GitHub as an account without rights on the scratch repository.
   For a pull request, fork the scratch repository and install the app on the
   fork. The console names both steps when they are missing.

Limits per person: one open pull request, two runs a day, three published
issues a week and twenty drafts a day. Each is quoted on the review and
refuses the confirmation, or the draft.

### Contribution host contract

The stock API publishes an issue without any host code. A pull request needs
a runner, which the stock API does not have: without one the review says so
and nothing starts. An embedding host passes a server-side `Adapters` instance
from
[contribution_adapters.py](backend/preloop/services/contribution_adapters.py)
to `create_app(contributions=...)`, or a plugin offers it as the service
`contribution_adapters`. The old funding and receipt key attributes alone
confer no authority. The console choice, human session, account eligibility,
ownership, both switches, the limits and both approvals still apply.

| Host interface | Required evidence or behavior |
| --- | --- |
| `funding(user, model_id)` | Local policy only. Return `Resources` with the runner, where it runs, who pays, the ceiling and whether it fits what the payer has left. Never contact a runner to price a draft. |
| `Resources.reserve` and `settle` | Hold the ceiling before a run starts and return `False` to refuse it. End the hold with the measured cost. Only a proven refusal before the start releases it uncharged. |
| Runner | `start(request, ceiling=, egress=)` and `lookup(key)`. It receives the approved title and text, the repository and the commit to start from, and nothing else. It runs in a public checkout of that commit with no account data, no Preloop tool, no credential and no host beyond `egress`. It returns whole files and an `Isolation` statement of what the run could reach. A runner with a way to publish is refused. A private implementation needs a separate issue review. |
| `forge(request, facts)` | Optional. Without it the state of a publication is read from GitHub's public data, with no token. A host reader returns a monotonic snapshot of the actual text, number, fork, branch and head, `mismatch` when what is public is not what was approved, or `None`. |
| `release(change, merge_sha)` | Read a verified inclusion index for that exact repository, change and commit. Supply the applicable release version, timestamp, immutable artifact SHA-256 and capability. A tag, title match, CLI manifest or image signature alone cannot establish inclusion. |
| `running(account_id)` | Read the actual serving build, hosting mode, version, artifact digest and rollback state. Advance the deployment generation on replacement or rollback. Self-hosted verification also checks the running server version. |
| `access(account_id, user_id, capability)` | Read effective access for that membership on the same artifact and deployment generation. Global feature declarations alone cannot establish access. |

The server checks every result of a run before the person sees it: the
statement of isolation, the paths, the size, and the added lines for secrets,
private paths and account data. Workflow files, dependency manifests,
migrations and repository settings are refused. A change that fails any check
is never offered for the second approval.

The observation readers must be bounded, local and read-only. They run
under the journal lock. Keep the operation mapping private. Return `None` for
missing evidence and use timezone-aware observation times. Running and access
proof expire after five minutes. A release must follow the verified merge.
A rollback changes the running build observation and preserves release history.

The existing API execution monitor walks 32 confirmed requests per tick with
a primary-key cursor. Each replica can revisit a row. Row locks, source
ordering and stable notice timestamps make repeats safe. The monitor cannot
start a run, ask for a token or publish. It reads the state of what is public
and discards a prepared change nobody approved within 24 hours.
**Check submission** can look up an admitted run by key. An uncertain
publication waits for its read-back and is never sent again. Legacy
signal-only records stay unconfirmed until verified.

The existing receipt route accepts a refresh signal only with
a separate installation key of at least 32 bytes. Its signature is the hex
HMAC-SHA256 of `b"contribution.v1\0" + delivery.model_dump_json().encode()`.
The payload cannot attest merge, deployment, installation or access.

Run the fixture with network access denied except to the isolated database.
It exercises synthetic authority, byte drift in text and files, both
approvals, the token's life, read-back, timeouts, replay, membership loss,
release inclusion and rollback. It cannot certify a runner's isolation, what
GitHub does with a real token, release provenance, tenant rollout or external
notification delivery. The host must independently verify these.

### CLI Hook Latency

The CLI suite measures the pre-tool-use hook's p95 with a single-file pin and,
on platforms with change timestamps, a memoized 500-file pin. Enforce the
50 ms limit on a dedicated performance runner:

```bash
cd cli
PRELOOP_DISABLE_TELEMETRY=true PRELOOP_ENFORCE_HOOK_LATENCY_BUDGET=1 \
  go test -count=1 -v -run '^TestPluginHookPreToolUseLatency$' ./internal/cmd
```

Dedicated CI enforcement is tracked in [#2923](https://github.com/preloop/preloop/issues/2923).

### Agent Control Validation

Use these targeted checks when changing Agent Control, managed-agent onboarding,
runtime sessions, account realtime, or mobile/watch approval and voice surfaces.
The checklist separates implemented backend/CLI behavior from mobile and native
runtime scaffolds so the slice is clear about what is shipped versus dependent
on OpenClaw/Hermes adapters.

```bash
# Backend Agent Control WebSocket/command routing and realtime plumbing.
# Add/keep test_agent_control.py with the Agent Control slice.
pytest backend/tests/endpoints/test_agent_control.py backend/tests/endpoints/test_websockets.py backend/tests/services/test_websocket_manager.py -v

# Backend managed-agent, gateway, approvals, and session-adjacent services
pytest backend/tests/agents backend/tests/services/test_approval_service.py backend/tests/services/test_mcp_client_pool.py backend/tests/endpoints/test_gateway_usage_summary.py -v

# CLI adapters, including OpenClaw and Hermes enrollment/gateway rewrites.
# These validate provisioning/configuration, not live Agent Control delivery.
(cd cli && go test -v -race -count=1 ./...)

# Hermes deployed integration smoke, from backend with integration deps installed
(cd backend && pytest --confcutdir=tests/integration tests/integration/test_hermes_onboarding.py -v -s)

# Frontend runtime-session/managed-agent views
(cd frontend && npm run test && npm run build)

# iOS app/watch Agent Control and approval validation
(cd ../ios && xcodebuild \
  -project Preloop.xcodeproj \
  -scheme Preloop \
  -destination 'platform=iOS Simulator,name=iPhone 16' \
  build test)

# Android local validation
(cd ../android && ./gradlew test assembleDebug)
```

For runtime-plugin validation, pair the backend and CLI checks with native
OpenClaw/Hermes adapter smoke tests once those projects implement Agent Control.
The plugin should load from the CLI-written `preloop.control` config, connect to
`WS /api/v1/agents/control/ws`, own reconnect/backoff, send heartbeat and status
envelopes, advertise capabilities, receive a `send_message` command from
`POST /api/v1/agents/{agent_id}/control/commands`, execute it or inject it as a
normal user/operator turn, and keep resulting tool/model calls on the governed
MCP and gateway paths. Without that loaded plugin, MCP/gateway onboarding can be
valid while Agent Control remains disabled.

### Current Status & Progress

Significant progress has been made in increasing unit test coverage for the backend.

**Models & CRUD:** `issue.py`, `issue_duplicate.py`, `organization.py`, `project.py`, `account.py`, `policy_snapshot.py`, `registration_token.py`, `instance.py`, `tool_access_rule.py` meet or exceed 80%.

**Sync:** `core.py` (scanner), `event_bus.py`, `base.py`, `manager.py` exceed 80%. `sync/utils.py` (retry, safe_exit) at 100%.

**API Endpoints:** `issues.py` (70%), `issue_duplicates.py` (70%), `issue_compliance.py` (100%), `embedding.py`, `roles.py`, `version.py`, `account.py`, `public_approval.py`, `policies.py` have comprehensive tests.

**Services:** `approval_service.py` (63%), `policy_evaluator.py`, `approval_wrapper.py`, `execution_metrics.py`, `push_proxy.py` have substantial coverage.

**Schemas:** `invitation`, `team`, `user`, `installers` at 100%.

**Utils:** `tokens`, `hashing`, `audit`, `permissions`, `redaction`, `encryption`, `request` at 100%.

### CI/CD Integration

GitHub Actions (`.github/workflows/ci.yml`) runs backend unit tests
(`pytest -m "not integration"`) in a generated matrix. On pull requests and
`main` pushes, `scripts/ci_select.py` selects test files the diff can affect
with the static import graph in `scripts/ci_import_graph.py`. Shared roots
(models, CRUD and migrations, `config.py`, any `conftest.py`, packaging and
lock files, `.github/**`) select the whole suite on `main`. Version tags, the
`ci:full` label, full reruns, the merge queue, the nightly schedule and manual
runs also select it. Pull requests, including stacked ones, run at most eight
shards of the closest tests, plus smoke tests and whole-codebase checks.
Approval adds the whole suite only when the change touches dependencies, CI or
the shared test setup. The `ci-selection` artifact records the files
and reason.

`scripts/run_backend_shard.py plan --budget` packs those files using the latest
whole-suite JUnit times from main, with `.github/backend-shard-durations.json`
as the fallback. It targets a 240-second hosted job budget including setup.
Most files run whole.
If a file needs several groups, each collected test runs in one of them.
Regular groups run [pytest-xdist](https://pypi.org/project/pytest-xdist/) with
`--dist worksteal`. They create a fresh database for the job and one clone per
worker. GitHub-hosted shards start a disposable pgvector container when
Postgres is unavailable. See the [self-hosted runner guide](.github/self-hosted-runners.md).
The [CI workflow](.github/workflows/ci.yml) combines the backend shards'
coverage data. See [Running Tests](#running-tests) to measure backend
coverage locally.

The frontend uses recorded session timings to generate Web Test Runner
shards. **Frontend Tests** keeps formatting, type checks, the production build,
and config and fleet-map tests. Two **Frontend Tests (CSP)** jobs run the CSP
specs. The **CI** result covers all frontend groups.
CI selects jobs using the changed paths and the run type. On settled `main`
runs, backend selection uses the diff against the last green `main` commit
when full-suite evidence cannot be reused. The **CI** aggregator requires
each selected suite to pass or have [verified identical-input evidence](docs/ci-test-reuse.md).
A new push to the same pull request cancels its in-progress run. Docker image
builds run on `main` and tags, not on pull requests.

GitLab CI runs on demand. In **Build → Pipelines → New pipeline**, select a
trusted branch and set `OSS_MODE=full`. This splits the suite into per-component
jobs for parallel execution and reporting, such as
`test:unit:preloop-sync` and individual endpoint tests like
`test:unit:preloop-endpoints-mcp`.

## Integration and Functional Tests

Integration and functional tests are designed to test the application as a whole, including its interactions with external services.

### Test Environment

A full GitLab pipeline deploys a Kubernetes test environment for integration
tests. Branch pushes alone do not start a pipeline. To evaluate a prototype,
choose `OSS_MODE=review` to build both images and deploy an isolated preview
without running the suite. Open the link in `deploy:review`. Use
`stop-review-env` to remove it early or wait for automatic cleanup after
one day. Only run trusted branches with project and cluster access.

### API Tests

API integration tests are written using `pytest` and `httpx`. They cover end-to-end user flows, such as creating a project, adding a tracker, and searching for issues.

#### MCP Integration Tests

Run `scripts/e2e-rig/governed_tools/run.sh` for the opt-in
[governed tools journey](scripts/e2e-rig/governed_tools/README.md).
It compares actual upstream calls with audit records across approval,
tool-set and member sign-in scenarios.

Integration tests for MCP endpoints are part of the tracker synchronization test suite:
- `tests/integration/test_tracker_sync_github.py`
- `tests/integration/test_tracker_sync_gitlab.py`
- `tests/integration/test_tracker_sync_jira.py`

These tests use a direct Python MCP client (`tests/integration/mcp_client.py`) that connects via HTTP to the Preloop MCP endpoint. This approach provides:
- **Fast execution**: Direct HTTP calls instead of spawning CLI processes
- **Reliable testing**: Uses the official `mcp` Python client library
- **Complete coverage**: Tests MCP tools (`create_issue`, `get_issue`, `update_issue`, `search`) alongside tracker sync functionality

The tests verify the entire request/response cycle, including authentication, data validation, and service logic. They run automatically in the CI/CD pipeline against dynamically created test environments.

### UI Tests

UI functional tests are written using Playwright. They simulate user actions, such as logging in, navigating the application, and interacting with UI elements. The tests are configured to record screenshots and generate videos on failure.

### Local console timing

Use a fresh, disposable single-user environment with loopback only, no outbound
route, shared sockets, instance dotenv files, provider keys, workers or extra
plugins. Pre-stage PostgreSQL with pgvector, the development environment,
locked frontend dependencies and the matching Chromium. Start with a clean
environment at the repository root. Set these flags in every terminal.

```sh
export PRELOOP_DISABLE_TELEMETRY=true TESTING=true TZ=UTC PGTZ=UTC
export MODEL_PRICE_LIVE_LOOKUP_ENABLED=false LITELLM_LOCAL_MODEL_COST_MAP=true
export MODEL_PRICE_REFRESH_URL='' MODEL_CATALOG_SYNC_SCHEDULED_ENABLED=false
export CONSOLE_SEED=3238
```

Use a short checkout path for the socket. Verify that ports 55438, 8000 and
4173 are free. The following trust settings are only for the isolated network.
Stop on any startup or identity mismatch. In the backend terminal with the
clone's virtual environment active, use disposable process-local keys.

```sh
set -eu
umask 077
export PYTHONPATH="$PWD/backend" PRELOOP_SERVICE_ROLE=api
export INIT_DB=false INIT_TEST_DATA=false
export SECRET_KEY="$(openssl rand -hex 32)"
export SECURITY__ENCRYPTION_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
mkdir -p tmp
run="$(mktemp -d "$PWD/tmp/scale.XXXXXX")"
mkdir "$run/s"
export PGDATA="$run/pg" PGHOST=127.0.0.1 PGPORT=55438 PGUSER=scale_owner
initdb -D "$PGDATA" -U "$PGUSER" --auth-local=trust --auth-host=trust --encoding=UTF8
pg_ctl -D "$PGDATA" -l "$run/startup" -w start \
  -o "-h 127.0.0.1 -p $PGPORT -k $run/s -c timezone=UTC"
verify_scale_cluster() {
  pg_ctl -D "$PGDATA" status >/dev/null
  actual="$(psql -XAt -v ON_ERROR_STOP=1 -d postgres -c 'SHOW data_directory')"
  test "$(cd "$actual" && pwd -P)" = "$(cd "$PGDATA" && pwd -P)"
  test "$(psql -XAt -v ON_ERROR_STOP=1 -d postgres -c 'SHOW TimeZone')" = UTC
}
verify_scale_cluster
createdb console_scale_test
export DATABASE_URL="postgresql+psycopg://$PGUSER@127.0.0.1:$PGPORT/console_scale_test"
verify_scale_cluster
(cd backend/preloop/models && alembic upgrade head)
verify_scale_cluster
python scripts/init_system_roles.py
verify_scale_cluster
clock="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
python -m tests.e2e_support.seed_console_scale --seed "$CONSOLE_SEED" --clock "$clock"
verify_scale_cluster
python -m uvicorn preloop.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

Keep the same recent UTC clock for both frames. Record it with the commit,
production asset digest, browser, hardware and verified profile. The defaults
are 500 flows, 50,000 runs, 20,000 sessions, 300 tools, 5,000 approvals and
200,000 audit events including setup. The owner selects the team outcome,
which gives Home six rollout steps. The other owner has no inventory or
plan. The seed checks both scopes before accepting an identical profile.
The options `--flows`, `--runs`, `--sessions`, `--tools`, `--approvals`,
`--events`, `--batch-size` and `--clock` support fixture tests on a fresh
database. Runs need a flow. Without an explicit clock the fixture uses
`2026-12-16T00:00:00Z`. Never reseed after login or sealing.

Serve the production build in a separate terminal without backend settings.

```sh
export VITE_API_PROXY_TARGET=http://127.0.0.1:8000
cd frontend
npm ci --offline --no-audit --no-fund
npm run build
./node_modules/.bin/vite preview --host 127.0.0.1 --port 4173 --strictPort
```

Check both servers and the proxy before measuring. In the third terminal
use the locked runner with a Node version supporting exact JSON integer
tokens. List the inventory first. Run the full comparison once on a fixed
revision, without retries or selection filters.

```sh
export CONSOLE_URL=http://127.0.0.1:4173 CONSOLE_KEEP_FRAMES=1 CONSOLE_SAMPLES=30
unset CONSOLE_GROUP
cd frontend
pw=./node_modules/.bin/playwright
"$pw" test -c playwright.console-timing.config.ts --workers=1 --list
"$pw" test -c playwright.console-timing.config.ts --workers=1
```

For a pre-switch build only, `--grep ' old (empty scope|navigation)$'`
selects the two classic tests. A bare `old` also matches `cold`.
`--grep ' (old|new) navigation$'` selects just navigation, omitting the
other checks. Playwright filters test titles. `CONSOLE_GROUP` filters
inner steps by width, route and mode. A subset or reduced sample count
is diagnostic only. The default frontend suite excludes this benchmark.

Use 30 fresh contexts per frame, route, width (390, 820, 1280 and 1440)
and mode. Cold uses a tap without hover. Pointer and keyboard visits
prime the page, leave, then hover or focus for 250 ms before activation.
Keyboard uses reduced motion. A warm list requires a scoped first-page
cache hit and an actual refresh. A shared pending refresh can finish
after activation. Prime, Back and completed hover reads cannot replace it.
Check 50 per request, matching predicates and independent counts,
continuation, real sort and cursor reset where supported. The unfiltered
waiting Inbox count can supply the approvals breakdown. Flows can count
with a numeric total header at limit zero. Server tools must match the
selected server. Check Back focus and scroll position on the case links.

Every first paint must be within 100 ms and cold feedback within 50 ms.
Nearest-rank useful p95 per group must be within 1,000 ms cold and 400 ms
warm. A task above 200 ms, layout shift, more than 100 mounted rows,
shell replacement, navigation reorder or missing observation fails.
Legacy gaps stay failures. Home requires all eight presentations, including
the classic Next steps card or the new team plan. Below-fold facts are
scrolled into view after the initial useful mark. Keep section times
separate. Start and the no-plan fallback cannot substitute for a plan.

Preserve only the synthetic inventory, timing JSON and projected frame
arrays under `frontend/test-results/` before any other Playwright run.
Keep them private and outside Git. Check both frame inventories and all
408 unique groups (180 classic, 228 new), each with 30 indexed visits and
30 corresponding frame slots. Reconcile each stream independently with
12,240 paints and useful observations, 4,080 cold feedback observations
and 5,760 Home section observations. Check `verified`, `raw` and the union
of issues. Completeness alone does not imply a pass. Use the visit index
for the trace and the explicit sample index for compact measurements.
Missing, exceptional and unattempted visits, missing groups, duplicate
keys or truncated files leave evidence incomplete. Keep every failure
and the runner exit status. Never fill gaps by resampling.

After stopping the preview and API, run `verify_scale_cluster` again in the
backend shell and use `pg_ctl -D "$PGDATA" -m fast -w stop`. Discard only
that disposable cluster.

## Production Smoke Tests

Production smoke tests are designed to perform a quick, high-level check to ensure that the production and staging environments are up and running. They simulate a standard user workflow to verify that the core functionality is working as expected.

### Schedule

Smoke tests are run on a schedule (e.g., every hour) and are configured to send notifications if the tests fail.

## Continuous fuzzing

Native Go fuzz targets exercise MCP event-stream parsing and canonical audit/evidence
JSON. Relevant PRs run bounded mutations; nightly jobs explore longer and retain
crash inputs. See [fuzzing budgets, local commands, and triage](docs/fuzzing.md).
