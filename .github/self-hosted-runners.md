# Private GitHub Actions runners

The uniform runner image runs on Linux x86-64 Docker hosts. Each registration
has one custom label, `preloop-ci-uniform`, in addition to GitHub's automatic
`self-hosted`, `Linux` and `X64` labels. Keep GitHub-hosted labels such as
`ubuntu-latest` and `ubuntu-24.04` off private registrations.

The [image workflow](workflows/runner-image.yml) builds and tests the image on
changes and rebuilds it weekly for Ubuntu package updates. On `main` it pushes
`ghcr.io/preloop/ci-runner:build-<run-id>-<attempt>` and reports the digest and
size in the run summary. Copy `ghcr.io/preloop/ci-runner@sha256:<digest>` from a
successful publish into host configuration. Pin upgrades explicitly and keep
the previous digest for rollback. Update the pinned Actions runner when
GitHub releases a new version, before GitHub stops accepting the older
listener. The first publication requires making the
OSS package public in GHCR if it defaults to private. Confirm an anonymous
pull before cutting over hosts.

## Compatibility with CI

The [Dockerfile](runner-image/Dockerfile) uses GitHub's Actions runner 2.338.2
on Ubuntu 24.04. It includes Python 3.11.18 with venv and Ubuntu's Python
3.12.3, Node 22.23.5, npm 10.9.9, Go 1.26.11, Helm 3.19.0, GitHub CLI
2.106.1, Docker 29.9.2, Compose 5.5.1, Buildx 0.38.1, Git 2.56.1, Git LFS
3.4.1, jq 1.7.1, patchelf 0.18.0, GNU tar 1.35, zstd 1.5.5, xz, unzip, gcc 13
and PostgreSQL 16 client tools. Both
Chromium revisions from Playwright 1.65.1 and the MCP lockfile's
1.64.0-alpha-1789764292000 are included, along with fonts and system libraries.
The Ubuntu package manifest is `/opt/preloop-tool-seed/ubuntu-packages.tsv`.
`PRELOOP_TEST_CONCURRENCY=2` matches Web Test Runner's default on a four-CPU
hosted runner. Higher concurrency can be configured with
`UNIFORM_BROWSER_CONCURRENCY` when host measurements support it. GitHub's runner
includes the Node runtime used by JavaScript actions.

| Direct `ci.yml` Linux job | Image and workflow requirements |
| --- | --- |
| `changes` | Python, Git, Bash, `gh`, `jq`, tar and Actions cache/artifact tools. |
| `pick-runner` | Git, Bash, `gh`, `jq`, coreutils `timeout`, Actions REST API. |
| `requirements-resolve` | Python 3.11 + venv and pip 25.2, hash-pinned locks, `jq`, Docker CLI for changed image recipes on PRs. |
| `lint` | Python 3.11 + venv, uv 0.13.5, hash-pinned lint/test tools, Node 22 + npm, Git and pre-commit hook toolchains. |
| `backend-fast` | Python 3.11 + venv, uv 0.13.5, locked dependencies and Postgres 16 with pgvector. |
| `cli-fast` | Go 1.26.11 from `cli/go.mod`, Git, C toolchain for cgo. |
| `test-cli-linux` | Go 1.26.11, Git, C toolchain, curl and Bash for installer fixtures. |
| `fast` | Python standard library. |
| `recover-capacity` | Bash, `gh`, base64, grep and Actions write permission. Only runs when recovery is required. |
| `helm-lint` | Helm 3.19.0, POSIX shell, Python 3.11 + venv, uv 0.13.5, Docker for the nginx smoke test. |
| `backend-plan` | Python, Git, Actions cache and artifacts. |
| `test-backend` | Python 3.11 + venv, uv 0.13.5, Postgres 16 + pgvector, Go 1.26.11 for CLI integration fixtures, local Docker and artifact tools. The serial group stays serial. |
| `backend-durations` | Python, JUnit artifacts and Actions cache. |
| `test-frontend` | Node 22 + npm, Playwright 1.65.1 Chromium and system libraries. |
| `test-runtime-plugins` | Python 3.11 + venv, uv 0.13.5, Node 22 + npm, Git and Bash. |
| `test-egress-proxy` | Go 1.26.10 from `environments/egress-proxy/go.mod`, Git, gcc for `go test -race`. |
| `test-browser-profile` | Go 1.26.10, Node 22 + npm, locked Playwright MCP Chromium, Python 3.11 + venv and uv 0.13.5. |
| `cli-vuln-scan` | Go 1.26.11 and `govulncheck` 1.7.0 installed by the job. |
| `cancel-fast-failure` | Bash and `gh` with Actions write permission. Only runs for a failing fast gate on a trusted PR. |
| `ci` | Python 3.11 + venv, coverage from the hashed lock, `jq`, Git, Codecov and Actions artifacts. |

`test-cli-windows` and the Windows and macOS matrix legs use their own OS.
The called workflows use the following tools and services.

| Called workflow | Additional requirements |
| --- | --- |
| Review | `gh`, Bash and a scoped Preloop machine credential on eligible PRs. |
| Discovery parity | Go 1.26.11, `sudo`, `unshare`, `ip` and `setpriv`. The image's root-owned `preloop-ci-offline` helper creates the network namespace, enables loopback and drops back to the runner UID before invoking the fixtures. |
| Windows security (Linux control jobs) | Bash and `paths-filter`. The Defender and Pester jobs require Windows. |
| Docs | Python 3.11 and the docs lock, Go 1.26.11, ShellCheck 0.11.0 and PowerShell 7.5.3 (both downloaded by the workflow). |
| Fuzz | Go 1.27.4, installed by `setup-go`, plus the Actions cache and artifact clients. |
| Browser fixture | Go 1.26.10, Node 22, Playwright Chromium, Bash and curl. |
| TOTP and flow review | Python 3.11, uv 0.13.5, Node 22, Playwright Chromium, Postgres 16 job service, private Docker for NATS. TOTP also uses Go 1.26.11. |
| Release validation | Docker and Buildx, pinned SBOM generator, Python and `gh` for the dispatch-only remote audit. |
| Upgrade acceptance | Python 3.12 and the hashed test lock. The dispatch-only rehearsal also installs Helm 3.19.0, Go 1.26.11 and kind 0.30.0 and uses Docker. |
| Claude SDK | Node 22 and the npm lock. The live test needs the separately configured provider secret. |
| CodeQL | Node 22, Go 1.26.11, Python and the CodeQL bundle downloaded by the pinned action. |
| Secret scan | Bash, curl, tar and the job's digest-checked gitleaks 8.30.1. |
| Workflow audit | Python 3.12 and zizmor from its hashed lock. |

`setup-*` actions can use the seeded toolcache or download another requested
version into the container. Each container copies the seeded Helm binaries
into its writable toolcache because `setup-helm` changes their permissions.
`setup-ci-python` builds a venv from the bundled
3.11 and refreshes pip to 25.2. The image includes `patchelf` for the fallback
in that action. Jobs install locked packages in fresh environments. Image
rebuilds use the current Ubuntu packages while explicit upstream tool versions
and image inputs are pinned in the Dockerfile and `install-tools.sh`.
User-installed Python scripts such as `mkdocs` are available on `PATH`.

## Install on a host

Use a rootful Docker daemon on a Linux x86-64 host with cgroup v2, `curl`, `jq`,
`flock` and systemd. The launcher checks the cgroup driver before registering. Docker
in rootless mode without delegated controllers can silently ignore memory and
CPU flags. Assign a unique lower-case name per host and slot, for example
`example-ci-01-1`. The systemd instance keeps that slot alive. The runner
accepts one job and deregisters, and the next invocation creates a fresh
container. The GitHub registration name is `preloop-uniform-<instance>`.

Create a fine-grained PAT from a dedicated service identity, with repository
access limited to `preloop/preloop` and repository **Administration: Read and
write**. GitHub grants Metadata read automatically. Set a short expiration
and rotate before it expires. Put the token alone in
`/etc/preloop-uniform/registration.credential`, owned by `root:root` with mode
`0600`. The launcher reads it through `LoadCredential`, uses it to mint a
short-lived registration token and passes only that token to the container on
stdin. An organization-managed GitHub App installed solely on this repository
with the same Administration permission is an alternative if the launcher is
adapted to mint short-lived installation tokens from it.

Run these commands from a reviewed checkout.

```bash
sudo install -d -m 0755 /etc/preloop-uniform
sudo install -m 0755 .github/runner-image/{launch,seed-cache}.sh /etc/preloop-uniform/
sudo install -m 0644 .github/runner-image/preloop-uniform@.service /etc/systemd/system/
sudoedit /etc/preloop-uniform/runner.env
```

Set the run summary digest and the measured host budget in `runner.env`.

```ini
RUNNER_IMAGE=ghcr.io/preloop/ci-runner@sha256:<digest>
UNIFORM_MEMORY=8g
UNIFORM_CPUS=4
UNIFORM_CPU_SHARES=1024
```

`UNIFORM_DOCKER_HOST` and `UNIFORM_NETWORK` can select an existing dedicated
Docker endpoint and network. Keep the network private to CI containers. On a
host shared with flow execution, use a lower CI CPU share (canary candidate
128) and cap runner memory. The cap covers the job and its nested containers.
On hosts whose legacy CI daemon runs rootless without controllers, provision
a separate rootful daemon with its own socket, data root and bridge. Set
`UNIFORM_DOCKER_HOST` and `UNIFORM_NETWORK` to those resources. Keep the
flow runtime and legacy socket in place during the rollout.

On an 8-core shared host start with one runner and verify flow execution
latency and pressure before adding another. On a 20-core worker start with two until
concurrent backend, browser, and build measurements justify a larger pool.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now preloop-uniform@example-ci-01-{1,2}.service
sudo journalctl -u preloop-uniform@example-ci-01-1.service
```

For a manual canary, execute the launcher on the target host with the image
already loaded and `RUNNER_IMAGE` set to its digest or local image ID. Pipe a
short-lived token directly from an authenticated operator workstation. Each
canary invocation registers one runner for one job.

```bash
set -o pipefail
image='ghcr.io/preloop/ci-runner@sha256:<digest>'
gh api -X POST repos/preloop/preloop/actions/runners/registration-token --jq .token |
  ssh ci-host.example.com "sudo env RUNNER_IMAGE='$image' /etc/preloop-uniform/launch.sh manual preloop-uniform-example-ci-01-1"
```

Share a read-only, image-specific Docker volume for the preinstalled tool
cache. Browsers remain in the shared image layers, so warming a new volume
copies only the tool cache. Each runner gets writable directories for cache
misses and a private work
area. Runner storage, nested Docker images and nested Docker volumes are
removed when the container exits. Reclaim a previous image and its named
`preloop-uniform-toolcache-<image-id>` volume after all slots have drained. A busy
runner can be interrupted by stopping its unit, so check GitHub's busy state
before maintenance. An interrupted or idle stopped runner can leave an
offline registration. Remove only that uniform registration, or allow the
same uniquely named slot to replace it on restart.



### Legacy fixture setup

The existing backend jobs call `scripts/ci_postgres.py prepare` before
initializing the database. A listening server needs the `test_user` superuser
role so migrations can create the `vector` extension in a fresh test database.
This example is for a dedicated legacy **CI fixture host**.

```bash
docker run -d --name preloop-postgres --restart unless-stopped \
  -p 127.0.0.1:5432:5432 \
  -e POSTGRES_USER=test_user -e POSTGRES_PASSWORD=test_password \
  -e POSTGRES_DB=postgres pgvector/pgvector:pg16
```

| Override | Default |
| --- | --- |
| `PRELOOP_CI_POSTGRES_HOST` | `127.0.0.1` |
| `PRELOOP_CI_POSTGRES_PORT` | `5432` |
| `PRELOOP_CI_POSTGRES_USER` | `test_user` |
| `PRELOOP_CI_POSTGRES_PASSWORD` | `test_password` |
| `PRELOOP_CI_MAINTENANCE_DB` | `postgres` |

`PGPASSWORD` also supplies the fixture password. When the configured server
refuses a connection, `prepare` starts `pgvector/pgvector:pg16` with a
job-specific name and port. With the default listening port, the fallback
binds to `15432 + shard`. If the server accepts connections but rejects the
fixture authentication, check the role, password and maintenance database
on that server. `prepare` reports the authentication error.

With the dev dependencies installed, check the fixture from a clean test shell.

```bash
export PRELOOP_DISABLE_TELEMETRY=true
export PGPASSWORD=test_password
export GITHUB_RUN_ID=1 GITHUB_RUN_ATTEMPT=1 PRELOOP_CI_SHARD=99
python scripts/ci_postgres.py prepare
python scripts/ci_postgres.py drop
```

On an existing server, `prepare` reports that it reused the listener and
created `preloop_ci_1_1_99`. `drop` removes that test database and its worker
clones. It stops the Postgres container only if this job started it. The next
job also reclaims abandoned CI databases older than six hours.

### Workspace ownership

Uniform runners create a fresh `_work` directory for each job. If a legacy
runner fails checkout because an earlier job left files owned by root, drain
that slot and restore its own `_work` directory to the runner account before
restarting the service.

## Docker isolation and trusted sources

Every runner starts a private Docker daemon in its own network namespace.
Docker publishes service ports in the runner's network namespace. Each
daemon manages its own container names, networks, images and volumes. The outer host Docker socket
is never mounted in a runner. Runner and daemon see the same filesystem paths,
so job Docker bind mounts and GitHub's service networking work together.
The launcher uses privileged Docker-in-Docker for kernel and cgroup access.
The nested daemon separates job ports and storage. Privileged containers
share the host kernel, so a compromised job can threaten the host.

The router sends only trusted sources to the private pool. GitHub's separate
approval requirement for all external contributors matters because a PR can
change its own workflow and request a runner label directly. Review such a
workflow before approving it. Keep forks and Dependabot on hosted runners,
and keep the isolated `gce-tests-only` pool out of uniform routing.

## Postgres

Add this service to `backend-fast` and `test-backend` at cutover. It runs on
both hosted and uniform runner assignments.

```yaml
services:
  postgres:
    image: pgvector/pgvector:pg16
    env:
      POSTGRES_USER: test_user
      POSTGRES_PASSWORD: test_password
      POSTGRES_DB: postgres
    ports: ['5432:5432']
    options: >-
      --health-cmd "pg_isready -U test_user"
      --health-interval 2s
      --health-timeout 5s
      --health-retries 30
```

Keep `PGPASSWORD=test_password` in the job and the existing
`scripts/ci_postgres.py prepare/drop` steps. They create and drop the job
database and its pytest worker clones. Two uniform jobs can bind 5432
concurrently because each has its own daemon and network namespace. GitHub
removes the service after the job. Container removal also clears it.

Where disk I/O slows fixture setup, test a 3 GiB tmpfs by adding
`--tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,size=3g` to the service
options. Count that storage against the runner's memory limit and size the
limit for concurrent load. A full shard filled a 1 GiB tmpfs in the canary.

While the legacy fleet is still routed, `ci.yml` uses the existing Postgres
prepare step. It reuses a listening server when present and otherwise starts
a per-job container. Complete the service conversion together with routing
cutover so older machines with host Postgres on 5432 do not receive the new
service declaration.

## Current CI operations

### Hosted control and recovery

Path detection, runner selection, shard planning and the final CI check use
GitHub-hosted `ubuntu-24.04`. On trusted first attempts, the picker samples
idle private registrations and the hosted backend queue. The snapshot can
change before assignments start. An empty inventory or a failed lookup falls
back to hosted capacity. The current controls are `CI_LOCAL_RUNNERS`,
`CI_LOCAL_PARALLELISM`, `CI_LIGHT_RUNNERS`, `CI_AWS_RUNNERS`,
`CI_AWS_MAX_SHARDS` and `CI_RUNNER_READ_TOKEN`.

- The optional light-job picker assigns idle slots to Lint & Format and CLI
  Fast after path detection. Detect changed paths itself runs on GitHub.
- The late picker considers the generated backend matrix. Only groups whose
  private-runner estimate fits the five-minute job budget can take a
  Postgres-ready local slot or use enabled AWS overflow.
- The frontend checks job can use a Chromium-ready local slot. Web Test Runner
  shards use the measured hosted profile. The remaining local slots can serve
  the browser-fixture and fuzz leaves.
- Anything without an idle slot at selection time, every picker failure,
  reruns, forks and Dependabot PRs use `ubuntu-24.04`. CI has no
  `pull_request_target` job.

When CI assigns backend work to private capacity it dispatches the bounded
hosted recovery check for eligible trusted runs. The check can retry once
when a private shard has waited unassigned for three minutes, its assigned
runner is offline or missing, or its disk reserve check fails before tests.
It retains successful jobs and reroutes the failed or cancelled jobs and
their dependents to hosted capacity. Other test failures stay visible. A
missing `CI_RUNNER_READ_TOKEN` disables offline-runner inference. A failed
API lookup stops further recovery mutations. If the bounded watch expires,
use the current routing controls to send the retry to hosted capacity.

### Backend selection and cleanup

`ci_select.py` records affected test files and the selection reason in the
`ci-selection` artifact. Security and CI paths widen the job set.
`scripts/run_backend_shard.py plan --budget` discovers test files from the
pytest configuration and packs them longest first. The plan includes a
five-minute predicted wall-time cap with allowances for setup, collection and
cleanup. Most files run whole. When a file exceeds the budget, the planner
assigns its recorded test nodes to groups and distributes unseen nodes
across those groups. Regular shards run pytest-xdist with
`--dist worksteal` and a database clone per worker. Subprocess-heavy files run
in separate serial groups. Every shard still contributes to combined coverage.
The `backend-shard-plan` artifact records assignments and predictions.

Discovery honors static `collect_ignore` and `collect_ignore_glob` declarations
in in-scope `conftest.py` files, path-qualified `norecursedirs`, and virtualenv
directories. Dynamic `pytest_ignore_collect` hooks or computed ignore lists are
unsupported because discovery runs without importing conftest code.

```bash
PRELOOP_DISABLE_TELEMETRY=true python scripts/run_backend_shard.py plan --budget \
  --durations .github/backend-shard-durations.json --out plan.json
```

In `ci.yml`, the `CI_LOCAL_SHARD_WORKERS` repository variable configures the
xdist worker count for each self-hosted backend shard. Set it to an integer
from `1` to `16`. An unset or invalid value uses `4`. Each shard caps its
worker count at the runner's available CPUs (`nproc`) and logs both counts.
Slots on the same host can still share CPUs, so tune the setting using shard
timings and host load. GitHub-hosted shards use `auto`. The separate AWS canary
uses a fixed two-worker baseline for its rollout check.

The full-suite duration job refreshes the weights from JUnit artifacts. The
coverage job combines shard reports and applies the whole-suite coverage
floor when the selection includes the full inventory. Compare setup and
queue time separately from pytest duration when adjusting host budgets.
The planner uses the newest cache entry or the committed
`.github/backend-shard-durations.json` fallback. The CI summary shows actual
pytest wall time for each group. GitHub-hosted shards use a disk-backed Docker
volume for disposable PostgreSQL fixtures, worker databases and write-ahead
logs. The persistent local server uses its existing storage.

`install-ci-python-deps` installs the hashed dependency lock into a
job-local environment with pinned uv and installs the checkout separately
with `--no-deps`. Hosted runners use an Actions cache for extracted packages.
Persistent runners keep that cache in their tool directory. Uniform runners
share the image's seeded tools and keep dependency cache writes and venvs
inside the individual container. The existing backend steps clean
`preloop-python` and `preloop-deps` from the slot's `RUNNER_TEMP` before
checkout and after artifact upload, including after a failed test.

### Frontend shard planning

The frontend planner uses `.github/frontend-browser-durations.json` to balance
the current Web Test Runner inventory across two-page browser jobs. Inspect
the plan with:

```bash
PRELOOP_DISABLE_TELEMETRY=true python3 scripts/ci_frontend_shards.py plan
```

Each browser job publishes a `frontend-browser-timings-*` artifact with
measured session seconds. The `Frontend Tests` job runs the build, static
checks, fleet map and CSP sweep. Hosted jobs cache the Chromium headless shell
for each Playwright version, distribution and architecture. Legacy private
jobs use the runner user's persistent npm and browser caches.

### Discovery and isolated fuzz tests

Linux discovery parity uses a network namespace with loopback for local
fixtures. The uniform image includes `preloop-ci-offline` for that step.
For legacy self-hosted discovery runs, install the root-owned helper and
allow the runner to invoke that helper through sudo. It sets both
`PRELOOP_DISABLE_TELEMETRY` and `PRELOOP_DISCOVERY_OFFLINE`, then drops to
the invoking UID and GID before executing the fixture.

The dedicated `gce-tests-only` pool accepts the `fuzz.yml` manual dispatch
with `execution_host_tests: true`. It runs a restricted Kubernetes pod per
assignment, with a new workspace and a reduced fuzz budget. The CI picker
excludes that pool, including when a registration carries other labels.

### CI token permissions and Scorecard

The hosted recovery workflow's trusted job receives `actions: write` for
cancel and retry and `pull-requests: read` for current-head verification. It
checks out recovery code pinned to the workflow commit. Closed-PR cancellation
also needs job-scoped Actions write. Scorecard may flag these grants. The
tag-only release job's Contents write grant is used to create the release
draft and upload verified assets. VirusTotal submission uses Contents read.

## Cutover and rollback

1. Wait for the hosted-first routing PR to merge. Verify GitHub's outside
   contributor approval and the trusted-source checks before serving jobs.
2. Publish the runner image. Start canaries beside the old slots with the
   new label. Check both fixed-port services under parallel load, test suites,
   runner deregistration, disk use, memory peak and CPU, I/O and memory PSI.
   Use `/proc/pressure/{cpu,io,memory}` on the host and the corresponding
   `*.pressure` files plus `memory.peak` inside each Docker cgroup. On a shared
   host correlate the measurements with flow execution latency under load.
3. In the merged router set the private runner selector to
   `UNIFORM='["self-hosted","Linux","X64","preloop-ci-uniform"]'`. The
   routing branch still counts overlapping general, local, PostgreSQL, Chromium
   and AWS pools independently. Replace those inventory and queue counters
   with one `count_runners "$UNIFORM"` inventory and subtract pending
   `preloop-ci-uniform` jobs once. Use that same count and label for all spill
   routes, decrement it by job count (two for fuzz), and preserve the hosted
   retry and trust gate. Coordinate the Postgres services in the same cutover.
   Use the existing `CI_LOCAL_SHARD_WORKERS` setting and verify the effective
   worker count under load. Serial groups still run with one worker.
4. Observe a complete trusted CI run, then drain the old slots before stopping
   their runner services. Inventory the live legacy registrations before
   draining `deb1` through `deb12` on the local VM and the six
   `preloop-ci-general` runners on the execution fleet in measured
   batches. Stop at each host's observed headroom, regardless of how many
   legacy registrations were present. Leave `gce-tests-only` alone. After the
   rollback window remove the old registrations and retire `preloop-ci-local`,
   `preloop-ci-postgres`, `preloop-ci-browser`, `preloop-ci-general`,
   `preloop-ci-aws` and `aws` from CI routing. Retain the old services and
   Postgres until the rollback window closes.
5. For rollback, revert the router and Postgres service declarations together.
   Restore the previous worker setting if it was tuned at cutover. Re-enable
   the retained legacy services, route new jobs to the hosted fallback while
   private capacity comes back and drain the uniform units. Stop and disable
   the uniform units after their jobs finish. For an image-only regression,
   restore the previous digest and restart idle uniform slots one at a time.

The spot AMI follow-up is in `infra/ci-autoscale/image/` in the Enterprise
`preloop-ee` repository. Provision
Docker and cgroup v2, remove custom runner/tool/browser/Postgres installation,
install the launcher and unit, and pull the same `ghcr.io/preloop/ci-runner`
digest. Set a unique instance/slot suffix, pass the repository-scoped
registration credential from the fleet's secret store, and keep spot
termination handling and hosted recovery. Bake or pre-pull the image by digest
for startup speed. No EE image has to be rebuilt to validate the OSS canary.
