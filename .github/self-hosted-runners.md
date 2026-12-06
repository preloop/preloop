# Self-hosted runners

## Routing

GitHub fixes a job's `runs-on` when the job is created; a job queued for a
hosted runner never moves to a private one. So `.github/scripts/pick-runners.sh`
decides up front, per job, from one snapshot. It is covered by
`backend/tests/test_github_ci_self_hosted_runner.py`.

1. **Control jobs first leave the hosted queue.** Detect changed paths runs on
   the general pool (`preloop-ci-general`) for trusted first attempts, so the
   job that routes everything else starts in seconds even when hosted is full.
   It is the only job routed without a snapshot. Its picker step then lists
   the runners; when at least one general runner is online, the shard plan,
   Pick test runner, CI Fast, the CI aggregator, hosted recovery start, the
   fast-failure cancel and the duration refresh run there too, else hosted.
2. **Hosted while it has free slots.** The picker counts hosted jobs queued or
   in progress across every active run of this repository (all workflows;
   Linux, Windows and macOS jobs all count) against `CI_HOSTED_LIMIT`
   (default 20, the account's concurrent hosted job limit). Each job takes a
   free hosted slot while there is one. The count covers this repository
   only: hosted jobs of other repositories on the same account use the same
   slots, so lower `CI_HOSTED_LIMIT` by their usage. It reads at most 40
   active runs; more than that counts as a full hosted pool. A failed read
   (API error, rate limit, timeout) keeps the run hosted and raises a
   warning annotation. Control jobs that run hosted take their slots out of
   the same budget.
3. **Then an idle private runner with the capability.** Idle online
   registrations, minus jobs already queued on that pool in any active run:
   - Postgres jobs (backend shards, Backend Fast): a local slot with
     `preloop-ci-postgres`. Only shards whose private-runner estimate fits
     the five-minute job budget can use local or AWS slots;
   - Chromium jobs (browser profile): a local slot with
     `preloop-ci-browser`; the browser-fixture leaf takes any local slot.
     Frontend Tests stays hosted: its timing-sensitive Web Test Runner suite
     failed on loaded local browser slots (two of three runs, with
     `PRELOOP_TEST_CONCURRENCY=4`) and passes on hosted runners;
   - fuzz: two local slots;
   - Requirements Resolve: a general runner only (the docs lock needs
     Python 3.11.5 or later; Debian 12 has 3.11.2);
   - other Linux jobs (lint, CLI, runtime plugins, Helm checks,
     govulncheck): a local slot, then a general runner.
     Egress Proxy stays hosted: its race detector needs a C compiler. The execution hosts also run flow executions, which keep
     priority, so the local pool comes first. One idle general runner is left
     for the control jobs of other runs.
4. **Else hosted (queued).** That includes every picker failure: a failed
   runner listing or any unreadable page of the hosted count keeps all jobs
   hosted.

The two pickers run at different times: the early one in Detect changed paths
(control, Lint & Format, CLI Fast, Requirements Resolve, Backend Fast), the
late one in Pick test runner (backend shards, frontend, leaves and the jobs
after CI Fast). Jobs the early picker assigned already exist when the late one
counts, so they are not counted twice.

Not a reservation: two runs that count at the same moment see the same free
hosted slots and idle runners. Both may assign, and the later jobs queue on
hosted or wait for the private runner to free up. The overshoot is bounded by
one run's assignments; the next run's count sees those queued jobs. Jobs not
created yet (for example leaves that wait for CI Fast in another run) are not
counted until they exist.

Only trusted first attempts use private runners: pushes, the main nightly
schedule and same-repository pull requests not opened by Dependabot. Fork and
Dependabot pull requests, reruns, merge-queue and manual runs stay hosted.
Windows and macOS jobs and the reusable leaves without a `runner` input
(docs, parity, Windows, TOTP, flow review, release validation, upgrade,
Claude) always use hosted runners.

Repository variables (all optional):

| Variable | Effect |
| --- | --- |
| `CI_HOSTED_LIMIT` | Hosted slots before private routing starts (default 20). |
| `CI_CONTROL_RUNNERS=hosted` | Control jobs stay hosted (light jobs may still use the general pool). Use when control jobs must not run there. |
| `CI_LIGHT_RUNNERS` | `hosted`: light jobs never go private; `local`: local only; `aws`: AWS only. |
| `CI_LOCAL_RUNNERS=false` | No local routing. |
| `CI_LOCAL_PARALLELISM` | Busy plus newly assigned local slots allowed (default 3). |
| `CI_AWS_RUNNERS`, `CI_AWS_MAX_SHARDS` | AWS spot pool, see below. |

If the general pool goes offline while a run's Detect changed paths is queued
on it, that job waits for a runner. Set `CI_CONTROL_RUNNERS=hosted`, cancel
the run and rerun it; reruns always use hosted runners.

In `ci.yml`, the `CI_LOCAL_SHARD_WORKERS` repository variable configures the
xdist worker count for each self-hosted backend shard. Set it to an integer
from `1` to `16`. An unset or invalid value uses `4`. Each shard caps its
worker count at the runner's available CPUs (`nproc`) and logs both counts.
Slots on the same host can still share CPUs, so tune the setting using shard
timings and host load. GitHub-hosted shards use `auto`. The separate AWS canary
uses a fixed two-worker baseline for its rollout check.

Reserve hosted-image labels for GitHub-hosted capacity: never attach
`ubuntu-latest` or `ubuntu-24.04` to a private runner. Label matching can route a
nominally hosted job to that private machine. This workflow uses `ubuntu-24.04`
for hosted jobs and retries, avoiding legacy private `ubuntu-latest` aliases;
keep `ubuntu-24.04` absent from private registrations.

Runners are classified by label, never by name. Never give
`preloop-ci-general` to the dedicated `gce-tests-only` pool; the picker
excludes that pool even if it carries the default labels. A registration is a
configured slot, not a CPU; provision slots to fit the host's measured
capacity. A snapshot is not a reservation: another run can take a slot or a
spot VM can stop after selection, and GitHub cannot move an assigned job
between labels.

The picker starts the hosted recovery workflow only when backend work is
actually assigned to private capacity. It watches trusted PRs, main pushes
and main nightlies for up to 30 minutes. There is no every-run requested
listener; failed completions retain a short fallback check. It releases its hosted runner as soon as the complete
backend matrix is visible and every optional-runner shard has succeeded or
all shards are assigned to hosted runners; unrelated hosted jobs can continue.
After a private backend shard waits unassigned for three minutes, or its
assigned runner is reported offline/missing, it cancels the
current run and retries failed/canceled jobs and their dependents once on hosted
runners. A failed disk reserve check before any tests also permits the same
bounded hosted retry. Other completed failures without offline/missing-runner evidence stop
automatic recovery, including when it appears during cancellation. It waits
up to two minutes for cancellation to finish. Successful jobs are retained;
work in progress at cancellation may repeat. It never provisions a VM.

The watchdog also handles completed failed/timed-out backend jobs when their
assigned runner is offline/missing. This is an infrastructure inference, not
proof of why a test failed; the hosted retry must still pass the same checks.
Without the optional existing `CI_RUNNER_READ_TOKEN`, queue recovery works but
offline-runner inference is unavailable. API failures stop further mutations.
Second attempts, forks, Dependabot, closed/superseded PR heads, and user-canceled
runs are not automatically recovered. All backend retry attempts use hosted
capacity even when a successful picker output was retained by GitHub.

The listener runs trusted code pinned to its default-branch workflow commit,
with `actions: write` for cancellation/retry, `pull-requests: read` to verify
current PR heads, and `contents: read` for that code.
It never checks out the PR head or reads job logs. It activates only after
`ci-hosted-recovery.yml` and its script land on the default branch, and hosted
queue delays can delay the watchdog itself. Job queue/run transitions are not
atomic with API cancellation; the watchdog rechecks current head/state before
each mutation but cannot eliminate every cancellation race. If its bounded
watch ends or recovery fails, disable local routing with
`CI_LOCAL_RUNNERS=false`, cancel the stalled run, and rerun it manually.

Backend CI prefers a Postgres that is already listening on the runner. The
job creates a database named `preloop_ci_<run>_<attempt>_<shard>`, migrates
it, and drops that database at the end. It does not stop the server.

GitHub-hosted `ubuntu-24.04` has no Postgres, so the same step starts
`pgvector/pgvector:pg16` on `127.0.0.1:5432` and removes that container
afterwards. A self-hosted VM that already runs the server skips that start.

## Local pool (`preloop-ci-local`)

A Debian 12 VM hosts the deb runner slots, labelled `self-hosted`, `Linux`,
`X64` and `preloop-ci-local`. Slots that passed the Postgres and Chromium
checks also carry `preloop-ci-postgres` and `preloop-ci-browser`. Do not add
slots without measuring: more registrations on the same VM make every job on
it slower. `CI_LOCAL_PARALLELISM` caps busy plus newly assigned slots.

When local runners are online but none carries `preloop-ci-postgres` (or
`preloop-ci-browser`), the picker emits a warning annotation and a summary
line instead of quietly routing those jobs hosted. A missing label kept every
Postgres job off the pool for two days before this check existed.

Each slot reads its Postgres port from the runner environment
(`PRELOOP_CI_POSTGRES_PORT`, default 5432), so slots on one VM can use
different servers; neither the workflow nor the picker assumes a port.

The slots have Python 3.11 with venv, Docker and a persistent Postgres, but
no `gh` CLI. Debian 12 ships Python 3.11.2, so the docs leaf (its lock needs
3.11.5 or later) does not use this pool.

The picker is defence in depth, not the security boundary. A job on a local
slot runs as a member of the `docker` group, which is root on that VM. For
`pull_request` events GitHub runs the workflow file from the PR's merge
commit, so a fork PR can name `preloop-ci-local` (or `preloop-ci-general`) in
its own `runs-on` and skip the picker. What stops that today is GitHub's
fork-workflow approval, which this repository sets to first-time
contributors only, and the repository-level runners sit in the default
runner group with no workflow restriction. Requiring approval for all
outside contributors, or moving the private runners into a runner group
restricted to workflows on `main`, would make the boundary hard.

The snapshot is not a reservation. A local job whose slot is taken in the
meantime waits for the next free slot. Backend shards on local slots are
watched by the hosted recovery listener like general-pool shards; light jobs
are not, and rely on their timeouts.

Each slot has its own `_work` directory. Between jobs a runner job-completed
hook (`ACTIONS_RUNNER_HOOK_JOB_COMPLETED`) deletes that job's workspace and
`_temp`, keeping the tool cache. An hourly systemd timer prunes Docker
containers, networks, images and build cache that no job is using. Chromium's
system libraries are preinstalled, because the slot user has no sudo and
`playwright install --with-deps` needs root.


## AWS Spot pool (`preloop-ci-aws`)

Ephemeral repository-level runners on AWS Spot VMs (2 vCPU,
8 GiB), labelled `self-hosted`, `Linux`, `X64` and `preloop-ci-aws`. Each VM
registers with a just-in-time configuration, runs exactly one job as an
unprivileged user without cloud credentials and is destroyed. Every queued job
that asks for all four labels launches a VM. In working hours (Mon-Fri
08:00-20:00 Europe/Madrid) two idle runners are kept ready, so a job that finds
one starts without waiting for a boot. Outside those hours the pool is empty
and a job waits for a VM to boot.

The pool is **off** by default. The repository variable `CI_AWS_RUNNERS=true`
turns it on for trusted sources on their first attempt; forks, Dependabot and
reruns stay hosted like for the local pool. When on:

- with `CI_LIGHT_RUNNERS=aws`, light jobs that find hosted full take an idle
  aws runner instead of a local or general one;
- backend shards take free hosted slots, then Postgres-ready local slots.
  AWS takes a shard only when hosted is full and no local slot is idle, on
  trusted first attempts of PRs and `main` (the runs hosted recovery covers);
- `CI_AWS_MAX_SHARDS` caps AWS backend shards per run (default `1`, `0`
  disables AWS backend spillover, invalid values fall back to `1`). The
  remaining shards stay hosted;
- AWS backend shards ask only for `self-hosted` and `preloop-ci-aws`, so a job
  launches a VM from zero registrations. Light jobs and leaves still need an
  idle AWS registration;
- AWS VMs do not carry `preloop-ci-postgres`. Backend shards there start the
  pre-pulled `pgvector/pgvector:pg16` image through the Docker Postgres
  fallback on `127.0.0.1` port `15432 + shard`, so loopback
  port 5432 must stay free and `PRELOOP_CI_POSTGRES_*` unset;
- fuzz, browser-fixture and docs leaves never use aws runners;
- backend shards queued on the pool are watched by hosted recovery. A queued
  AWS shard gets three minutes from job creation to start. With no other
  failure, recovery then cancels the run and retries it hosted. If another
  test has already failed, recovery cancels only the stalled run and leaves
  that failure for investigation, with no hosted retry.

The security boundary is the same as for the local pool: a fork PR can name
`preloop-ci-aws` in its own `runs-on`, so fork-workflow approval must stay on.

Rollout order:

1. After merge, with the pool at zero, run
   `gh workflow run ci-aws-backend-canary.yml --repo preloop/preloop --ref main`.
   It checks the baked Docker image, starts Postgres, initializes the database
   and runs group 1 of the standard backend plan with the production flags and
   two workers. Require a green job, recorded queue, setup and test timings,
   and startup inside the three-minute grace. If it stays queued past three
   minutes, cancel it and diagnose scale-up before enabling.
2. Set `CI_AWS_MAX_SHARDS=1`.
3. Set `CI_AWS_RUNNERS=true`.
## General pool (`preloop-ci-general`)

Runners on the execution hosts (GCP and AWS), labelled `self-hosted`,
`Linux`, `X64`, `preloop-ci-general` and `gcp` or `aws`. They share each host
with flow executions. Verified with a probe job: Ubuntu 24.04, Docker
access, `jq`, `curl`, Helm and `patchelf`; system Python is 3.12, so
`setup-ci-python` installs 3.11 from the runner tool cache. The AWS hosts have
no `gh` CLI, so jobs that may run here call the API with `curl` (the picker,
recovery start, fast-failure cancel) or Python (`scripts/ci_control.py`).
Something already listens on port 5432 on these hosts, so no Postgres job is
routed here.

They take the control jobs and, when hosted is full and the local pool has no
idle slot, light Linux jobs. Control jobs pick any online general runner,
not only an idle one: they take seconds, and light jobs leave one general
runner idle for them, so a busy pool delays them briefly at most.

Trust boundary: a job here runs code from a trusted pull request's merge
commit with the runner user's Docker access, on a host that also runs flow
executions, and sees `CI_RUNNER_READ_TOKEN` (repository administration
read). Only same-repository pull requests not opened by Dependabot, pushes
and the main schedule are routed here, on their first attempt; their authors
already have write access to the repository. That is the same boundary as the
local pool, and the same caveat applies: a fork pull request could name
`preloop-ci-general` in its own `runs-on`, which only GitHub's fork-workflow
approval stops today. To make the boundary hard, move the private runners
into a runner group restricted to workflows on `main`, or require approval
for all outside contributors. `CI_SELF_HOSTED_BOOTSTRAP` and
`CI_SELF_HOSTED_TESTS` are no longer used.

## Postgres

Run one pgvector container and leave it up. The image is a superuser, which
the migrations need for `CREATE EXTENSION vector`. Bind it to localhost so
it is not reachable off the machine:

```bash
docker run -d --name preloop-postgres --restart unless-stopped \
  -p 127.0.0.1:5432:5432 \
  -e POSTGRES_USER=test_user \
  -e POSTGRES_PASSWORD=test_password \
  -e POSTGRES_DB=postgres \
  pgvector/pgvector:pg16
```

A running `preloop-postgres` keeps its image if a later cleanup prunes
stopped containers. Do not reuse a name that starts with `preloop-ci-`.
That prefix belongs to a server a job started itself, named
`preloop-ci-<run>-<attempt>-<shard>`, and the job removes only that
container. The fallback listens on `15432 + shard` (15433 through 15450),
not on 5432, so two shards on one machine do not delete each other's
server. One runner process still takes one job; the separate ports cover
a VM that runs more than one.

If a job is cancelled before it can drop its database, the next job that
reuses this server drops `preloop_ci_*` databases whose files are older
than six hours.

Python on the VM must be 3.11 with venv. Backend shards run on the runner,
not inside `python:3.11-bookworm`, so `127.0.0.1:5432` is this server.
`actions/setup-python` has no Debian 12 build.

```bash
sudo apt-get update
sudo apt-get install -y python3.11 python3.11-venv
python3.11 -m venv /tmp/preloop-python-check && /tmp/preloop-python-check/bin/python -V
```

The runner user must be allowed to talk to the local Docker daemon. The
fallback path, used only when nothing is listening on 5432, runs `docker`.

These environment variables override the defaults. Leave them unset when
the server above is what CI should use.

| Variable | Default |
| --- | --- |
| `PRELOOP_CI_POSTGRES_HOST` | `127.0.0.1` |
| `PRELOOP_CI_POSTGRES_PORT` | `5432` |
| `PRELOOP_CI_POSTGRES_USER` | `test_user` |
| `PRELOOP_CI_POSTGRES_PASSWORD` | `test_password` |
| `PRELOOP_CI_MAINTENANCE_DB` | `postgres` |

`PRELOOP_CI_POSTGRES_PORT` is the server to reuse. Set it only when the
persistent server is not on 5432. The per-shard fallback ports apply when
this stays at 5432 and nothing is listening. The password is also read
from `PGPASSWORD`, which the workflow sets, so the database URL does not
contain it.

## Check the server

From a checkout with the dev extra installed (`pip install -e ".[dev]"` so
`psycopg2` is importable):

```bash
docker inspect -f '{{.State.Running}}' preloop-postgres
# true

export PGPASSWORD=test_password
GITHUB_RUN_ID=1 GITHUB_RUN_ATTEMPT=1 PRELOOP_CI_SHARD=99 \
  python scripts/ci_postgres.py prepare
```

The log line is `reusing Postgres at 127.0.0.1:5432`, and the URL ends in
`/preloop_ci_1_1_99`. A second Postgres container is not started:

```bash
docker ps --format '{{.Names}}' | grep preloop
# preloop-postgres
```

Drop only that database. The server keeps running:

```bash
python scripts/ci_postgres.py drop
pg_isready -h 127.0.0.1 -p 5432
# accepting connections
docker inspect -f '{{.State.Running}}' preloop-postgres
# true
```

`scripts/ci_postgres.py prepare` exits with an error if something is already
listening and then rejects `test_user`. It does not start a second server
in that case. Fix the role or the password (`test_password`) instead of
changing the port.

The unit coverage for the reuse decision is
`backend/tests/test_ci_postgres.py`. It does not need a database.

## Workspace ownership

Backend shards run on the host as the runner user. Anything root-owned
under `runnerN/_work` (left by the old job container, or by a manual root
command) makes `actions/checkout` fail with EACCES. The backend job
reclaims ownership before checkout using `sudo -n` when the runner user has
passwordless sudo, otherwise `docker run` with the cached
`pgvector/pgvector:pg16` image (the runner user must be in the `docker`
group). If neither works, the step fails with
`still not owned by runner user`. Recover on the VM:

    sudo find /home/github/runner*/_work ! -user github -print -quit
    sudo chown -R github:github /home/github/runner*/_work
    sudo find /home/github/runner*/_work ! -user github | wc -l   # expect 0

## Isolated execution host tests

`gce-tests-only` is the registration label for the repository-scoped isolated
test pool. Its runners must never carry `preloop-ci-general`; the backend
capacity selector also explicitly rejects `gce-tests-only`, whether or not
the runner carries default labels. Only a manual dispatch of
`fuzz.yml` with `execution_host_tests: true` selects this pool; PRs and schedules
keep their existing hosted routing.

The pool runs each assignment in a fresh restricted Kubernetes pod with a new
workspace, a tokenless service account, and no host Docker socket, kubeconfig,
cloud identity, or deployment credentials. A serialized controller reuses only
the repository runner identity and starts `run.sh --once` for each pod. These
tests yield to hosted flow executions and use a reduced fuzz worker budget.

These four registrations are not spill capacity. They run on the same GCP
execution host as the three `preloop-ci-general` runners there, so routing CI
to them would add slots without adding CPUs, on a machine whose flow
executions keep priority. The picker never counts or targets them.

## Backend collection and CPU budgets

`scripts/run_backend_shard.py plan --budget` discovers test files from the
pytest configuration and packs them longest first. The plan includes a
five-minute predicted wall-time cap with allowances for setup, collection and
cleanup. Most files run whole. When a file exceeds the budget, the planner
assigns its recorded test nodes to groups and distributes unseen nodes
across those groups. Regular shards run pytest-xdist with
`--dist worksteal` and a database clone per worker. Subprocess-heavy files run
in separate serial groups. Every shard still contributes to combined coverage.

On pull requests and `main` pushes, `scripts/ci_select.py` first narrows the
inventory to the files the diff can affect. `scripts/ci_import_graph.py` parses
every `backend/preloop` and `backend/tests` module with `ast` (nothing is
imported) and a test file is selected when it loads a changed module through
module-level imports, crossing at most one function-local import. Changed test
files and the smoke set always run. Shared roots (models, CRUD and migrations,
`config.py`, any `conftest.py`, packaging and lock files, `.github/**`,
`scripts/ci_*.py`) select everything. Version tags, the `ci:full` label, a full
rerun, stacked PRs, the merge queue, the nightly schedule and manual runs
also select the whole suite. The `ci-selection` artifact records the files and
reason. The `backend-shard-plan` artifact records assignments and predictions.
Discovery honors static `collect_ignore` and `collect_ignore_glob` declarations in
in-scope `conftest.py` files, path-qualified `norecursedirs`, and virtualenv
directories. Dynamic `pytest_ignore_collect` hooks or computed ignore lists are
unsupported and fail selection, because honoring them would require importing
conftest code before sharding.

Inspect a shard without running tests:

```bash
PRELOOP_DISABLE_TELEMETRY=true python scripts/run_backend_shard.py plan --budget \
  --durations .github/backend-shard-durations.json --out plan.json
```

One runner slot is not necessarily one CPU: CodeQL and other analysis tools may
start multiple threads. Set CPU budgets on the host runner services and leave
headroom for PostgreSQL and the operating system. Use measured concurrent load,
not the number of registrations, to size the pool. Tool thread settings are
hints; the host CPU budget enforces isolation without changing workflow checks.

## Discovery fixture isolation

`discovery-parity.yml` runs Linux discovery fixtures without external network
access. GitHub-hosted runners use `sudo unshare --net` directly. Self-hosted
runners instead grant passwordless sudo only for the root-owned
`/usr/local/sbin/preloop-ci-offline` helper. The helper creates a network
namespace, enables loopback for local HTTP fixtures, forces
`PRELOOP_DISABLE_TELEMETRY=true` and `PRELOOP_DISCOVERY_OFFLINE=true`, then
drops to the invoking runner UID and GID with `setpriv` before executing the
test binary. Do not grant unrestricted sudo or direct `unshare` access to the
runner account. A missing helper or denied sudo must fail the check.

## Python dependency reuse

The `install-ci-python-deps` composite uses pinned uv to install hash-checked
locks into a fresh job-local environment. Persistent runners retain the extracted
package cache under their tool cache; hosted runners restore it from Actions
cache using the lockfile key. Self-hosted jobs skip archive upload/download and
cache pruning. Changed lockfiles are still validated on every install. Editable
project code is installed separately with `--no-deps` so each job tests its own
checkout. No mutable virtual environment is shared between jobs.

Install `patchelf` on minimal Linux runner images. When `setup-ci-python` falls
back to a downloaded interpreter, it verifies that Python can start without
`LD_LIBRARY_PATH` and repairs its tool-cache loader path if needed. The isolated
shell tests intentionally clear that variable, so a missing loader path must
fail before the test suite rather than produce unrelated test failures.

## Token permissions and Scorecard

The recovery listener defaults to `contents: read`; only its trusted `recover`
job receives `actions: write` and `pull-requests: read`. Closed-PR cancellation
also needs job-scoped Actions write. Removing that permission breaks the API
operations; substituting a long-lived PAT does not reduce privilege.

Scorecard 5.6 flags those job-scoped grants, and its release allowlist does not
recognize `softprops/action-gh-release`. The tag-only release publisher requires
Contents write to create the draft, attach verified assets and publish it. Keep
that grant on the publishing job. VirusTotal only submits binaries now and has
read-only Contents permission; it no longer edits release notes. These changes
remove unnecessary access but do not make all Token-Permissions findings vanish.
The remaining grants require a documented security exception or a separately
provisioned GitHub App design, not an assertion that the scanner passed.

## Temporary environment cleanup

Backend jobs remove only their runner slot's `preloop-python` and `preloop-deps`
directories under `RUNNER_TEMP`, before checkout and after artifact upload even
when tests fail. The next job clears environments abandoned by abrupt runner
loss. Shared tool and uv caches, Docker images, volumes and other runner slots
are untouched. This bounds temporary environment retention; cache/image growth
still requires host maintenance with an exclusive maintenance window.

The `backend-durations` job converts JUnit reports from successful whole-suite
runs on main and saves node times. The planner uses the newest cache entry or
the committed `.github/backend-shard-durations.json` fallback. The CI summary
shows actual pytest wall time for each group. GitHub-hosted shards use a
disk-backed Docker volume for the disposable Postgres container. It holds the
bulk test fixtures, worker databases and their write-ahead logs. The
persistent local server uses its existing storage.

The frontend planner uses `.github/frontend-browser-durations.json` to balance
the current Web Test Runner inventory across two-page browser jobs. Inspect
the plan with `python3 scripts/ci_frontend_shards.py plan`. Each browser job
publishes a `frontend-browser-timings-*` artifact with measured session
seconds. The `Frontend Tests` job runs the build, static checks, fleet map and
CSP sweep. Hosted jobs cache the Chromium headless shell for each Playwright
version, distribution and architecture. Private jobs use the runner user's
persistent npm and browser caches.
