# CI service-level objectives

These are proposed daily upper bounds for GitHub PRs in the public CI workflow
and GitLab merge request pipelines. Evaluate each forge independently over the
previous complete UTC day. Revisit the targets after collecting two weeks of
data, including traffic peaks.

| Indicator | Target | Measurement |
| --- | ---: | --- |
| PR/MR CI wall p50 | 15 min | Workflow or pipeline creation to last completed actionable job, including dependency waits and retries |
| PR/MR CI wall p95 | 30 min | Same sample as p50 |
| Queue wait p95 per pool | 5 min | GitHub job creation to start, or GitLab's recorded queue duration, grouped by the runner that took the job |
| Flake rate | 2% | Fraction of distinct job names per completed PR/MR run that failed and then passed on retry within that same run |
| AWS cost per merged PR/MR | $2 | Daily AWS CI-pool spend attributed to that forge divided by its merges that day |
| Main red minutes | 30 min | Time from a failed main push CI result until the next passing main push CI result, clipped to UTC midnight |

Percentiles use nearest rank. Canceled, skipped, and never-started jobs are
excluded. Retries that recover are a proxy for flakiness and can include runner
or network failures. Queue p95 counts each completed attempt with a recorded
wait. The pool classifier has an explicit unknown bucket. Empty samples or days
without merges have no value. Main red minutes require a successful or failed
observation at or before midnight within the lookback. The daily sample uses
the latest visible result for a run, so a rerun may supersede an earlier
observed main failure. The collector uses a seven-day lookback for carry-in and
long-running work.

Read each pool’s `queue_p95_seconds` alongside `queue_samples` in the daily
digest. The `ci_slo_queue_samples` gauge uses the same forge and pool labels.
Queue alerts include the count of eligible attempts. Counts have no target.
With fewer than 20 samples the nearest-rank p95 is the maximum.

On GitHub, `uniform` identifies registrations named `preloop-uniform-<instance>`.
Jobs requesting both `self-hosted` and `preloop-ci` that lack a recognized
runner name fall under `shared-private`. Earlier digests grouped these jobs
under `unknown`. Compare volumes when interpreting changes during migrations.
Several pools can serve the same queue, so the runner that accepted a job
cannot by itself explain how long that job waited.

GitHub Free allows 20 concurrent standard GitHub-hosted jobs, with at most
five macOS jobs. The picker defaults to 20 for its Linux routing cap. GitHub
does not bill standard hosted minutes for public repositories.
[GitHub Actions limits](https://docs.github.com/en/actions/reference/limits)
and [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions).

## Collector and dashboard integration

Run `scripts/ci_observability/collect.py` once daily after midnight UTC under
the monitoring collector account. The separate invocation keeps historical
queries off the live runner collector's one-minute schedule. Use a private
cache directory, and create the digest, textfile, and queue parent directories
before scheduling. Use the same GitLab read-only token as the runner
collector. Configure `CI_GITHUB_REPO`, `CI_GITLAB_PROJECT`, `CI_GITLAB_API`
(the API v4 base), and `CI_GITLAB_TOKEN` through the monitoring secret setup.

```sh
python3 scripts/ci_observability/github_app.py python3 \
  scripts/ci_observability/collect.py \
  --cache "$CI_CACHE_DIR" --digest "$CI_DIGEST_DIR" \
  --prom "$CI_TEXTFILE_DIR/ci_slos.prom" --queue "$CI_QUEUE_DIR" \
  --spend "$CI_COST_JSON"
```

The cache reuses terminal job pages until the run revision changes. A
pagination or request-budget failure leaves the prior digest and textfile in
place. The queue directory receives one atomic, dated, one-line entry only
when at least one measured value exceeds its target. The JSON digest is
written every successful day, with unavailable measurements represented by
null or a missing pool series.

Run `python3 scripts/ci_observability/dashboard.py fleet-ci.json` against the
provisioned fleet CI dashboard, review the emitted JSON, and provision it back
under the same dashboard UID. The six appended panels show values and targets
for both forges. Queries stop displaying data after a 36-hour gap.

## AWS cost input

Provide a dated JSON document keyed by UTC day and then by forge. Set a forge's `cost_explorer_filter` to an AWS Cost Explorer filter expression
that isolates its CI-pool costs. The collector requests daily unblended USD
cost with the `preloop-factory-infra` profile and flags estimated results in the
digest. Set `aws_usd` to use an already attributed Cost Explorer result.
Shared spend must be split once upstream using a documented allocation. Use
EC2 instance-hours at the applicable regional rates when billing access is
unavailable. Example input for the two methods:

```json
{
  "2026-01-02": {
    "github": {"aws_usd": 6.25},
    "gitlab": {"ec2_usage": [{"instance_hours": 10, "usd_per_hour": 0.30}]}
  }
}
```

The digest records the cost provenance. The fallback covers compute only and
requires actual instance-hours, including idle time, for the day. Omit a forge
when its cost or allocation is unknown.

## GitHub App credentials

Register an organization-owned, private GitHub App with webhooks disabled.
Install it on the CI repository only. Grant repository Actions read,
Administration read for runner listing, and the automatic Metadata read
permission. Store the PEM and its path in the monitoring secret setup with
root-only permissions and configure `CI_GITHUB_APP_ID`,
`CI_GITHUB_INSTALLATION_ID`, and `CI_GITHUB_APP_KEY_FILE`. The wrapper mints
a fresh repository-scoped token and passes it through the child process
environment. The same wrapper can launch the existing runner collector, which
reads `GITHUB_TOKEN`. Public GitHub merge counts use the unauthenticated public
pull request list so the App does not need Pull requests read.
