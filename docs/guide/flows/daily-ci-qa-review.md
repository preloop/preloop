# Daily CI and QA review preset

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

The **Daily CI and QA review** preset
(`backend/presets/023-daily-ci-qa-review.yaml`) reviews your repositories'
CI (GitHub Actions or GitLab CI) on a schedule. It keeps a ledger of the
failures it has seen. Once it has a baseline, it fixes the most valuable
CI or test problem in one focused pull request, with tests and measured
before/after numbers, but only when the fix clears a value bar.

## What a run does

1. **Collects, in one tool call.** The agent calls
   [`ci_health_report`](ci-health.md), which reads CI on the server with
   the tracker's stored credential and returns one compact report. The
   report covers, per workflow and job:

   - success and rerun rates
   - queue and duration p50/p95, and runner minutes
   - the critical-path gate
   - shard imbalance and flaky jobs
   - the failed jobs with their failure signatures (pytest, go test,
     vitest, jest, JUnit) and failure lines

   It also returns the flow's failure ledger and the previous run's
   headline numbers. The agent never pages the CI API and never holds a
   CI token. It reads its own prior executions with `list_flow_executions`
   to compare run duration, tokens, cost and recorded delivery.
2. **Stops early when nothing changed.** If no run finished since the
   previous run and no signature regressed, the run writes a three-line
   report and ends without reading the repository or running tests.
3. **Checks the budgets** on every repository in the report, including
   ones the flow only reads. Each breach is a finding, whatever its
   estimated saving:

   - `job_duration`: warn when p50 exceeds `job_duration_warn_minutes`.
     A warn becomes a fail breach when there are at least 5 runs and p95
     also exceeds `job_duration_fail_minutes`. Durations exclude queue
     time. A slow outlier with a fast p50 is reported without filing;
   - `red_branch`: a job failing on the default branch while the branch is
     red, with at least `red_branch_min_failing_commits` distinct failing
     commit IDs in the findings ledger. The count resets when the review
     observes a green branch. Green runs between reviews may go unobserved;
   - `flaky`: a test or job that failed then passed on the same commit
     `flaky_min_occurrences` times in the window;
   - `queue`: a repository whose queue p95 is over
     `queue_p95_budget_minutes`;
   - `failing`: any other open or regressed signature on a protected
     branch.

   Warn breaches are tracked; one still seen 7 days after it was first
   seen is promoted and acted on like a fail breach.
4. **Picks at most one code change.** A red default branch comes first.
   Otherwise a breach with a mechanical fix in the cloned repository, or
   an improvement that clears the value bar (flaky signature, critical
   path, shard imbalance, high-risk coverage), is a candidate. It changes
   no code in report-only mode or when the flow already has
   `max_open_pull_requests` open pull requests.
5. **Changes one thing, measured**, with tests, the same before/after
   measurement and the repository's pre-commit hooks. A red default branch
   whose fix is mechanical (a stale generated file regenerated with the
   repository's own generator, or a one-line fix of a renamed docs anchor or
   path) skips the savings estimate: the flow runs the failing guard locally
   before and after, and the guard result is the evidence. It still follows
   the flow's pull request settings, the report-only period and
   `max_open_pull_requests`; otherwise it files or updates the issue.
6. **Acts on every breach**, in this order of preference, or records why
   not:
   1. the finding already has an issue: comment when the evidence moved
      (at most once per 20 hours), or reopen it when the breach recurred
      after it was closed. When a person closed it with an explanation (for
      example "not a real breach"), the ledger keeps `closed_reason` and
      `closed_at`, and the flow reopens it only when the budget rule is met
      on runs newer than the closure, quoting those runs;
   2. otherwise file one issue in the finding's own repository, with the
      budget, the measured value, run links, durations, failing tests and
     first and last seen. The flow groups slow jobs by workflow and groups
     failures by workflow and signature. It ranks the groups by minutes
     over budget times runs and caps them at `max_new_issues_per_run`;
   3. the run's pull request, when it fixes the finding.

   Report-only mode stops code changes, not issues. Findings are deduped
   by id (`<kind>:<repository>:<workflow>/<subject>`) through the flow's own
   `ci_qa.findings` state key, so a finding never gets a second issue.
   An issue carries only data from the repository it is filed in. The
   repository scope of these writes is a prompt rule: to enforce it, add
   an approval policy for `create_issue`, `add_comment` and `update_issue`
   on this flow, or connect only the reviewed repositories' trackers.
7. **Updates the ledgers**: the findings ledger, and the collector's
   failure ledger (links to covering issues, "ignored" with a reason). A
   signature the change fixes is listed in `change.signatures`. The flow
   marks it fixed when the pull request merges, and "regressed" if it
   fails again.
8. **Reports**: `/workspace/evidence/ci-qa-report.md` (one page) and
   `/workspace/result.json`. The result carries the metrics, the budgets
   checked, each breach with the action taken and its link (or the
   reason), the ledger changes, the ranked candidates, the change with its
   estimated weekly saving, and the pull request title and body.

## Knobs

All knobs live in the schedule payload, which reaches the prompt through
`{{trigger_event.payload}}`.

| Key | Default | Meaning |
| --- | --- | --- |
| `ci_repositories` | flow's repositories | Synced repository paths (`owner/name`, `group/sub/name`), GitHub or GitLab. Repositories other than the flow's own are read, never changed. |
| `ci_window_hours` | `24` | How far back to read CI runs. |
| `critical_path_jobs` | none | Globs of the jobs that gate a merge (`["test*", "lint"]`). Without them, a run's gate is whichever job finished last. |
| `protected_branches` | default branch | Their failures are read first and weigh more. |
| `report_only` | `auto` | `auto`: report only for `report_only_days` after the first run, then changes are allowed. `on` / `off` force it. |
| `report_only_days` | `14` | Length of the report-only period. |
| `value_threshold_dev_minutes_per_week` | `60` | A change must save at least this much developer time per week... |
| `value_threshold_runner_minutes_per_week` | `60` | ...or this many runner minutes per week. |
| `max_open_pull_requests` | `2` | Open pull requests from this flow at which it stops opening new ones. |
| `focus` | none | Free-text hint, for example `flaky e2e` or `shard balance`. |
| `job_duration_warn_minutes` | `5` | A job whose duration p50 exceeds this is a warn breach. |
| `job_duration_fail_minutes` | `10` | A job with at least 5 runs, p50 above the warn limit and p95 above this limit is a fail breach. |
| `red_branch_min_failing_commits` | `2` | Distinct failing default-branch commits observed per job since the last observed green state. |
| `flaky_min_occurrences` | `2` | A test or job that failed then passed on the same commit this many times in the window. |
| `queue_p95_budget_minutes` | `10` | Queue time p95 per repository. |
| `max_new_issues_per_run` | `3` | New issues per run at most; `0` turns filing off. The rest are listed and wait for a later run. |

The per-run budget is `agent_config.limits.max_usd` (10 USD) and
`max_total_tokens` (4M; a typical run uses about 0.3M), enforced by the
gateway, and the wall-clock cap is `timeout_seconds` (90 minutes).

## Guardrails

- The agent's only remote writes are issues: it files new ones, comments
  on the ones it tracks, and reopens them. No pushes, no pull request
  edits or comments, no labels, no CI reruns, and no direct CI API calls.
  The
  platform publishes at most one pull request per run, on a new branch,
  after the agent exits, so a run never pushes to an existing pull
  request, approved or not. The pull request body is the
  `pull_request.body` the agent writes in `result.json`, with the
  before/after numbers, the estimated saving and the tests it ran.
- No skip, xfail, quarantine, retry wrapper or raised timeout to make a
  test green, and no weakening of CI gates.
- Performance tests run only against services started in the run's own
  workspace with mocked upstreams; nothing loads staging or production.

## Results in the console

A flow that has run the collector gets a **CI health** card on its page:

- per repository: success rate, queue p95 and the slowest gate, each with
  the change over the last 7 days, runner minutes, and a success-rate
  trend line;
- the failures worth a look: regressed first, then flaky, then by count,
  with their last sighting and the issue or pull request linked to them;
- **value over the last 7 days**:
  - runs (and how many a pre-check skipped)
  - pull requests opened and merged
  - failures fixed
  - the runner minutes per week the merged changes claim to save (an
    estimate from each change's own measurement)
  - tokens and estimated cost, and cost per merged pull request

The same data is `GET /api/v1/flows/{flow_id}/ci-health?days=7`.

## Running it often, cheaply

New clones use an hourly
[pre-check](flow-triggers.md#pre-check-skip-a-tick-when-there-is-nothing-to-do)
for GitHub and GitLab. They run when the default branch is red, a run on
the default branch or a pull or merge request has failed since the last
run, or 24 hours have elapsed without a run.

<!-- example: fragment -->
```yaml
schedule_config:
  type: interval
  every: 1
  unit: hours
precheck:
  version: 1
  governor: exempt
  applies_to: [schedule]
  run_if: any
  max_skip_hours: 24
  skip_unchanged: true
  checks:
    - id: main_red
      type: default_branch_ci
      state: failing
      required_only: true
      skip_if_own_fix_open: true
    - id: new_failures
      type: failed_ci_runs
      since: last_run
      scope: default_branch_and_pull_requests
```

- An hour with a green default branch and no new failed run is recorded as
  `SKIPPED`: no runner, no model call, no cost. Consecutive skips fold into
  one row with a count.
- When `main_red` matches, the run receives the failing checks (names,
  URLs, head SHA) in `{{trigger_event.payload.precheck}}`, and the prompt
  makes the red default branch the only candidate: reproduce, fix, one pull
  request against the default branch.
- `skip_unchanged: true` stops the flow from running again every hour on
  the same red head with the same failing checks after a run that
  succeeded (for example one that already delivered the fix). A new commit,
  a new failing check or a new failed run starts a run again.
- The scheduler skips while this flow has an active execution. When the
  default branch is red and a fix from this flow is still open, the pre-check
  skips the tick with `open_default_branch_fix` and names the pull or merge
  request. It checks GitHub or GitLab for open requests targeting that branch.
- `max_skip_hours: 24` forces a review on the next hourly tick when the
  flow has gone 24 hours without a run, including when matched work is
  unchanged. An open default-branch fix takes priority over the forced review.
- Keep the schedule payload (the knobs) when you change the schedule type.

Existing flows keep their saved schedule and pre-check settings. To adopt
the hourly setup on an existing flow, copy the configuration above and
retain the schedule payload. Add `git_clone_config.default_branch_fix_label`
with the label you want to use (the preset uses `ci-fix`).

### Time the default branch spent red

The daily report and `result.json` copy `default_branch_red_time` from the
collector. Each repository has `seconds` and `covered_from`. A duration is
available when observed states cover the whole report window. A missing
baseline, missing or pending checks, or an unsuccessful read can leave a gap.
The duration is then null and `covered_from` gives the start of the latest
covered interval when known.

The pre-check and collector sample the required checks and head SHA. A change
takes effect at the time it is observed. Brief transitions between samples can
be missed. History keeps the latest 100 state or head transitions per tracker
and repository, matching the collector's existing retention of “100 history
points.” Repeated observations of the same head and state use one row.

## Setting it up

Clone the preset, add the repository to the flow's git clone
configuration, and enable the flow. The pre-check reads the flow's own
repositories. Add any additional report-only repositories to
`ci_repositories`. Set `critical_path_jobs` to
the jobs your branch protection requires. Keep the
`{{trigger_event.payload}}` line if you customize the prompt.

Every repository must be synced in the account, on a GitHub or GitLab
tracker whose credential can read CI: Actions read on GitHub, or
`read_api` on GitLab. The collector reports a repository it cannot read
under `unavailable`, and the run says so.

The preset uses legacy publication: the platform pushes the agent's commit
to a new branch and opens the pull request. A default-branch repair is titled
`Fix the default branch: <failing check>` and gets the configured fix label in
the repository receiving the new pull or merge request. On GitHub the
publication credential needs permission to apply the label and to create it
if it is missing. Isolated publication also
requires a repository-specific verification profile in `mode: gate` and a
digest-pinned verification image under `git_clone_config.verification`;
add both before switching `publication_mode` to `isolated`.

To run it on your own machine instead of hosted compute, pin the harness,
runner and host profile in `agent_config` (see
[Run flows on your machine](../runners/your-machine.md#flows-on-your-machine)
and [Host execution profiles](../runners/quickstart-linux.md#host-execution-profiles-advanced-override-private-only)):

<!-- example: fragment -->
```json
{
  "harness": "codex_cli",
  "runner_id": "<runner id>",
  "host_exec_profile": "<local profile name>",
  "codex_model": "<model alias the profile maps>",
  "harness_fallback": "fail"
}
```

A pinned Codex flow can open its pull request: set
`create_pull_request: true` (legacy publication) and add `"allow_publish":
true` next to `"allow_checkout": true` on the runner's host profile. The
runner pushes the managed branch with the repository token Preloop issues
for the run, and Preloop opens the pull request, so the prompt does not need
its own publishing steps. The
harness, runner, model and publication settings can all be changed later
with a flow update; the flow does not have to be recreated. A pinned flow
is only leased to a runner that advertises that harness for flows, so
check `preloop runner inventory` first.

This review reads CI runs and fetches from the repository, so it needs
network. Codex's `workspace-write` sandbox has no network by default: add
`"requires_network": true` to the flow's `agent_config` and
`"allow_network": true` to the host profile. The profile then advertises
`host_network` (shown in `preloop runner inventory`); a flow that requires
network is refused at save and run start when no runner in its pool offers
it, instead of succeeding with nothing reviewed. To let the agent's own
`git fetch` and `git push` reach the flow's repository, also set
`"agent_git_credential": true`: the runner leaves the repository's
credential in the checkout's local `.git/config` as an
`http.<remote>.extraHeader` that git sends only to that remote URL
(redirects refused). It never enters the agent's environment, but the agent
can read the file. The credential is the repository's tracker credential (a
stored personal access token, which may be long-lived, or an App
installation token) with every API scope that credential has, so an agent
that reads it can call the provider's API as that credential. Enable it
only on profiles you trust with that access, and connect the repository
with a dedicated minimal-scope token (contents read/write) when you do.
The collector reads CI with the stored tracker credential on the server, so
the agent itself needs no CI access.
A run whose agent writes `result.json` with `"status": "failure"` ends
FAILED with the agent's summary as the error.

## Deterministic CI collection

Reading CI through the API turn by turn costs tokens and time, and the agent
cannot easily see failing test ids. The repository ships
`scripts/ci_health_collect.py` (standard library only), which reads CI and
writes one compact JSON file for the agent. The preset's prompt does not
call it yet; to adopt it, replace step 1 of your flow's prompt with this
command and have the agent read the output:

<!-- example: fragment -->
```bash
export GH_TOKEN="$PRELOOP_GIT_TOKEN_1"
python3 scripts/ci_health_collect.py collect \
  --github-repo owner/name \
  --window-hours 24 \
  --previous previous/result.json \
  --flow-branch-prefix preloop/<flow name slug>- \
  --out evidence/ci-health.json
```

- **Reads** GitHub Actions runs created since the previous run's window
  end, with a one-hour overlap; run ids already seen are skipped. A run
  still in progress is remembered and re-read by id on later collections
  until it finishes (given up after 24 hours), however long it runs.
  Requests are sequential and GET only. The collector stops, and marks the
  data partial, when `X-RateLimit-Remaining` falls below `--min-remaining`,
  on `Retry-After` or HTTP 429, on a refused token, on a 404 from a listing
  (a wrong repository name or a token without access), or at
  `--max-calls`. It exits 2 when no source could be read. Jobs and logs are
  immutable, so they are cached under `--cache-dir`.
- **Aggregates** per workflow and per job: success rate, reruns, p50/p95
  queue wait and duration, runner minutes by OS, the slowest jobs, and
  shard imbalance. Imbalance is the slowest shard over the mean shard, per
  run, for job names such as `backend (2/4)`.
- **Extracts failure signatures** from the logs of failed jobs, up to
  `--max-logs`. It recognizes the pytest short summary, `go test`, vitest
  and jest output, and JUnit XML (`--junit report.xml`). A job with no
  recognized test failure is keyed by its job and first error annotation.
  Each signature carries its test id, a normalized error class, the jobs,
  commits and run links, and whether the same job also passed on the same
  commit.
- **GitLab CI** (optional, read-only): `--gitlab-project group/name`,
  `--gitlab-api https://<host>/api/v4` and a token in `--gitlab-token-env`
  (default `GITLAB_TOKEN`). Pipelines, jobs, retries and traces are
  normalized to the same aggregates and signatures. Without a token,
  GitLab sources are skipped.

### Flake ledger and value summary

The collector keeps its state under `ci_health_state` in the run's
`result.json`. The next run receives that file as `previous/result.json`
(schedule payload `previous_result_execution_id: last`), so the state
persists with no extra storage. It is bounded to stay well inside the
256 KiB previous-result limit. It holds:

- `ledger`: one entry per signature, with `first_seen`, `last_seen`,
  `failures`, `windows_seen`, `flaky_evidence` (failed and passed on the
  same commit), recent `jobs`, `shas` and `runs`, and `passes_since_seen`.
  The agent owns `status` (`new`, `open`, `tracked`, `resolved`), `issue`,
  `pr` and `note`. A resolved signature that fails again becomes
  `regressed`.
- `trend`: one point per window (success rate, queue p95, runner minutes,
  failures, slowest job).
- `history`: one entry per run (change kind, tokens, cost, early stop).

Once a week the output gains `value_summary`. It covers runs and early
stops, PRs opened and merged, failures fixed, runner minutes saved per week,
tokens and cost, and cost per merged PR. The collector finds the flow's own
pull requests by head branch prefix, with one list request per repository.
Legacy publication names branches `preloop/<flow name slug>-<execution id>`,
so pass that prefix with `--flow-branch-prefix`. Have the prompt put a
`Runner minutes saved per week (estimate): N` line in each PR body; the
collector reads the claim back from merged PRs. Tokens and cost are only as
complete as the runs that recorded them in their history entry.

The output also has `early_stop` and `changed_reasons`. When no job failed,
no signature is new or regressed, no open signature went quiet and no
summary is due, the agent can write a short report and exit.

The agent ends by merging the state and its history entry into its result.
Its ledger edits, written under `ci_health_state.ledger` in `result.json`,
take precedence:

<!-- example: fragment -->
```bash
python3 scripts/ci_health_collect.py finalize \
  --collector evidence/ci-health.json --result result.json \
  --entry '{"change": "none", "early_stop": true}'
```
