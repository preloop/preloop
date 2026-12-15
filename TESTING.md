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
lock files, `.github/**`), version tags, the `ci:full` label, full reruns,
stacked pull requests, the merge queue, the nightly schedule and manual
runs select the whole suite. The `ci-selection` artifact records the files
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
config and fleet-map tests, and the CSP sweep. The **CI** result covers all
frontend groups.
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

## Production Smoke Tests

Production smoke tests are designed to perform a quick, high-level check to ensure that the production and staging environments are up and running. They simulate a standard user workflow to verify that the core functionality is working as expected.

### Schedule

Smoke tests are run on a schedule (e.g., every hour) and are configured to send notifications if the tests fail.

## Continuous fuzzing

Native Go fuzz targets exercise MCP event-stream parsing and canonical audit/evidence
JSON. Relevant PRs run bounded mutations; nightly jobs explore longer and retain
crash inputs. See [fuzzing budgets, local commands, and triage](docs/fuzzing.md).
