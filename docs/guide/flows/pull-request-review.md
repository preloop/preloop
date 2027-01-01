# Pull Request Reviewer preset

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Reviews a GitHub pull request or a GitLab merge request: security, quality,
performance, tests, documentation impact, and whether the PR actually does
what the issue it references asked for. Azure DevOps and Bitbucket pull
requests are also handled where noted below.

To create a flow from this preset, see [Create a flow](creating-flows.md).

The preset ships as `backend/presets/002-pull-request-reviewer.yaml`
(slug `pull-request-reviewer`).

Operators set blocking review policy on the flow form's Review instructions
field when the repository cannot hold `.preloop/review-policy.md`.

For an ephemeral checkout, leave `git_clone_config.source_branch` and the
repository's `branch` / `source_branch` overrides unset to follow the triggering
PR or MR. On the flow form these are the **Source branch** field and each
repository's **Branch** field; both are blank by default, and the form shows a
warning when a reviewer flow pins either of them. A pinned value is not a
default: it replaces the trigger's branch on every run. Do not enable `use_remote_default`
for this purpose. GitLab MR hooks
provide the head commit in `object_attributes.last_commit.id` (or `sha`); MR
note hooks provide it under `merge_request`. When that commit is present, the
executor checks it out before creating the review branch, even if the initial
clone used the target or a configured default branch. Without a commit, explicit
branch settings take precedence over the trigger's source branch. Check the
execution's checkout log and `git rev-parse HEAD`, not just the generated review
branch name, when diagnosing a review of the wrong revision.

The review is **stateful**. One summary comment carries HTML markers
(`<!-- preloop-review:flow-id:pr-reviewer -->`,
`<!-- preloop-review:reviewed-sha:SHA -->`) and is rewritten in place on each
push. Inline comments are resolved when their finding is fixed.

To dismiss a finding, tick it under **Issues Found** using an account with repository write access, then select **Run again** on the finished review or use your [CI review trigger](ci-trigger.md#review-the-same-github-pull-request-head-again).

On GitHub, the reviewer verifies the checkbox edit and keeps the entry under
**Dismissed by _login_**. GitLab, Bitbucket, and Azure DevOps use the existing
checkbox convention where their PR comment APIs lack editor-attributed body
revisions. Flows created before this feature need the updated reviewer prompt (sync the
flow from the preset) to use it.

## GitHub review triggers and progress

### Custom criteria and managed reactions

When the flow requires review publication and allows PR writes, Preloop
manages progress for the standard reviewer. A saved copy marked as customized
also qualifies if it still tracks its source preset and keeps the reviewer
marker and both stock reaction steps. Use **Review instructions** to add
criteria without changing the prompt template.

Preloop tries to add 👀 after posting the pending status. When the run ends,
it removes only the reaction it created. Missing reaction permissions do not
prevent review. The model starts by reading the PR. Its PR update tool accepts
review fields and a changed description. A progress notice cannot satisfy the
review gate.

Bitbucket and Azure DevOps pull requests have no reactions through Preloop.
There the reviewer is started without the two reaction steps, so it never
calls `update_pull_request` for a reaction that would only be ignored. If you
rewrote those steps in a customized prompt, they stay in place and the run is
told not to send reactions.

### Title and description edits

If you edit only the PR title or description, Preloop skips another review
only when the saved prompt is **not marked as customized** and the same flow
has a successful run with a GitHub review receipt for that PR, head commit
and base branch.

If the prompt is marked as customized, those edits follow the flow's
configured triggers even when Preloop manages reactions. New commits, base
branch changes and ready-for-review events also follow those triggers.

To request another review after an edit, select **Run again** on the
successful run. This reuses the original trigger and may post another review.

## Issue coverage

A diff review answers "is this code good". It does not answer "does this do
what was asked", which is the question the author's team actually has. So the
review reads the referenced issue and publishes one **Issue Coverage** section
in the same summary comment.

### 1. Finding the reference

Neither platform hands the reviewer a linked-issue relation on a PR read: the
GitHub mapping in `backend/preloop/sync/trackers/github.py` and the GitLab
mapping in `backend/preloop/api/endpoints/mcp.py` both return a fixed field
list with no `closes_issues`. Preloop therefore parses the reference off the
PR itself, in `backend/preloop/services/issue_references.py`, and exposes it
to the prompt as `{{trigger_event.payload.object_attributes.referenced_issues}}`:

| Kind | Recognized from | Examples |
| --- | --- | --- |
| `closes` | a closing keyword in the PR body or title | `Closes #12`, `Fixes org/repo#12`, `Resolves PROJ-7`, `Implements #12` |
| `reference` | a plain mention or an issue URL in the body | `#12`, `Related to #12`, `https://gitlab.example.com/grp/proj/-/issues/12` |
| `branch` | the branch name | `123-slug`, `fix/issue-123`, `gh-123-slug`, `feature/PROJ-7-slug` |

Cross-repo (`other-org/other#7`) and GitLab subgroup paths
(`grp/sub/proj#7`) resolve; the PR's own number is dropped (squash-merge
titles routinely carry `(#45)`); a same-issue hit from two sources keeps the
strongest kind; the list is capped at 5 entries, strongest first. When
nothing matches, the field reads `none detected` and the review omits the
Issue Coverage section entirely rather than speculating.

The parser is a hint, not the verdict: the prompt tells the reviewer to
confirm it against the PR description it already fetched and to add anything
stated only in prose.

### 2. Reading the issue

The preset's tool allowlist includes the read-only `get_issue` tool for
this step:

```yaml
allowed_mcp_tools:
  - name: get_issue          # issue coverage (read-only)
  - name: get_pull_request
  - name: update_pull_request
  - name: add_comment
  - name: update_comment
```

`get_issue` accepts the identifiers the parser produces (an issue URL, an
`org/repo#123` key, or a Jira key) and reads Preloop's synced copy of the
tracker. Budget: at most 2 issues read and at most 3 calls per run.

**Graceful fallback.** The issue may live in a repository the account does
not sync, or sync may not have caught up. `get_issue` then returns "not
found", and the review reports verdict `UNCLEAR` naming that reason. It is
explicitly forbidden from reconstructing the issue's asks out of the PR
description: the author's summary of the issue is the thing under review.
No `create_issue` or `update_issue` is granted, so follow-ups are proposed
for a human to file, never written to the tracker.

### 3. The verdict

Criteria come from the issue's own text (an "Acceptance criteria" or
"Definition of done" section, numbered asks, otherwise the concrete asks in
prose), quoted where possible, at most 8, and **never invented**: tests,
docs, and telemetry are ordinary review findings unless the issue asks for
them. Each criterion is mapped to a hunk (`file.ext:line`) or recorded as
unmet.

| Verdict | Meaning |
| --- | --- |
| `FULL` | every stated criterion is satisfied by this PR |
| `PARTIAL` | some are, at least one is not |
| `NOT ADDRESSED` | none are (normal when a PR merely mentions a related issue) |
| `UNCLEAR` | the issue could not be read, or its asks cannot be mapped to code |

Published shape, inside the one summary comment:

```markdown
### 🎯 Issue Coverage

<!-- preloop-review:issue-coverage -->

**[`org/repo#123`](https://github.com/org/repo/issues/123): Widget picker loses the last selection** (verdict: **PARTIAL**)

Restores the selection but ships no test and no doc update.

Acceptance criteria as this review reads them (quoted from the issue):
- [x] The picker restores the last selection after a reload - `src/widget-picker.ts:88`
- [ ] The restore is covered by a test
- [ ] The behaviour is documented in the widget guide

Gaps:
- No test covers the restore path - `src/widget-picker.test.ts`
- The widget guide still describes the old behaviour

Follow-ups (ready to file as issues):
- **Cover widget picker restore with a test**: the reload path is untested.
- **Document the widget picker restore**: the guide predates it.
```

**Coverage never blocks a merge.** A `PARTIAL` verdict creates no findings
and does not change the review action (approve / comment / request_changes)
decided from finding severity. Authors split work across PRs on purpose and
a later PR may close the issue. The review reports, it does not police.

### 4. Across pushes

The section is stateful like the rest of the review. On the next push the
reviewer finds it by its `<!-- preloop-review:issue-coverage -->` marker,
reuses the recorded criteria verbatim (rewording them would look like the
review changed its mind), re-checks the unchecked ones against the current
code, ticks off the ones later commits satisfy, and drops their gap and
follow-up lines. A criterion a previous review checked is never unchecked
unless the code that satisfied it left the branch, and never silently
dropped. The verdict is recomputed from the checkbox tally, never restated.
In `INCREMENTAL` scope only criteria whose file appears in the delta are
re-checked; the rest keep their checkbox untouched.

`result.json` carries the machine form:

```json
{
  "status": "success",
  "review_posted": true,
  "risk_level": "medium",
  "findings_count": 3,
  "review_action": "comment",
  "issue_coverage": [
    {"issue": "org/repo#123", "verdict": "partial",
     "criteria_total": 3, "criteria_met": 1, "gaps": 2}
  ]
}
```

`issue_coverage` is `[]` when the PR references no issue.

## Stale reviews stop on their own

When a pull request (GitHub, Bitbucket) or merge request (GitLab) is merged
or closed, Preloop stops every execution still bound to it, in any flow of
the account, unless that flow itself triggers on the merge or close. The
execution shows the reason, for example "Stopped because pull request
example/repo#12 was merged". Nothing happens if no run is bound.

With `webhook_config.supersede_on_update: true`, a new head commit also
stops the older run of the same flow on the same pull request before the
new head is reviewed. The preset sets it; flows created from the preset
before this change keep the old behaviour (the new head waits for the older
run) until the flag is set on them. It applies only when the flow triggers
on `pull_request_updated` (`merge_request_updated` on GitLab).

## Repository review policy

Agent instruction files (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`,
`.clinerules`) are project context. The reviewer reads them in full,
including on the fast path. They are not, by themselves, a blocking
compatibility contract: a sentence in `AGENTS.md` is guidance, and
`CONTRIBUTING.md` is only the first 150 lines (and is skipped on the fast
path). To make "this tree must keep running on runtime X" a blocking
finding, commit a policy file or set the flow field below.

### Where to put the rules

| Source | When to use it | Force |
| --- | --- | --- |
| `.preloop/review-policy.md` at the repository root | The repository can carry a file. Read in full on every review, including the fast path. | Blocking. A violation is HIGH, category Compatibility, and the review requests changes. |
| Flow `review_instructions` | The repository cannot commit that file. Same markdown. Injected as `{{flow.review_instructions}}` (16 KiB cap). Set it on the flow in the console (Review instructions) or the API. It is not part of the prompt template, so a later preset update does not wipe it. | Same as the file. |

An empty field and a missing file are normal. The reviewer does not invent
a policy. In clone-less mode the file is visible only when the diff includes
it; the review says so instead of assuming there is no policy.

### File shape

Markdown. The first fenced `yaml` block is the compatibility config. Prose
around it is also blocking when the diff breaks a rule it states. Versions
are quoted strings: an unquoted `5.10` is the number 5.1 in YAML.

```yaml
compatibility:
  - language: perl
    minimum_version: "5.10"
    paths:
      - "daemons/**"
    extensions:
      - ".pl"
      - ".pm"
      - ".t"
    version_linter: "perlver --blame"
    allowed:
      - "say"
      - "state"
      - "defined-or (//)"
    forbidden:
      - "postfix dereference (->@*, ->%*, ->$*)"
      - "subroutine signatures"
      - "__SUB__"
      - "fc"
```

`paths` defaults to every file. `**/` matches zero or more directories,
so `src/**/*.pl` covers `src/x.pl` and `**/*.pl` covers a file at the
repository root. `*` does not cross `/`. `extensions` defaults from the
language. Perl's default is `.pl`, `.pm`, and `.t`. `allowed` is syntax the minimum
already includes, and must not be flagged. `forbidden` is a violation even
when a linter is silent. Other languages use the same keys and name their
own `version_linter`. There is no default command except Perl's.

A `version_linter` value is a program name (a basename, not a path) plus
plain arguments. The reviewer appends each matching path as one argument.
Shell operators and `:` are not run, so a URL cannot be an argument. A
basename that already exists in the sandbox can still run: the command is
taken from the policy already on the target branch, and that author can
already change CI. If the pull request edits the policy file, the reviewer
uses the target branch copy and does not execute a command the pull request
introduced. A policy file the pull request itself adds has no force on that
review. The reviewer says the policy is newly proposed and applies it only
after it merges.

### Version linters

When a compatibility entry matches changed files and names `version_linter`,
the reviewer runs that command and quotes the output. For Perl, omitting
the command means `perlver --blame <file>` (from `Perl::MinimumVersion`).
If that script is missing, the reviewer tries:

```text
perl -MPerl::MinimumVersion -e 'my $pmv = Perl::MinimumVersion->new(shift); print $pmv->minimum_version, "\n"' <file>
```

A reported version newer than `minimum_version` is a HIGH finding. An equal
version is not. Dotted numbers compare numerically: 5.10 is newer than 5.9
and older than 5.16.

The default reviewer sandbox is the digest-pinned image
`ghcr.io/preloop/preloop-codex-universal` (see
`backend/preloop/agents/images.py`). It includes Perl, `cpanm`, `perlver`
(`Perl::MinimumVersion`), `perlcritic`, `shellcheck`, and the Poppler tools
`pdfinfo`, `pdftotext` and `pdftoppm`. When a private
runner's image has no `perl` or `Perl::MinimumVersion`, the review says
"version linter unavailable in this sandbox" and judges the diff from the
policy. That is not a pass.

### Changed PDFs

A hosted review can read a changed PDF without any setup or install step. The
reviewer is told when a change contains PDFs. It counts pages with `pdfinfo`,
extracts text with `pdftotext -layout`, and renders the pages under review
with `pdftoppm -png` into a temporary directory, so a read-only review policy
still holds. Rendering takes time: a change with many PDF pages can use most
of a 300 second flow budget, so raise the flow's `timeout_seconds` when a
review of a large PDF change times out. A private runner uses the image you
give it; build it from `environments/universal` or add `poppler-utils` to get
the same tools. To check the tools without a pull request:

```bash
docker run --rm --network none --entrypoint sh \
  ghcr.io/preloop/preloop-codex-universal@sha256:7c25e2f1f6e9c760bd4d88eddaa0edf626d593312ffc5fd44f87fbc18e1e8d05 \
  -c 'pdfinfo -v; pdftotext -v; pdftoppm -v'
```

The environment image built from `environments/preloop/Dockerfile` also
ships `perlver`. Private runners that need only the Perl toolchain build
[`environments/perl`](https://github.com/preloop/preloop/tree/main/environments/perl)
and select it with `agent_config.image`. Hosted Codex ignores that key.
Its README lists the build, the offline smoke and the evidence to keep.

### Perl 5.10 example

A tree of daemons that must stay on Perl 5.10 commits the yaml above plus
one line of prose: "Perl under daemons/ must run on Perl 5.10." `say`,
`state`, and defined-or (`//`) are part of 5.10 and are listed under
`allowed`, so a review must not flag them. Postfix dereference (`->@*`),
subroutine signatures, `__SUB__`, and `fc` need a newer Perl. They are
forbidden, and a pull request that adds one is a blocking finding.

The same markdown can be pasted into the flow's Review instructions when
the repository cannot carry `.preloop/review-policy.md`.

## Running tests

Reading the tests is the main check; a run confirms it. Step 2.4 runs
tests only on the PR branch from this repository, never on a fork's code,
and never installs packages to do it. When nothing could run, the summary
says "tests not run in this sandbox" and names the CI jobs to confirm.

In the environment image built from `environments/preloop/Dockerfile`
(see [Execution environments](environments-and-recovery.md#backend-and-frontend-tests-in-the-image)),
the reviewer runs the backend test files the diff touches with
`preloop-pytest -q -m "not integration" <files>`: the backend lock is
preinstalled and the runner starts its own disposable database, with no
network. For frontend test files it runs `preloop-frontend-deps`, then
`cd frontend && npx --no-install web-test-runner <files>` (`--no-install`
so a missing tree fails instead of fetching a package). It never runs the
whole suite (CI shards it) and keeps runs under about 5 minutes. A failing
test on the reviewed head is a finding. The default `codex-universal` image has
neither runner, so there the reviewer only uses a test command whose
dependencies are already installed.

Browser tests default to one session at a time in flow containers. Operators
can set `PRELOOP_TEST_CONCURRENCY` to a positive integer to override it; see
[test concurrency](environments-and-recovery.md#backend-and-frontend-tests-in-the-image)
for configuration and resource guidance.

## Review delivery check

A reviewer run can be required to prove that the code host accepted its
review. Set `git_clone_config.review_publication.required: true` on the flow.
Flows created from the Pull Request Reviewer preset carry this block; an
existing flow without its own block is never gated, whatever its source preset
says. Opt each existing flow in only after verifying a consistent deployment:
the API serving MCP calls and all workers must run the intended build, with
the API writing review receipts. No migration or preset catalog sync opts
existing derived flows in. Use `required: false` to opt out.

With the check on, the MCP `update_pull_request` tool records a receipt only
after an approve, request-changes or comment review succeeds on the triggering
pull request. At the end of the run the result carries
`result.review_publication` (`published`, `already_reviewed`, `unverified` or
`not_published`). A run that claimed success without a receipt fails with
`review_publication_incomplete` and keeps its report, with one exception for
API and worker builds that differ during a deploy: when the run holds no
receipt at all but the gateway's own record of its tool calls shows a
succeeded `update_pull_request` review on the triggering pull request, the run
passes with `unverified` (reason `receipt_unavailable`) and the worker logs a
warning. `unverified` is not `published`: nothing proves which head was
reviewed. A receipt for another pull request or head still fails the run.
Receipts are recorded under the project's path, also when the agent named a
GitLab project by its numeric id. The agent's own
`review_posted` claim, the success line and a zero exit code never satisfy the
check. GitLab and Bitbucket receipts do not carry the reviewed head, so they
prove delivery for the current run but cannot justify skipping a head that was
already reviewed. Details: [Flows architecture](../../architecture/flows.md#review-publication-receipts).

### Enable an existing flow

Confirm in your deployment system that the running MCP API and every worker
use the intended image digest or version. Then opt in one canary reviewer
flow and verify receipt writing before enabling other flows.

In the Pull Request Reviewer editor, choose **Require review delivery on
save** and save the flow. A managed GitHub reviewer checks for a matching
approval receipt before posting or editing its Approved summary. If a retry
skips a duplicate review, Preloop checks that the prior receipt belongs to
the same flow and that GitHub still shows that approval on the current head.

On GitLab, Preloop checks the authenticated account ID against the MR
author ID before approving. If they match or either ID is unverifiable,
the tool refuses the entire approval call before writing anything. Only
after this explicit refusal may the reviewer submit findings once with
`review_action="comment"` and a neutral body. That call goes through its
own access checks. A successful comment appears as **Comment only**.

To post or edit a marked **Approved** summary on GitLab, the latest receipt
for this run, repository and MR must record an approval. A comment receipt
cannot support that claim. Check the current head and pipeline in GitLab
before merging. If GitLab denies a discussion or a request times out,
inspect the MR for earlier writes before taking further action.

**Keep a successful GitHub check while retrying the same PR commit** is
optional and off by default. Enable it only if you want to keep the original
check visible during a retry. The retry still has to prove delivery. If
the only failure is a missing receipt, Preloop records the failed retry
and leaves the GitHub status alone. Other failures still update GitHub.
Leave the option off if each retry must block merging until verification.

To configure this through the API, use an account API token permitted to
view and edit the flow. Set `PRELOOP_URL` to your
instance URL, `PRELOOP_TOKEN` to that token, and `FLOW_ID` to the flow's UUID.
The example requires `curl` and `jq`:

```sh
curl --fail-with-body --silent --show-error \
  -H "Authorization: Bearer ${PRELOOP_TOKEN}" \
  "${PRELOOP_URL}/api/v1/flows/${FLOW_ID}" > flow-before.json &&

jq '{git_clone_config: ((.git_clone_config // {}) |
  .review_publication = ((.review_publication // {}) + {required: true}))}' \
  flow-before.json > flow-update.json &&

curl --fail-with-body --silent --show-error --request PUT \
  -H "Authorization: Bearer ${PRELOOP_TOKEN}" \
  -H 'Content-Type: application/json' \
  --data-binary @flow-update.json \
  "${PRELOOP_URL}/api/v1/flows/${FLOW_ID}" > flow-after.json
```

Run the commands in order, continuing only when each succeeds. The PUT
replaces the entire `git_clone_config`, so preserve its existing repositories,
publication mode and other settings as shown. Fetch the current flow before
each edit and coordinate with other editors to avoid overwriting their
changes. Check `flow-after.json` to confirm the saved configuration. To opt
out, repeat with `required: false`.

Trigger the canary on a fresh PR/head that requires a posted review. After it
finishes, fetch `GET /api/v1/flows/executions/{execution_id}/result` with the
same token and inspect `result.review_publication`: `status: published` with
a `receipt_id` confirms that the API recorded a receipt for that execution.
`unverified` / `receipt_unavailable` permits the run to pass but does not
confirm receipt writing; `already_reviewed` relies on an earlier receipt.
Enable the remaining flows individually after the canary is `published`.

## Hold the verdict for a person

To let the reviewer work on its own but have a person confirm each approval,
hold the verdict call, not the whole tool. The reviewer also uses
`update_pull_request` to update the pull request description and, on GitLab,
to add and remove its 👀 reaction. A rule on the tool name alone asks a person
about each of those calls.

Recommended rule on `update_pull_request`:

```yaml
tools:
  - name: update_pull_request
    source: builtin
    approval_route: "pr-review-gate"
    conditions:
      - expression: 'args.review_action == "approve"'
        action: require_approval
        condition_type: simple
        description: "A person confirms each approval"
```

Of the calls the preset makes, this rule holds only the approving verdict. The
preset sends the verdict in a call of its own, with the action in lower case.
Review comments, requested changes and description edits go through. Remove any
rule that holds the whole tool, or it still applies.

- To hold requested changes too, add a second condition with
  `args.review_action == "request_changes"`.
- As a CEL condition (`condition_type: cel`), write
  `has(args.review_action) && args.review_action == "approve"`. Without `has()`
  a call that has no `review_action` cannot be evaluated, and Preloop asks a
  person to be safe.
- The comparison is case sensitive, but the tool also accepts `Approve`. If
  the prompt is your own, or other agents use the tool, write
  `args.review_action.matches("(?i)^approve$")` instead.

If someone pushes while the reviewer works or the verdict waits, a GitHub
approval is refused and nothing is posted. The reviewer is told to look at the
new commits and to approve again with `reviewed_commit` set to the commit it
reviewed.

After a person approves, the approved verdict is posted once with the arguments
that person saw. How the run continues is described in
[Approvals](../../architecture/approvals.md).

## Read-only review posted by Preloop

A restricted CI review that runs with `publication_mode: "read_only"` has no
tracker tools, so the delivery check above does not apply to it. Such a flow
can opt into `git_clone_config.platform_review` instead: after the run
finishes and its result passed the flow's result schema, Preloop posts the
review and a commit status on the reviewed commit with a GitHub App token
that never reaches the run. Turn it on from the flow page (**Post review on
the pull request**) or with `preloop flow review-posting enable`; it needs no
new CI identities. Each execution page shows what was posted and offers
**Publish again** to users who may edit flows. See
[Review and status posted by Preloop](restricted-ci.md#review-and-status-posted-by-preloop).

A schema-valid result is not enough on its own. If the result names the
reviewed commit (`head_sha`, `base_sha`, `merge_base_sha`, `diff_sha256`),
the names must match the admitted revision, and the run must have read the
repository with at least one tool call or command. Otherwise the run fails
and Preloop posts only the error status, never a passing verdict. Add
`head_sha` to your review schema as a required field so every verdict is
bound to the commit it describes. See
[Result binding and repository inspection](restricted-ci.md#result-binding-and-repository-inspection).

A reviewer that cannot finish answers with verdict `error`. The commit status
stays an error, and Preloop posts what the reviewer found as a comment that
says it is incomplete and does not count as a review. See
[Incomplete reviews](restricted-ci.md#incomplete-reviews).

## Estimating and checking review cost

During setup, select a model to see an estimate per review and the run's
spending limit. The estimate uses the selected model's rates and recent
complete attempts on that model when there are at least five. With enough
history on other models, setup can reprice those attempts instead. The range
covers the 10th to 90th percentiles. With little history, compare the small,
typical and large reference changes.

Except for reviews that ran on the selected model, the cached part of the input
is what your own requests on that model read from cache in the last 30 days.
With too few requests to tell, nothing is counted as cached and the estimate
says "without caching".

Without usable rates the estimate is unavailable. The change size affects
actual usage, and reviewing updates can start a new review on each push.

On the flow, **Cost per review** counts each pull request with a confirmed
review once in the selected range. Retries on those pull requests count
toward the cost. Attempts on requests with no confirmed review appear
separately. Check the coverage beside the mean and open a run to see its
contribution. [Delivery reports](delivery-report.md#in-the-console) explain
how review cost fits into the total for a pull request.

## Current limits

- No tracker-side relation read (GitLab's `/merge_requests/:iid/closes_issues`
  endpoint is not wired into the tracker client, so the body and branch are
  the only sources).
- No cross-tracker resolution: an issue in a repository this account does not
  sync reads as `UNCLEAR`.
- No follow-up issue creation. The section is written so its follow-up lines
  can be pasted into a new issue by a human.
