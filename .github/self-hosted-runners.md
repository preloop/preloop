# Private GitHub Actions runners

The uniform runner image runs on Linux x86-64 Docker hosts. Each registration
includes `preloop-ci-uniform` and GitHub's automatic `self-hosted`, `Linux`
and `X64` labels. Set pool capability labels in the host configuration. Keep GitHub-hosted labels such as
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
| `pick-runner` | Git, Bash, `curl`, `jq`, coreutils `timeout`, Actions REST API. |
| `requirements-resolve` | Python 3.11 + venv and pip 25.2, hash-pinned locks, `jq`, Docker CLI for changed image recipes on PRs. |
| `lint` | Python 3.11 + venv, uv 0.13.5, hash-pinned lint/test tools, Node 22 + npm, Git and pre-commit hook toolchains. |
| `backend-fast` | Python 3.11 + venv, uv 0.13.5, locked dependencies and Postgres 16 with pgvector. |
| `cli-fast` | Go 1.26.11 from `cli/go.mod`, Git, C toolchain for cgo. |
| `test-cli-linux` | Go 1.26.11, Git, C toolchain, curl and Bash for installer fixtures. |
| `fast` | Python standard library. |
| `recover-capacity` | Bash, `curl`, `jq`, grep and Actions write permission. Only runs when recovery is required. |
| `helm-lint` | Helm 3.19.0, POSIX shell, Python 3.11 + venv, uv 0.13.5, Docker for the nginx smoke test. |
| `backend-plan` | Python, Git, Actions cache and artifacts. |
| `test-backend` | Python 3.11 + venv, uv 0.13.5, Postgres 16 + pgvector, Go 1.26.11 for CLI integration fixtures, local Docker and artifact tools. The serial group stays serial. |
| `backend-durations` | Python, JUnit artifacts and Actions cache. |
| `test-frontend` | Node 22 + npm, Playwright 1.65.1 Chromium and system libraries. |
| `test-runtime-plugins` | Python 3.11 + venv, uv 0.13.5, Node 22 + npm, Git and Bash. |
| `test-egress-proxy` | Go 1.26.10 from `environments/egress-proxy/go.mod`, Git, gcc for `go test -race`. |
| `test-browser-profile` | Go 1.26.10, Node 22 + npm, locked Playwright MCP Chromium, Python 3.11 + venv and uv 0.13.5. |
| `cli-vuln-scan` | Go 1.26.11 and `govulncheck` 1.7.0 installed by the job. |
| `cancel-fast-failure` | Bash and `curl` with Actions write permission. Only runs for a failing fast gate on a trusted PR. |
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
UNIFORM_LABELS=preloop-ci-uniform,preloop-ci-local,preloop-ci-postgres,preloop-ci-browser
```

Check [the picker](scripts/pick-runners.sh) on `main` for current labels.
The example advertises the local pool and its Postgres and Chromium capabilities.
For a general-pool host set `UNIFORM_LABELS=preloop-ci-uniform,preloop-ci-general`.
Advertise capabilities after verification. A pinned local `sha256:<image-id>`
also works for a locally built release candidate. Preload it on the target host
before enabling a unit. The launcher can pull only a pinned registry digest.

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



### Measure and cut over a local pool

Check the current runner list and local worker processes before stopping each
batch. Let active jobs finish and keep the legacy directories and registrations
for rollback. Disable the drained legacy units in batches of three. Start with
six uniform units capped at three CPUs and 8 GiB apiece.

Use **Uniform runner image** → **Run workflow** with `capacity_test=true` to
compare matched GitHub-hosted and uniform workloads for the same commit. The
run exercises the normal backend shard runner, CLI Fast and the browser fixture
on both pools. Measure `some avg60` in `/proc/pressure/cpu` while the local jobs
overlap. Compare each pair's execution time from job start through completion
and record the peak PSI, job durations and run URL. Try another slot only when
PSI stays under 25%, every local job passes within 115% of its hosted peer,
and the host has room for another slot's memory limit. If these conditions fail,
drain the uniform slots and restore the old pool. Match `CI_LOCAL_PARALLELISM`
to the validated slot count.

On a shared execution host compare the flow runtime's baseline and canary CPU,
memory, PSI and completion latency before replacing general-pool capacity.
The runner daemon and containers should use the existing lower-priority CI
slice and fit within its memory budget. Keep the general pool available while
draining.

After checking that the uniform slots are idle, roll back in one command.
Substitute the corresponding unit names for the host.

```bash
sudo systemctl disable --now preloop-uniform@example-ci-01-{1..6}.service && \
  sudo systemctl enable --now actions.runner.example-repo.example-slot{1..12}.service
```

### Runner watchdog

Install Python 3.11 or later and the distribution-provided system utilities
before enabling the timer. The watchdog uses the explicitly configured CI
units, Docker endpoint and optional fixture containers. Its GitHub credential
defaults to the existing runner registration credential and stays out of
command arguments, logs and samples. The watchdog polls GitHub once every
five minutes for its first page of runners and uses the same response for the
network and clock checks. Only explicit offline registrations are eligible for
a restart. A GitHub API rejection such as a rate limit is reported separately
from an HTTPS transport failure. At larger inventory sizes a registration beyond the first page
requires operator investigation.

```bash
sudo install -d -m 0755 /etc/ci-runner-watchdog
sudo install -m 0644 .github/runner-image/{watchdog,watchdog_common}.py /etc/ci-runner-watchdog/
sudo install -m 0644 .github/runner-image/ci-runner-watchdog.{service,timer} /etc/systemd/system/
sudoedit /etc/ci-runner-watchdog/config.json
sudo /usr/bin/python3 -B /etc/ci-runner-watchdog/watchdog.py /etc/ci-runner-watchdog/config.json --dry-run
sudo systemctl daemon-reload
sudo systemctl enable --now ci-runner-watchdog.timer
```

Example for a legacy CI host with a dedicated Docker daemon and test fixtures.

```json
{
  "runners": ["actions.runner.example-repo.example-slot1.service"],
  "work_paths": {"/srv/ci/slot1/_work": "github-runner"},
  "docker_unit": "docker.service",
  "postgres": {"5432": "example-postgres-a", "5433": "example-postgres-b"},
  "free_percent": 20,
  "inode_free_percent": 15
}
```

List each managed unit in `runners`. Disabled and masked units are outside the
watchdog's desired pool. For uniform runners list the `preloop-uniform@…`
units and point `work_paths` at the Docker data mount if it is separate from
root. An empty username selects a root write probe. Set `docker_args` to the CI
Docker socket arguments when necessary. Use `prune_command` to invoke the
host's existing cleanup as a list of executable and arguments. Omit
`postgres` on hosts that lack persistent CI fixtures. Set `trim` to false
only for storage that does not support or need discard.

The timer runs every minute. A missing Worker needs three minutes of
consecutive evidence. An existing Worker needs fifteen minutes without CPU
or log progress. If Docker cannot inspect an active uniform slot, its daemon
restart requires at least three minutes of outage and a fresh host process
snapshot with no Runner.Worker. The retry budget is three attempts per repair
kind per hour, including failures. Filesystem failures fence the observed idle or dead
runners and cause a nonzero exit if the filesystem remains unhealthy. A
live Worker defers fencing until its job ends or the Worker exits. The guest
watchdog attempts a remount and leaves filesystem checks to the exterior
watchdog. Use `journalctl -u ci-runner-watchdog.service` for action outcomes.

Add `/run/ci-runner-watchdog` as a node_exporter textfile directory or symlink
`/run/ci-runner-watchdog/guest.prom` into the existing textfile directory.
The watchdog writes `ci_runner_watchdog_*` samples atomically to the runtime
directory and keeps its repair budget under `/var/lib/ci-runner-watchdog`.
The runtime directory also carries the fence and unhealthy status when root
is read-only. For rollback, disable the timer, stop the watchdog service after
any current action ends, remove the installed service, timer and scripts,
and remove the exporter directory argument or symlink added at install.
Keep the state directory if the watchdog will be reinstalled.

### Incus host watchdog

Install the exterior watchdog as the unprivileged user who already has access
to the local Incus socket. Check `loginctl show-user "$USER" -p Linger`.
An administrator needs to enable lingering if this user timer must run while
logged out and lingering is currently disabled. Use the existing local Incus
installation at `/usr/bin/incus`.

```bash
install -d ~/.local/lib/ci-runner-watchdog ~/.config/systemd/user
install -m 0755 .github/runner-image/incus-watchdog.py ~/.local/lib/ci-runner-watchdog/
install -m 0644 .github/runner-image/watchdog_common.py ~/.local/lib/ci-runner-watchdog/
install -m 0644 .github/runner-image/ci-runner-vm-watchdog@.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ci-runner-vm-watchdog@example-runner.timer
```

This example uses storage pool `default`. The timer warns at 80% of volume
quota and attempts a guest trim at 85%. All exterior repairs share one
attempt in six hours. A stopped VM can be started. An agent outage is
reported when the watchdog cannot establish that the VM and its jobs are
safe to restart. The `guest_watchdog_stale` check reports a missing or stale
guest sample once the VM has been up five minutes. Read-only recovery requires
a fresh guest fence, a normal stop/start, and a second check of the root mount.
When the mount is still read-only ext4, the watchdog runs `e2fsck -p`, reboots
and trims.
Place an `inhibit` file in the timer's state directory **before** scheduled
maintenance or storage recovery, or disable the timer. The timer never
changes Incus device settings or quotas.

Add `~/.local/state/ci-runner-vm-watchdog-example-runner` to the host's
node_exporter textfile directories and inspect
`journalctl --user -u ci-runner-vm-watchdog@example-runner.service`.
Use the user state directory as the final positional argument to
`incus-watchdog.py default example-runner STATE_DIR --dry-run` for a probe.
For rollback, disable the user timer, remove the two user units and scripts,
reload systemd and remove the exporter textfile argument.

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

### Routing

GitHub fixes a job's `runs-on` when the job is created; a job queued for a
hosted runner never moves to a private one. So `.github/scripts/pick-runners.sh`
decides up front, per job, from one snapshot. It is covered by
`backend/tests/test_github_ci_self_hosted_runner.py`.
The picker classifies runners by their labels.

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
     Egress Proxy stays hosted: its race detector needs a C compiler. The
     execution hosts also run flow executions, which keep priority, so the
     local pool comes first. One idle general runner is left for the control
     jobs of other runs.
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

Private routing is available to trusted sources: pushes, the main nightly
schedule and same-repository pull requests opened by anyone other than
Dependabot. Fork and Dependabot pull requests, merge-queue and manual runs
stay hosted. On a trusted rerun, Detect changed paths starts hosted. The
pickers can route downstream jobs to private runners if the previous attempt
had zero failed, timed-out or cancelled jobs assigned to private runners.
If the previous attempt's jobs are unavailable, the pickers use hosted.
Jobs reusing a picker output from an earlier attempt also use hosted.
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
| `CI_PRIVATE_SHARD_RATE` | Private throughput in timed test case-seconds per wall second (finite, at least 0.01, default 0.25). |
| `CI_PRIVATE_SHARD_OVERHEAD` | Fixed seconds reserved for private shard setup and teardown (finite, nonnegative, default 110). |
| `CI_RERUN_RUNNERS=hosted` | Force all rerun jobs to hosted runners. |
| `CI_AWS_RUNNERS`, `CI_AWS_MAX_SHARDS` | [AWS Spot pool](#aws-spot-pool-preloop-ci-aws). |

If the general pool goes offline while a run's Detect changed paths is queued
on it, that job waits for a runner. Set `CI_CONTROL_RUNNERS=hosted`, cancel
the run and rerun it.

### Legacy private pools

#### Local pool (`preloop-ci-local`)

A Debian 12 VM hosts the deb runner slots, labelled `self-hosted`, `Linux`,
`X64` and `preloop-ci-local`. Slots that passed the Postgres and Chromium
checks also carry `preloop-ci-postgres` and `preloop-ci-browser`. Do not add
slots without measuring: more registrations on the same VM make every job on
it slower. `CI_LOCAL_PARALLELISM` caps busy plus newly assigned slots.

When local runners are online but none carries `preloop-ci-postgres` (or
`preloop-ci-browser`), the picker emits a warning annotation and a summary
line instead of quietly routing those jobs hosted.

Each slot reads its Postgres port from the runner environment
(`PRELOOP_CI_POSTGRES_PORT`, default 5432), so slots on one VM can use
different servers; neither the workflow nor the picker assumes a port.

#### AWS Spot pool (`preloop-ci-aws`)

The pool is **off** by default. The repository variable `CI_AWS_RUNNERS=true`
turns it on for trusted sources under the same rerun policy as the local
pool. Backend spillover is available only on first attempts. When on:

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
- when hosted and local slots are unavailable, browser profile and
  browser-fixture can use an idle AWS Chromium runner, and fuzz can use two
  idle AWS runners. The docs leaf stays hosted;
- backend shards queued on the pool are watched by hosted recovery. A queued
  AWS shard gets three minutes from job creation to start. With no other
  failure, recovery then cancels the run and retries it hosted. If another
  test has already failed, recovery cancels only the stalled run and leaves
  that failure for investigation, with no hosted retry.

#### General pool (`preloop-ci-general`)

General runners take the control jobs and, when hosted is full and the local
pool has no idle slot, light Linux jobs. Control jobs pick any online general runner,
not only an idle one: they take seconds, and light jobs leave one general
runner idle for them, so a busy pool delays them briefly at most.

The general pool uses `curl` or `scripts/ci_control.py` for Actions API calls
because some runners lack `gh`. The current workflow routes Postgres jobs to
other pools. The previous `CI_SELF_HOSTED_BOOTSTRAP` and
`CI_SELF_HOSTED_TESTS` settings have no effect.

### Hosted recovery

When CI assigns backend work to private capacity, it dispatches the bounded
hosted recovery check for eligible trusted PRs, pushes to `main` and the main
nightly. The check can watch for up to 30 minutes and retry once when a
private shard has waited unassigned for three minutes, its assigned runner
is offline or missing, or its disk reserve check fails before tests. It
retains successful jobs and reroutes failed or cancelled jobs and their
dependents to hosted capacity. Other test failures stay visible. A missing
`CI_RUNNER_READ_TOKEN` disables offline-runner inference. A failed API lookup
stops further recovery mutations. If the bounded watch expires or recovery
fails, set `CI_LOCAL_RUNNERS=false`, cancel the stalled run, and rerun it
manually on hosted capacity.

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
The plan and picker summaries report how many groups fit the private budget.
The picker warns when zero groups fit despite idle Postgres-capable runners.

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
The pool shares an execution host with general runners. Its registrations
add no CPU capacity to the general pool.

### CI token permissions and Scorecard

The hosted recovery workflow's trusted job receives `actions: write` for
cancel and retry and `pull-requests: read` for current-head verification. It
checks out recovery code pinned to the workflow commit. Closed-PR cancellation
also needs job-scoped Actions write. Scorecard may flag these grants. The
tag-only release job's Contents write grant is used to create the release
draft and upload verified assets. VirusTotal submission uses Contents read.

## Cutover and rollback

1. Verify the current routing, GitHub's outside contributor approval and
   the trusted-source checks before serving jobs.
2. Publish the runner image. Start canaries beside the old slots with the
   new label. Check both fixed-port services under parallel load, test suites,
   runner deregistration, disk use, memory peak and CPU, I/O and memory PSI.
   Use `/proc/pressure/{cpu,io,memory}` on the host and the corresponding
   `*.pressure` files plus `memory.peak` inside each Docker cgroup. On a shared
   host correlate the measurements with flow execution latency under load.
3. In the merged router set the private runner selector to
   `UNIFORM='["self-hosted","Linux","X64","preloop-ci-uniform"]'`. The
   current picker counts overlapping general, local, PostgreSQL, Chromium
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
