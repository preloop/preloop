# Reusing successful CI tests

After a suite passes on a PR, a follow-up commit changing only the regular root
`CHANGELOG.md` content can reuse that result. This avoids another set of database
shards, frontend tests, or runtime plugin tests just to resolve a changelog
conflict. The CI summary links the actual prior run and explicitly labels reuse.

This is deliberately conservative. The effective checked-out merge tree must be
identical in every other tracked path, including tests, fixtures, workflows,
actions, helper scripts, lockfiles, configuration and file modes. A change on the
base branch is included in that comparison. Other Markdown files are included:
documentation and fixtures can be inputs to tests. Adding/removing CHANGELOG or
changing it to an executable/symlink also invalidates reuse.

| Follow-up or condition | Result |
| --- | --- |
| CHANGELOG content only, with verified recent suite success | Reuse that suite |
| Frontend code changes after backend passed | Rerun applicable suites; whole-tree equality is required |
| Base branch changes code, lockfiles, or workflow | Rerun applicable suites |
| README, documentation fixture, or shared configuration changes | Reuse is unavailable; normal full-PR path filters decide applicable suites |
| Earlier run failed outside the CI aggregate | Backend can reuse if the aggregate and every backend shard passed |
| One shard/test step failed, skipped, canceled, missing, or duplicated | Rerun that suite |
| Fork PR, missing/invalid API evidence, or result older than 24 hours | Rerun applicable suites |
| First attempt of settled main CI | Reuse proven suites from a green PR run on the identical tree |
| Version tag or merge group | Fresh tests |
| Manual CI dispatch or “Re-run all jobs” | Fresh tests; manual dispatch does not publish images |

Lint, dependency resolution, advisory scanning and secret scanning retain their
existing fresh-run behavior. The scheduled nightly dispatch runs Windows
suites with fresh results.

## Evidence and trust

### Pull request follow-ups

The planner checks at most the twenty most recent CI runs on the same PR head
branch, within 24 hours and a bounded lookup budget. It only accepts the same
repository and PR. It reads jobs from the exact historical run attempt. Backend
reuse requires a complete, successful shard matrix, its actual test steps and the
combined coverage step in `CI`. Frontend reuse requires the complete browser
matrix and the configuration and CSP checks. Runtime plugin reuse requires its
named test steps.

Job names alone are not trusted: a different old workflow could fabricate a
successful-looking name. The planner first reads GitHub GraphQL
[`WorkflowRun.file`](https://docs.github.com/en/graphql/reference/objects#workflowrun),
which identifies the **executed workflow file** at an immutable source SHA. It
validates the run ID, exact repository and workflow path, fetches that source,
and requires byte equality with the current CI workflow. Only then does it trust
the fixed GitHub-evaluated merge-SHA marker and successful checkout-verification
step. Every reusable suite explicitly checks out that immutable merge SHA.

CI extracts `scripts/ci/reuse_tests.py` from the exact immutable PR base
commit into a temporary file and runs it with isolated Python. A missing
planner, a fork, Dependabot, a stacked PR or full CI selection leaves the
tests fresh. Reuse within a PR requires both checkouts to share the same first parent,
which keeps their PR path selection on the same base.

The planner independently fetches and fingerprints the actual historical merge
tree and compares it with the current checkout. PR head/base fields from old REST
run records are not used as historical commit evidence: those fields can reflect
the PR's current state. Caches and downloadable artifact markers never authorize
reuse. Malformed data, denied API access, missing objects or ambiguous evidence
cause fresh tests instead of assumed success.

GitHub force-updates `refs/pull/N/merge`, so an older merge SHA recorded in a
prior checkout verification step may no longer be fetchable. That fetch failure is fail-closed:
that candidate is skipped and, if no other reachable run proves the suite,
tests run fresh. The first reusable baseline after publication therefore needs a
still-reachable merge commit.

The required `CI` gate verifies that a selected job skipped due to reuse has
explicit evidence for that suite. Failed or canceled jobs still fail the gate.
The change-selection summary and CI receipt record the prior-run links.

### Settled main CI

Main looks up successful CI attempts for the merged PR's source commit.
GitHub's recorded PR merge candidate must have the same complete tree as the
settled main commit, including changelog contents. The evidence comes from
the job roster and the immutably identified workflow that ran it. For backend
reuse, every shard must pass and the plan must record full-inventory scope.
That full pass covers the merged tree across the batch. Main uses transitive
impact from the last green main commit when full PR evidence is unavailable.

Main only uses this evidence on the first attempt. **Re-run all jobs** starts
fresh suites for the applicable diff, so a failed main test can be retried
on main. The scheduled nightly uses the same `ci.yml` workflow with
`tier=nightly`.

## Force fresh and limitations

Use **Re-run all jobs**, manually dispatch the CI workflow, or apply the
`ci-force-fresh` label before triggering a new PR run. Merely adding the label
does not trigger a run. “Re-run failed jobs” can retain previously successful
planner outputs and does not guarantee fresh execution of all suites.

The first run after this workflow change has no matching prior evidence and runs
normally. Later identical-input runs can reuse it. This optimization must be
observed in hosted CI after publication; local tests cannot demonstrate a hosted
reuse event in advance.

The fingerprint describes repository-controlled inputs, not a hermetic machine
image. Hosted runner images, external services, and minor toolchain releases can
change within the 24-hour window. Tag, manual and full reruns together with ongoing
security scans provide refresh paths. A reused result is a link to the original
successful run, not a claim that tests executed again on the latest commit.
