# Private GitHub Actions runners

The uniform runner image runs on Linux x86-64 Docker hosts. Each registration
includes `preloop-ci-uniform` and GitHub's automatic `self-hosted`, `Linux`
and `X64` labels. Set `UNIFORM_POOL` in the host configuration to add the
common routing label and one pool label. Keep GitHub-hosted labels such as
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
3.12.3, Node 22.23.5, npm 10.9.9, Go 1.26.12, Helm 3.19.0, GitHub CLI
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
| `pick-runner` | Git, Bash, `curl`, `jq`, coreutils `timeout`, Actions REST API. |
| `requirements-resolve` | Python 3.11 + venv and pip 25.2, hash-pinned locks, `jq`, Docker CLI for changed image recipes on PRs. |
| `lint` | Python 3.11 + venv, uv 0.13.5, hash-pinned lint/test tools, Node 22 + npm, Git and pre-commit hook toolchains. |
| `backend-fast` | Python 3.11 + venv, uv 0.13.5, locked dependencies and Postgres 16 with pgvector. |
| `cli-fast` | Go 1.26.12 from `cli/go.mod`, Git, C toolchain for cgo. |
| `test-cli-linux` | Go 1.26.12, Git, C toolchain, curl and Bash for installer fixtures. |
| `helm-lint` | Helm 3.19.0, POSIX shell, Python 3.11 + venv, uv 0.13.5, Docker for the nginx smoke test. |
| `backend-plan` | Python, Git, Actions cache and artifacts. |
| `test-backend` | Python 3.11 + venv, uv 0.13.5, Postgres 16 + pgvector, Go 1.26.12 for CLI integration fixtures, local Docker and artifact tools. The serial group stays serial. |
| `test-frontend` | Node 22 + npm, Playwright 1.65.1 Chromium and system libraries. |
| `test-runtime-plugins` | Python 3.11 + venv, uv 0.13.5, Node 22 + npm, Git and Bash. |
| `test-egress-proxy` | Go 1.26.12 from `environments/egress-proxy/go.mod`, Git, gcc for `go test -race`. |
| `test-browser-profile` | Go 1.26.12, Node 22 + npm, locked Playwright MCP Chromium, Python 3.11 + venv and uv 0.13.5. |
| `cli-vuln-scan` | Go 1.26.12 and `govulncheck` 1.7.0 installed by the job. |

The nightly dispatch runs both Windows CLI shards, the Windows discovery
parity leg, and the Windows Defender and Pester checks (with a fresh-runner
retry for infrastructure failures). The Linux and macOS discovery legs
still run when selected by the regular CI path filters. On version tags,
the release workflow scans the finalized Windows executables with Defender.
A passing scan is required for final tags. Prerelease scans may fail without
blocking publication.

The called workflows use the following tools and services.

| Called workflow | Additional requirements |
| --- | --- |
| Review | `gh`, Bash and a scoped Preloop machine credential on eligible PRs. |
| Discovery parity | Go 1.26.12, `sudo`, `unshare`, `ip` and `setpriv`. The image's root-owned `preloop-ci-offline` helper creates the network namespace, enables loopback and drops back to the runner UID before invoking the fixtures. |
| Windows security (Linux control jobs) | Bash and `paths-filter`. The Defender and Pester jobs require Windows. |
| Docs | Python 3.11 and the docs lock, Go 1.26.12, ShellCheck 0.11.0 and PowerShell 7.5.3 (both downloaded by the workflow). |
| Fuzz | Go 1.27.4, installed by `setup-go`, plus the Actions cache and artifact clients. |
| Browser fixture | Go 1.26.12, Node 22, Playwright Chromium, Bash and curl. |
| TOTP and flow review | Python 3.11, uv 0.13.5, Node 22, Playwright Chromium, Postgres 16 job service, private Docker for NATS. TOTP also uses Go 1.26.12. |
| Release validation | Docker and Buildx, pinned SBOM generator, Python and `gh` for the dispatch-only remote audit. |
| Upgrade acceptance | Python 3.12 and the hashed test lock. The dispatch-only rehearsal also installs Helm 3.19.0, Go 1.26.12 and kind 0.30.0 and uses Docker. |
| Claude SDK | Node 22 and the npm lock. The live test needs the separately configured provider secret. |
| CodeQL | Node 22, Go 1.26.12, Python and the CodeQL bundle downloaded by the pinned action. |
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
UNIFORM_POOL=dip
UNIFORM_LABELS=preloop-ci-uniform,preloop-ci-local,preloop-ci-postgres,preloop-ci-browser
# Optional, see "Serving some runs first".
UNIFORM_RUN_SLOTS=60
UNIFORM_FOCUS_URL=http://queue.example.internal/focus
```

Check [the picker](scripts/pick-runners.sh) on `main` for current labels.
The example advertises the local pool and its Postgres and Chromium capabilities.
For an AWS execution host set `UNIFORM_POOL=aws`. Preserve its existing
`UNIFORM_LABELS` during rollout. The launcher appends `preloop-ci` and the
selected pool label at every registration. An unset `UNIFORM_POOL` keeps a
canary outside the shared CI pool.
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

Backend CI jobs each get a disposable `pgvector/pgvector:pg16` service.
GitHub Actions assigns a free host port and passes it to
`scripts/ci_postgres.py prepare` through `PRELOOP_CI_POSTGRES_PORT`.
The service health check waits for PostgreSQL, and the shared prepare and
drop steps create and remove the job database and its pytest worker clones.
Concurrent jobs have independent connection budgets. This works on both
shared-Docker native runners and uniform runners with a private Docker
daemon. Reserve enough disk space for per-job PostgreSQL fixtures.

Legacy workflows can still use the helper with a configured listening
server or its Docker fallback. Keep those services available through the
rollback window.

## Current CI operations

### Routing

GitHub resolves `runs-on` when a job is created. The picker takes a fresh
snapshot for the initial checks, for the backend and frontend matrices when
their plans are ready, and for jobs released by CI Fast. Each job or matrix
leg spends one slot from its batch's capacity. The snapshot is shared through
job outputs. Concurrent workflows can observe the same slot and race for it.
GitHub can reuse those outputs when a retry skips a successful picker.

1. Use `ubuntu-24.04` while the repository has room under `CI_HOSTED_MAX`
   (default 20, the existing hosted concurrency allowance). The estimate
   includes queued and running hosted Linux, Windows and macOS jobs from all
   workflows in this repository. If other repositories share the allowance,
   set the variable to the budget available to this repository.
2. Send trusted Linux overflow to `[self-hosted, preloop-ci]`. Any compatible
   fixed runner can pick it up. The shared autoscaler accounts for idle
   capacity before adding AWS instances. Pool labels identify registrations
   for operations only. Requiring one in a job would strand it if that pool
   disappeared between picking and assignment.
3. On subsequent attempts, consume no cached private routes. Linux jobs use
   `ubuntu-24.04` even when GitHub skips a previously successful picker.

The initial path check, backend shard planner and matrix runner picker run
in sequence on hosted Ubuntu. The initial snapshot already counts the path
check. Its successors can use the slot it releases, so the batch does not
reserve two more slots for planning. GitHub does not guarantee a free slot
when the next job starts. Test matrices still use the fresh picker snapshot.

### Serving some runs first

GitHub does not document which waiting job a free runner receives, and it is not
the oldest: with many open runs, every run gets a few machines and none finishes.
Runs can carry a label that tells them apart, so that a runner can prefer some.

- With the repository variable `CI_RUN_SLOTS` set to 1–80, the picker adds
  `ci-slot-NN` to private routes, where `NN` is the CI run number modulo that
  count. Two open runs share a slot only when they are that many runs apart, and
  then they are served together. Unset or invalid, the labels stay as they were.
- `UNIFORM_RUN_SLOTS` with the same count makes the launcher register every slot.
  Such a runner takes any job, as before.
- `UNIFORM_FOCUS_URL` names a small private document with the runs to serve first:
  one line, the Unix time it was written followed by two-digit slots. The launcher
  reads it once per registration and then registers only those slots. A document
  that is unreachable, malformed, empty or older than five minutes means every slot.
- If a runner with a preference is still idle after two minutes, its own launcher
  adds the other slots, and retries every minute while GitHub's API fails.

So nothing depends on the program that writes the document. The slot is not a
permission: the picker adds it only where it already chose a private route, and
a runner has no more rights with it. Whatever orders the runs must take it from
data outsiders cannot set, such as labels, which need triage access.

Set the variable last. A job with a slot waits for a runner that has it, so first
register every `preloop-ci` runner with all slots, including autoscaled ones, and
add them to persistent registrations through the API. To go back, clear the
variable and keep the slots registered until no waiting job asks for one.

### Retired labels

Some older PRs still request `preloop-ci-light`. Keep that legacy label
until no open PR uses the old picker.

The current GitHub Free plan allows 20 concurrent standard hosted jobs,
including up to five macOS jobs. Grant a dedicated GitHub App repository
Actions read and install it on this repository only. Store the App PEM as
`CI_ROUTER_APP_PRIVATE_KEY`, then set `CI_ROUTER_APP_CLIENT_ID` to the App's
client ID. The picker requests a repository-scoped token on trusted events.
If a mint attempt fails, CI emits a warning and takes the snapshot using
the workflow's repository token. For offline detection,
configure `CI_RUNNER_READ_TOKEN` with repository Administration read
permission for the hosted recovery workflow.

The shared AWS autoscaler monitors GitHub's `workflow_job: queued` events
for the common label pair and pending GitLab jobs that match the shared
runner tags. It adds capacity when eligible demand is waiting and no fixed
runner can take it, then scales in idle AWS capacity. Burst instances
register on both forges. The external controller checks that work is still
pending before provisioning and deduplicates events by forge and job ID.

The picker uses the App installation token when available and the workflow
token otherwise. GitHub's REST API exposes job labels per run, so the estimate
reads up to 16 runs' job pages once per batch. An unavailable job page
leaves a partial sample, and the picker allocates hosted slots from the
demand it could observe. If the hosted demand lookup fails, the picker keeps
the configured allowance and routes all Linux jobs to hosted Ubuntu.
Only a successful hosted snapshot enables the shared private queue.
Use the organization Actions usage view during
sustained queue pressure to verify the default allowance.

Trusted pushes, dispatches on main and same-repository pull requests
excluding Dependabot can route privately. Forks, Dependabot, merge queue
and dispatches on other refs use hosted capacity. The initial selector and fixed control
jobs always run on GitHub-hosted Ubuntu. Windows installers, Defender and Pester tests,
and Windows and macOS parity legs need their corresponding operating systems.

The tests-only rerun that follows approval of a dependency or CI change picks fresh routes
for its backend shards, so they can use the private pool like a first attempt.
Retries of failed jobs, and full reruns, use hosted runners. JavaScript and Python CodeQL
always run hosted: on the shared local runners JavaScript queries run out of
memory, and Python reaches the 10-minute job limit.

### Main and nightly CI

A main push starts a hosted settle job in `ci.yml`. It waits at least
`CI_MAIN_SETTLE_MINUTES` minutes after the latest push (default 15, range
1–60) and checks that no other main CI workload is active. A newer push
supersedes the previous waiter. The new waiter cancels an older executing
main push unless at least 70% of its workload jobs have finished with no
failures. The progress calculation excludes skipped jobs and waits for
matrix sizes to be visible. An older run that is allowed to finish, or an
active manual or nightly run on main, keeps the new workload waiting.
Secret Scan checks every push so a committed credential can be reported
immediately. Scorecard publishes supply-chain findings on each push.
CodeQL, workflow audit and matching Claude organization plugin tests wait
for settled main CI.

The selector diffs the entire batch against the last successful main push
in its ancestry. It selects the full inventory when no green ancestor can be
verified. Pull requests, including stacked ones, run the tests selected from
their own diff plus smoke tests and the whole-codebase checks listed as
`GUARDS` in `scripts/ci_select.py`. Approval requests a full backend run on the
PR merge candidate only for changes that match `approval_full` in
`.github/ci-policy.json` (dependencies, CI and the shared test setup), unless a
maintainer has opted in to automatic merge below. Migrations, `config.py` and
nested `conftest.py` files are not in that list, although main runs the whole
inventory for them: a problem outside the selected tests shows up on main, not
at approval. Add `ci:full` to run every
test on any other PR. Main can reuse its backend results when the GitHub job history
proves every shard passed on the same merged tree. When the input
tree differs, main uses transitive backend impact, including all direct PR
matches. Changes to migrations keep whole-inventory selection because the test
database runs every migration and schema changes can affect implicit ORM use.

Schedule the nightly externally once per UTC day. With Actions write access
on this repository, dispatch the single nightly entry point:

```bash
gh workflow run ci.yml --repo preloop/preloop --ref main -f tier=nightly
```

The GitHub cron workflow is retired. A deliberate manual dispatch can use
the same command. A normal full manual dispatch uses `tier=full`.

### Test and runner retries

Backend pytest, Go CLI and egress tests, and frontend browser suites retry
failed test cases once. A recovered flake appears as a warning annotation and
in the job summary. Browser sessions that fail to load before running a test
get one new session. Build, lint, formatting and type-check commands execute
once. A persistent test failure keeps its failing status.

For infrastructure failures before the run finishes, configure the GitHub
App webhook receiver to subscribe to `workflow_job` and forward completed
failed jobs as repository dispatch event `ci-infrastructure-job-failed`.
Include numeric `run_id` and `job_id` fields in `client_payload`. The
default-branch listener verifies the job belongs to the current trusted
first attempt, or to a tests-only approval rerun with an unfinished private
backend shard, and checks the live Actions job metadata for infrastructure
failure before canceling. Forks, Dependabot, superseded runs and further
attempts cannot trigger recovery. Test, lint and build failures do not
provide evidence for early cancellation.

Recovery runs on hosted capacity to remain independent of private
runner availability. The completed-run listener also recovers a disk reserve,
service startup or runner loss failure of the first attempt or the approval
rerun. Nothing waits on a hosted runner while a run is still queued or
executing: that watch held one for up to 30 minutes per run and in 95 watches
never requested a retry. A lost runner is therefore handled when GitHub or the
job's time limit ends the job. Normal queueing on shared pool labels is left for the runners and
autoscaler. A recovery first waits for cancellation, then calls
`rerun-failed-jobs` once. Jobs that already passed are kept. Jobs interrupted
by cancellation lose their progress. A dispatched recovery defers to the
completion listener during active review submission. A canceled private job with a
step still running and an offline runner can qualify on a failed run.
If GitHub marks the workflow canceled too, every canceled job must
also have a GitHub Checks timeout annotation. Manual cancellations stay canceled.
A missing `CI_RUNNER_READ_TOKEN` disables offline-runner inference.

### Backend selection and cleanup

`ci_select.py` records affected test files and the selection reason in the
`ci-selection` artifact. Security and CI paths widen the job set.
`scripts/run_backend_shard.py plan --budget` discovers test files from the
pytest configuration and packs them longest first. A pull request push plans
each shard to at most nine minutes (`JOB_BUDGET`), with allowances for setup,
collection and cleanup. The whole suite uses fewer, longer shards
(`FULL_JOB_BUDGET`), because setup took longer than the tests when it was split
into 172 jobs. Most files run whole. When a file exceeds the budget, the planner
assigns its recorded test nodes to groups and distributes unseen nodes
across those groups. Regular shards run pytest-xdist with
`--dist worksteal` and a database clone per worker. Subprocess-heavy files run
in separate serial groups. Every shard still contributes to combined coverage.
The `backend-shard-plan` artifact records assignments and predictions.
Every group can use any CI pool.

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
timings and host load. GitHub-hosted shards use `auto`. The separate private backend canary
uses a fixed two-worker baseline for its rollout check.

The full-suite duration job refreshes the weights from JUnit artifacts. The
coverage job combines shard reports and applies the whole-suite coverage
floor when the selection includes the full inventory. Compare setup and
queue time separately from pytest duration when adjusting host budgets.
The planner uses the newest cache entry or the committed
`.github/backend-shard-durations.json` fallback. The CI summary shows actual
pytest wall time for each group. Backend shards use disposable PostgreSQL services for fixtures, worker
databases and write-ahead logs.

The `backend-schema` job runs the migrations once and uploads a dump of the
empty schema. It is cached by the content of everything `init_db.py` reads, so
most runs only copy it. Each shard loads the dump into its own PostgreSQL
service. Backend Fast starts in parallel and checks for the same run's
artifact after test selection and fixture setup. It never waits for the
producer to finish. Both Fast and shards migrate locally if the dump is
missing or cannot be restored.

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
checks and fleet map, and two `Frontend Tests (CSP)` jobs run the CSP specs.
They always use hosted runners because the sweep usually passes the job's
10-minute limit on the private AWS runners.
Hosted jobs cache the Chromium headless shell
for each Playwright version, distribution and architecture. Legacy private
jobs use the runner user's persistent npm and browser caches.

### Discovery and isolated fuzz tests

Linux discovery parity uses a network namespace with loopback for local
fixtures. The uniform image includes `preloop-ci-offline` for that step.
For legacy self-hosted discovery runs, install the root-owned helper and
allow the runner to invoke that helper through sudo. It sets both
`PRELOOP_DISABLE_TELEMETRY` and `PRELOOP_DISCOVERY_OFFLINE`, then drops to
the invoking UID and GID before executing the fixture.

The `fuzz.yml` manual dispatch with `execution_host_tests: true` runs a
reduced fuzz budget on the shared private queue. Keep isolated runner
registrations without `preloop-ci` outside that queue.

### CI token permissions and Scorecard

The hosted recovery workflow's trusted job receives `actions: write` for
cancel and retry and `pull-requests: read` for current-head verification. It
checks out recovery code pinned to the workflow commit. Closed-PR cancellation
also needs job-scoped Actions write. Scorecard may flag these grants. The
tag-only release job's Contents write grant is used to create the release
draft and upload verified assets. VirusTotal submission uses Contents read.

## Cutover and rollback

1. Verify GitHub's outside contributor approval and the trusted-source
   checks before serving jobs.
2. Validate every slot with PostgreSQL, Chromium, cgo, Docker and the parity
   namespace helper. Run equivalent jobs under parallel load before adding
   slots. Check disk use, memory peak, runner deregistration and CPU, I/O
   and memory pressure. On shared hosts correlate pressure with flow
   execution latency.
3. Preserve the legacy labels through the rollback window. Add `preloop-ci`
   and the matching pool label to persistent runners. Set `UNIFORM_POOL`
   on ephemeral launchers and verify the labels after re-registration.
   Coordinate the ASG controller's queued-job filter and launch labels
   with the routing release.
4. Observe a complete trusted CI run, including overflow, before retiring
   any legacy registration. Drain obsolete slots before stopping them.
   Leave isolated registrations outside the shared queue.
5. For rollback, revert the router while the legacy labels and services
   are still available. For an image regression, restore the previous
   digest and restart idle uniform slots one at a time.

The spot AMI follow-up is in `infra/ci-autoscale/image/` in the Enterprise
`preloop-ee` repository. Provision
Docker and cgroup v2, remove custom runner/tool/browser/Postgres installation,
install the launcher and unit, and pull the same `ghcr.io/preloop/ci-runner`
digest. Set a unique instance/slot suffix, pass the repository-scoped
registration credential from the fleet's secret store, and keep spot
termination handling and hosted recovery. Bake or pre-pull the image by digest
for startup speed. No EE image has to be rebuilt to validate the OSS canary.

## Optional automatic merge

A collaborator with write, maintain or admin access can apply `ci:automerge`
to a trusted same-repository PR targeting main. Remove it to withdraw consent.
The controller checks the most recent label event, current collaborator
permission, approval on the exact head, resolved review threads, successful
PR CI and GitHub's live check rollup and mergeability. Drafts, holds, forks
and conflicts block the merge. Each dispatch merges at most one PR.

For a dependency or CI change, opt in before approval to avoid the
approval-time backend rerun. Adding the
label leaves checks already in progress alone. Once the head is green, moving
main only triggers a fresh mergeability check. The new combined tree can
therefore reach main before its own tests have run. Main push CI still applies.
Use `ci:full` explicitly when you need full PR coverage.

CI follow-up listens for the label workflow completing, reviews, CI and
CodeQL completion, and pushes to main. It dispatches the main-only
`Merge opted-in green PRs` workflow when the queue has candidates. Look for
the neutral `Auto-merge #N` check or the workflow summary for a waiting
reason. If the last blocker clears without one of these events, run that
workflow on main to check the queue without running tests.

Install a dedicated GitHub App on this repository only, without ruleset
bypass. Grant Contents write plus read access to Actions, checks, commit
statuses, issues, metadata and pull requests. Leave workflow changes for
manual merge. Store its private key in `CI_AUTOMERGE_APP_PRIVATE_KEY` in
the `ci-automerge` environment restricted to main. Set the repository
variable `CI_AUTOMERGE_APP_CLIENT_ID` to the App client ID to enable it.
Remove the variable to disable it. The workflow token writes informational
checks and the short-lived App token performs the merge.
