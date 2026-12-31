# Review and status posted by Preloop

Editions: Preloop (open source). Contributor documentation for this repository.

Design note and threat model for `git_clone_config.platform_review`: after a
read-only review run finishes and its result passed the flow's result schema,
the control plane posts one pull request review and one commit status on the
commit that was reviewed. The run itself never holds a credential that can
write to GitHub.

User guide: [Restricted CI: Review and status posted by Preloop](../guide/flows/restricted-ci.md#review-and-status-posted-by-preloop).

Operator recovery records a separate source on the App binding, with the
original execution as retry lineage and the operator account user as
requester. A transactional reservation admits one recovery at a time per
originating execution; a further attempt is admitted only after the previous
one ended without a result. For the original execution only, an operator
may also recover a validated agent failure with an explicit error verdict
bound to the original head and base commits. The runner's own failures (`runner_unavailable`, `runner_error`)
start the same recovery without an operator, bounded by
`native_review_automatic_recoveries` and marked `recovery_automatic` on the
binding in place of a requester. Recovery does not depend on the flow revision of
the original run: the flow as configured now must admit the review. Dispatch,
lease issuance and publication require the original candidate and current App
admission, including a live check for a closed or changed pull request.

The signed-in account owner can confirm one recovery for a project removed
from automatic triggers on an enabled, hosted, shared read-only flow with
other trigger projects. The binding records the owner and the confirmed
flow revision. Admission and publication recheck both, the retained checkout,
posting scope and the unchanged same-repository candidate. Only trigger
membership is waived. Automatic triggers, CI credentials and project lists
stay unchanged.

Operator surfaces: the flow page card **Post review on the pull request**
(`frontend/src/components/flow-platform-review-card.ts`), the execution page
section **Posted on the pull request**
(`frontend/src/components/execution-platform-review.ts`) and
`preloop flow review-posting` (`cli/internal/cmd/flow_review_posting.go`).
They read and write only the configuration and endpoints described here.
Code: `backend/preloop/services/platform_review.py`. Tests:
`backend/tests/services/test_platform_review.py` (every test named below is in
that file).

## Route decision

Two routes were considered for "a shared review flow leaves a review and a
status on the pull request".

- **(a) The run stays read-only and the control plane posts.** Chosen.
- **(b) A write-capable shared flow** in which the agent holds a token scoped
  to review, comment and status.

Reasons for (a):

1. GitHub has no permission for "review and comment" that excludes "close,
   reopen and edit the pull request". Creating a review and updating a pull
   request (`PATCH /repos/{owner}/{repo}/pulls/{pull_number}`: state, title,
   body, base) both need `pull_requests: write`
   ([permissions required for GitHub Apps](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps)).
   Under (b) the model would hold a token that can close or rewrite a pull
   request. Under (a) that token exists only inside controller code that can
   send two write requests and nothing else.
2. Shared project selection exists only in read-only mode. Route (a) leaves
   that boundary alone. Route (b) needs a new shared write mode with its own
   cross-repository analysis.
3. The posted text is built by a fixed server template from validated
   fields. A prompt-injected model cannot choose the target, the action or
   free-form markup.
4. Publishing a finished review again needs no model run: it is the same
   controller step.
5. It is the least-privilege option.

Cost of (a): the model cannot reply in threads or react during the run.
Inline comments come only from structured findings in the result.

## Who acts, and with what

| Actor | Credential | Can write to GitHub |
| --- | --- | --- |
| Container, model, approval hook | read lease: `contents: read` on one repository; one more for each [submodule](../guide/flows/restricted-ci.md#submodules-in-a-read-only-review) the base commit uses | no |
| CI identity (the caller's CI key) | Preloop CI key | no; it can ask Preloop to publish its own execution |
| Control plane, publication step | publish lease, see below | one review, one commit status |

The publish lease is a GitHub App installation token minted for one
publication attempt:

- requested with `repositories: [<the bound repository>]` and
  `permissions: {"pull_requests": "write", "statuses": "write"}`. No
  `contents` permission is requested, so the token cannot push, merge
  (`PUT .../pulls/{n}/merge` needs `contents: write`) or read source;
- only what the attempt needs: `statuses: write` alone when no review is
  posted, `pull_requests: write` alone when the flow sets no status;
- accepted only when GitHub's response lists exactly that repository and
  exactly those permissions plus the implicit `metadata: read`
  (`mint_repository_lease`, `profile=`);
- minted after the execution is terminal, never placed in an execution
  context, an environment variable, a log line or an API response;
- used through one class (`_GitHub`) that refuses any request other than:
  `POST .../pulls/{n}/reviews`, `POST .../statuses/{sha}`, and reads of that
  pull request, its files, its reviews and that commit's statuses;
- revoked when the attempt ends, whatever the outcome. GitHub's one hour
  expiry is the fallback.

## What is posted

Only fields of the stored result, and only when all of these hold (one
exception: [incomplete reviews](#incomplete-reviews)):

- the execution is `SUCCEEDED`;
- the result passed the schema gate when it was captured;
- the same stored result passes the flow's current `result_schema` again at
  publication time;
- `verdict` is one of the values the schema's enum admits and the flow maps
  it explicitly.

Fields read: `verdict`, the summary (`summary`, else `review`, else
`overview`), `findings[]` and `checked[]` (or `checks[]`). A finding's text
is the first non-empty string among `body`, `description`, `message`,
`detail`, `problem`, `issue`, `finding` and `summary`. Its location is
`path` or `file` with `line` (a decimal string counts as a line), or, when
there is no path, a `location` or `where` string of the form `path`,
`path:LINE`, `path:LINE-LINE` or `path#LLINE`. Every other member of the
finding is a labelled block, in the order the result schema declares the
properties. A value that is not a string, number, boolean or list of
strings is counted in that finding ("2 fields not shown"), and a value cut
for length says "text shortened". A finding with no title is headed by its
number, severity and location. Nothing a finding holds is dropped without
the review saying so. The template adds the reviewed commit, a link to the
execution built from server configuration, and a hidden marker. The result
still cannot choose the repository, pull request, commit or review action.

### Escaping rule

Every model-written string goes through `plain_text`:

1. A value that is not a string becomes empty.
2. Control, format, surrogate, private-use and unassigned characters are
   dropped. This removes bidirectional overrides and zero-width characters.
3. The text is cut to the field's cap.
4. A well-formed inline code span (one pair of backticks on one line, no
   backtick inside) is kept as a code span, so identifiers the model marked
   as code read as code. GitHub interprets nothing inside a code span.
5. Everywhere else, each character that can start or delimit Markdown or
   HTML (`` \ ` * _ [ ] < > & # @ ~ | ! $ ``) is written as a numeric
   character reference such as `&#95;`. GitHub shows the character and never
   treats a reference as markup: no tag, comment, link, image, emphasis,
   table, strike-through or math. Ordinary text, dots, dashes and
   parentheses stay as typed, so `calculator.py` reads `calculator.py`.
6. A character that only matters at the start of a line (list markers,
   rules, heading underlines, the delimiter of an ordered-list number, a
   leading `/`) is written as a reference when it is first on its line.
7. A zero-width space is inserted after `@` and `#`, between a URL scheme's
   `:` and `//`, inside `www.` and inside `GH-<digit>`: no mention, no issue
   or pull request reference (so no closing-keyword target and no
   cross-reference on another issue), no bare-URL autolink.

File paths are shown as code spans (`code_span`): `src/calculator.py:12`.
A path that contains a backtick cannot be a code span and goes through
`plain_text` with step 4 off.

Multi-line fields are emitted as block quotes, so no model line starts at
column zero.

Caps: body 60,000 characters, summary 4,000, 50 findings in the body (the
rest are counted, with a pointer to the execution), title 200, finding body
2,000, 8 extra fields of 2,000 characters (labels 80), 20 inline comments,
30 checked items of 200.

### Inline comments

A finding becomes an inline comment only when its path equals a file name
in the pull request's file list and its line is a line of the new side
inside a diff hunk. The path and line come from `path` or `file` with
`line`, or from a parsed `location` / `where`. The comment carries the same
blocks as the body entry. Every finding is also in the body, so a rejected
inline position costs nothing: if GitHub answers 422 to a review with inline
comments, the same review is sent once more without them.

## Where

Repository, pull request number and head SHA come from the execution's own
`ci_review_binding`, written by the controller when the trigger was accepted.
They never come from the result, the prompt, the flow text or the caller.
The request body cannot name the repository, pull request or commit; it
carries only optional preconditions.

Before any write the step re-runs the dispatch authorization of the
execution's own identity (`authorize_dispatch`): the identity is active, its
project is still on the flow's allowlist with the same tracker, its
provisioning snapshot still matches the flow, and its grant still holds
`flow:trigger` or `execution:review:publish`. It then reads the pull request
and requires the provider's pull request id, repository id and repository
name to equal the binding.

What must still be in place for that check, and the response for each
refusal, is in the user guide:
[What must still be in place when you publish](../guide/flows/restricted-ci.md#what-must-still-be-in-place-when-you-publish).

In a shared flow, execution A cannot post on project B: A's binding names A's
project, the lease is minted for A's repository only, and GitHub enforces the
repository on the token.

Pinned extra read repositories (a separate feature) are read leases. The
publish lease is only ever minted for the bound repository.

## Tracker event

A signed GitHub `pull_request` delivery can admit the same read-only review
without a CI identity. The execution stores version 2 of
`ci_review_binding` (`EventReviewBinding`): `version: 2`,
`source: tracker_event`, and no `principal_id` or `key_id`. The fields come
from the flow, the tracker row the signature resolved, and a server-side
`GET /repositories/{id}/pulls/{number}` with that tracker's installation
token (**Pull requests: Read**). They do not come from the result, the
prompt, the flow text, or the caller. A failure to mint the installation
token is retried, the same as an HTTP 5xx. A 403 or 404 does not start a
run.

`base.repo` must always be the bound repository. By default, `head.repo`
must match it too, so a fork starts no posting run. A fork carrying
`preloop-review` can opt in when GitHub proves its latest application was
by someone with write, maintain or admin on the base repository. With the
tracker's installation token, Preloop paginates
`GET /repositories/{id}/issues/{number}/events`, selects the latest labeled
or unlabeled event for that exact label, and reads
`GET /repositories/{id}/collaborators/{actor}/permission`. Neither the
webhook sender nor the pull request author's association proves permission.
These server reads cannot be supplied by the pull request author.

The immutable version-2 binding records `fork_label_event_id` for an opted-in
fork; older bindings without it retain the same-repository rule. The current
label application and permission are re-read for every run, at launch and
before publishing. A removed label, a replaced application or a loss of
maintainer permission prevents a pending post. Provider 5xx responses retry.

For opted-in forks, `labeled` with this exact label joins opened,
synchronize, reopened and ready-for-review. New commits remain eligible
while the label stays present; no reapplication per head is required.
The normal trigger selection and filters still apply. Label deliveries
currently normalize to `pull_request_opened`, so that type must be selected
for the label application to start a run. Same-repository pull requests
still do not start runs on label actions. `edited` remains excluded.

A fork has the same template, caps and evidence floor. It widens who can
cause account model spend and an App-authored review: an outside contributor
can push commits to an opted-in pull request. There is no new rate limiter.
The read lease remains `contents: read` on the base only. Checkout fetches
`pull/{number}/head` from the base and checks it against `head_sha`. The
publish lease is minted for the base slug, with `pull_requests: write` and
`statuses: write` as configured; the review and status target the base.
`head.repo` is never a lease repository, clone URL or post target.

Version 1 is unchanged. `authorize_dispatch` returns None for a version-2
row and does not call `authorize_principal`. At launch and before every
publish attempt, `authorize_event_review` re-checks the flow, the project,
the tracker, and that the installation is not suspended. The publish step
requires the base repository to match, plus the head repository for bindings
without fork opt-in, and still skips a moved head or a closed pull request.
For opted-in forks it also rechecks the live label application id and the
actor's permission immediately before each review and status write,
including an inline-position fallback retry. The pre-lease check alone
cannot authorize a later write.

`platform_review.source` is `tracker_event` or `restricted_ci`.
`posted_by` stays `automatic` or `manual`.

## Incomplete reviews

A run whose reviewer finished normally and answered `verdict: error` is
`FAILED` with `agent_reported_failure`. `plan_publication` plans no review for
it, and the status is `incomplete_state`. When the plan is also `incomplete`,
the result is posted as a `COMMENT` review whose first visible line says that
it does not count as a review. `verdict_actions` and `verdict_states` are not
consulted, and there are no inline comments, because their threads would have
to be resolved and do not say that they are provisional.

The plan is `incomplete` only when the result passes the schema now and at
capture, has a non-empty narrative, meets the evidence level, and integrity
evaluation rejects it for `review_declared_incomplete` and nothing else. An
unread diff, another commit, a degenerate text, a crash, a limit or a timeout
stays status-only. The target checks, escaping, size limits, nonce adoption
and read-back are those of a completed review.

Readers must not take it for a review:

- the row keeps `state` `status_only` (`skipped` without a commit status) and
  `reason` `run_not_succeeded`; only `review_state` is `incomplete`. Readers of
  delivered reviews require `posted` in both columns.
- no `review_publication_receipt` is written, and `posted_by` stays `none`.
- its hidden first line carries `outcome=incomplete`. Reconciliation of
  implementation threads, `get_pull_request.head_reviews` and the repository's
  own review trigger skip a bot review that starts with it.

There is no setting: `platform_review` is the consent to post what a review
run found, and `enabled`, `mode` and `project_ids` apply unchanged.

## Exact commit

The review is created with `commit_id` equal to the bound head. The status is
created on that SHA.

**Moved head: the review is skipped and the status is still set on the
reviewed SHA.** The status is true for that commit and GitHub evaluates
required statuses on the current head, so it cannot make a newer commit look
reviewed. A review on a commit that is no longer the head would be read as
feedback on the current code, so none is posted
(`review_reason: head_moved`). A closed or merged pull request also gets no
review (`pull_request_closed`). A verdict is never attached to a commit that
was not reviewed.

## Status semantics

- `status.context`: default `preloop/review`. Keep it stable so a branch
  protection rule can require it.
- `status.verdict_states`: explicit state (`success`, `failure`, `error`) for
  every verdict in the schema's enum. Saving the flow fails if one is
  missing.
- `status.incomplete_state` (`error` or `failure`, optional): set with the
  neutral description "Review did not complete; no verdict for this commit"
  when the run stopped, failed or returned no valid result, so a required
  status is not left waiting forever. Without it no status is set for such
  runs.
- No `pending` status is set at trigger time. All writes stay on the
  completion path; a required context that has not reported shows as
  expected in GitHub.
- The description is fixed text plus the verdict from the enum; the target
  URL is the execution in the console.

Commit statuses were chosen over check runs: `statuses: write` is narrower
than `checks: write`, and a status is what a branch protection rule requires
by context name.

## Review action

`COMMENT` unless `verdict_actions` maps the verdict to `approve` or
`request_changes`. Nothing implies an approval.

## Idempotency and replay

One row per execution in `platform_review_publication` (unique on
`execution_id`). An attempt first claims the row with a single statement
(insert, or a conditional update of a failed or abandoned row), so two
workers never both publish. Each provider write is recorded as soon as GitHub
confirms it and is never repeated by a later attempt.

If a worker dies between GitHub accepting the review and the row being
updated, the next attempt lists the pull request's reviews and adopts the one
that carries this row's random nonce, the bound commit and a bot author. The
nonce is unknown to anyone before the first post, so a stranger cannot plant
a review that suppresses ours.

After each write the step reads it back from GitHub and compares actor (an
App bot), target (commit, context, target URL) and content (body digest,
state). When the object just written is not visible yet (the review read is
not found or has no body, or the status list does not contain the new id),
the step reads again a few times over a few seconds
(`READBACK_RETRY_DELAYS`). Only an object that is present and different is
`readback_mismatch`. That failure is final for an automatic attempt: it is
not cleared by retrying, and a person has to look. The record's
`readback_check` names the comparison (`review_absent`, `review_actor`,
`review_commit`, `review_state`, `review_body`, `status_absent`,
`status_state`, `status_context`, `status_target_url`) and the attempt logs
that value with the execution id, never the body.

Still not visible after the waits is `readback_pending`, which is retryable.
The review id and the status id stay on the row. The sweep and the publish
call finish it by reading those ids and comparing them with the body digest
and the status target URL stored when they were sent. That pass does not
call a create endpoint. A row posted before those were stored is compared
with a fresh render, and a difference stays failed. A `readback_mismatch`
row that already holds an id is not swept. An explicit publish call (a person, or an identity
with `execution:review:publish`) runs the same verification. A match
completes the record as posted. A present difference stays failed and names
the check. A mismatch recorded before `readback_check` existed has a null
check. The claim keeps that reason, and the explicit call still reads the
ids rather than marking the row posted.

Automatic publications deferred for late evidence keep an in-process timer
until `end_time + EVIDENCE_SETTLE_AFTER` (30 seconds). It holds only execution
and account ids, opens a fresh session at the deadline, and rechecks all
publication gates. Normal finish-to-post time is 30 seconds plus provider
write/read-back latency. The committed terminal execution is the durable
fallback: after a restart the monitor sweep selects it as soon as the same
settle window expires, without the former two-minute exclusion. Both callers
must win the existing exclusive claim before writing, and both reuse stored
provider ids and receipts. The projection reports `evidence_settling` until
the deadline, then `awaiting_sweep` until claimed, with a fallback deadline
of the settle time plus one configured monitor interval. Overdue deadlines
stay visible rather than moving forward on each read. Runs outside the
sweep's opt-in cutoff or 24-hour lookback instead name the explicit publish
call with `explicit_publish_required` and no automatic deadline. Automatic
calls with no claim apply that same cutoff, including when a waiting timer
survives posting being disabled and re-enabled. Existing claims and explicit
publish calls can still complete.

## Posting modes and caller preconditions

`platform_review.mode` is `automatic` (the default, and what a block without
`mode` means) or `manual`; `enabled: false` is off. Only automatic posts from
the completion path (`FlowExecutionOrchestrator._publish_platform_review`)
and from the sweep (`unclaimed_execution_ids` excludes manual flows, and a
retry left over from automatic mode is closed with `manual_mode`). A failed
manual attempt is never retried automatically.

The explicit publish call takes optional caller preconditions
(`expected_head_sha`, `expected_base_sha`, `expected_result_sha256`,
`expected_flow_revision`). They are compared three times: against the stored
binding, result digest and flow revision before the row is claimed; against
the flow and execution re-read inside the claimed attempt; and, for the
commits, against the live pull request after the lease is minted and before
the first write. A mismatch raises `PreconditionFailedError` before any
provider write, the row ends `failed` / `precondition_failed` (not
retryable, reclaimable by the next explicit call) and the API answers 412.
The digest is the existing `result_sha256` over the restricted result
projection (`review_completion_evidence.result_sha256`), so a CI identity
compares exactly the document it read. Who posted (`automatic` or `manual`)
is recorded as a completion fact on the execution and projected as
`posted_by`; every attempt writes an audit entry `platform_review_publish`.

## The record

`platform_review.status` on the execution says what is on the provider:

| `status` | Review | Commit status | Typical `reason` |
| --- | --- | --- | --- |
| `pending` | not attempted yet | not attempted yet | none |
| `publishing` | attempt in flight | attempt in flight | none |
| `posted` | posted | posted, or not configured | none |
| `status_only` | none, by rule, or `incomplete` | posted | `run_not_succeeded`, `result_not_valid`, `verdict_unmapped`, `head_moved`, `pull_request_closed` |
| `skipped` | none, or `incomplete` | none | same reasons, when no status applies |
| `failed` | see `review` | see `commit_status` | the failure |

`posted` always means a review is on the pull request. A run that did not
succeed and only received the `incomplete_state` status reads `status_only`
with `review: "skipped"`, never `posted`. With an incomplete review it reads
`review: "incomplete"`.

## Failure isolation

A posting failure never changes the execution's status or stored result. It
is recorded on the publication row with a stable reason and is visible on the
execution, its result and the publish endpoint. Retryable failures (GitHub
unavailable, rate limits) are retried by the execution monitor with
exponential backoff (1, 2, 4, ... minutes, capped at one hour) for at most
six attempts. The same sweep takes over a claim that was left `publishing`
for more than ten minutes (a cancelled attempt, a worker that died), and
publishes finished executions that no worker claimed, for example after an
operator stop. It considers only executions that finished after posting
was turned on (the server sets `platform_review.enabled_at` when the block
is saved enabled and keeps it across later saves), so turning the opt-in on
never reaches back to earlier runs and an unrelated flow edit drops nothing.
The explicit publish call can still publish an earlier run. A pending retry of a flow that has since opted out is
closed with `platform_review_disabled`. After the attempts are used, or for
a non-retryable reason, an explicit publish call retries.

## Opt-in and identities

`platform_review` is off by default and accepted only with
`publication_mode: read_only`; every other publication key stays rejected in
that mode. Saving the opt-in also requires `validate_result: true`, a
`result_schema` with a required string `verdict` enum, and a GitHub App
tracker for every repository (a personal access token cannot be limited to
one repository and two permissions).

The flow's posting settings are not part of a CI identity. An identity's
provisioning snapshot records its repository, tracker, `publication_mode`
and selection mode; `platform_review` is not in it, and the block is not
validated when an identity authenticates. Turning posting on, changing it or
turning it off leaves every existing identity valid for what it could
already do. This is safe because the identity gains nothing: the write is
made by the control plane with its own per-publication token, on a target
taken from the execution's binding, and only an administrator who may edit
the flow can turn it on. (The first release of this feature did record the
posting capabilities in the snapshot and invalidated identities when they
changed. That key is now ignored when a stored snapshot is compared, so
identities provisioned by that release keep working.)

The only identity-facing addition is the explicit publish call, behind the
separate action `execution:review:publish`. An administrator adds it to an
existing identity with `PATCH /api/v1/ci-identities/{id}` (`grant` with the
added action and `extend_keys: true`), which widens the grant and the
identity's active keys in place; nothing is reissued.

Broken posting settings (for example `validate_result` turned off later)
stop posting with `configuration_invalid`; they do not affect triggering or
reading.

## Threats and tests

| # | Threat | Control | Test |
| --- | --- | --- | --- |
| 1 | The run obtains a write credential | publish lease minted only after the run is terminal, in the control plane; container context holds the read lease only | `test_container_context_of_an_opted_in_flow_has_no_write_credential` |
| 2 | The lease can push, merge or reach another repository | one repository, no `contents`; GitHub's returned scope must match exactly | `test_publish_lease_is_one_repository_two_permissions_and_revoked`, `test_broader_permission_set_returned_by_github_is_refused`, `test_no_publish_profile_carries_contents`, `test_lease_for_one_repository_cannot_write_to_the_other` |
| 3 | The lease is used for another call (close, edit, merge) | fixed request allowlist; the tests assert the complete list of writes | `test_valid_result_posts_one_review_and_one_status_on_the_bound_commit` |
| 4 | A prompt-injected result mentions people, links out, closes issues, hides HTML or commands a bot | fixed template, `plain_text` on finding text, labels and values, caps | `test_plain_text_neutralises_mentions_links_html_and_commands`, `test_rendered_review_contains_no_model_markup_and_respects_caps`, `test_object_field_is_counted_and_labels_are_escaped`, `test_paths_render_in_code_spans_without_backslashes`, `test_path_that_could_leave_a_code_span_is_rendered_as_text`, `test_ordinary_text_is_left_readable` |
| 5 | The result names another pull request, repository or commit | target only from the binding; unknown result fields are not read | `test_result_naming_another_pull_request_is_ignored`, `test_publish_request_cannot_name_a_target` |
| 6 | Shared flow: project A's run or key posts on, or reads, project B | binding, per-repository lease, principal-owned queries | `test_two_projects_on_one_shared_flow_never_cross`, `test_ci_identity_cannot_publish_another_principals_execution` |
| 7 | A verdict lands on a commit that was not reviewed | `commit_id` and status SHA from the binding; moved head skips the review | `test_moved_head_skips_the_review_and_keeps_the_status_on_the_reviewed_sha`, `test_closed_pull_request_gets_no_review`, `test_pull_request_identity_mismatch_is_refused` |
| 8 | An invalid, stopped or failed run posts a verdict; an incomplete review is taken for a review | plan requires SUCCEEDED, stored validity and re-validation | `test_invalid_stopped_and_failed_runs_post_no_verdict`, `test_stored_result_that_no_longer_matches_the_schema_is_not_posted`, `test_incomplete_run_posts_nothing_without_incomplete_state`; `test_platform_review_incomplete.py` |
| 9 | Retries, restarts or republish calls duplicate the review | claim row, recorded writes, nonce adoption | `test_duplicate_delivery_and_republish_post_once`, `test_live_claim_blocks_a_concurrent_attempt`, `test_lost_response_after_posting_is_adopted_not_reposted`, `test_review_with_a_foreign_marker_is_not_adopted` |
| 10 | What GitHub holds differs from what was sent | read-back of actor, target and content; a lag is retried, a present difference is final and an explicit call can repair a record whose provider state matches | `test_read_back_mismatch_is_recorded_and_never_cleared_by_a_retry`, `test_present_difference_stays_final`, `test_review_that_stays_invisible_is_pending_then_verified`, `test_explicit_repair_of_a_different_body_stays_failed` |
| 11 | A posting failure corrupts or hides the review result | isolation, bounded retry, explicit recovery | `test_posting_failure_leaves_status_and_result_untouched_then_recovers`, `test_automatic_retries_are_bounded`, `test_unexpected_error_during_publication_is_recorded_not_raised`, `test_completion_path_swallows_a_publication_crash` |
| 12 | Enabling posting hands an identity new authority, or breaks it | posting uses the control plane's own token; the snapshot ignores posting settings; republish needs an explicit action added by an administrator | `test_existing_identity_survives_adding_changing_and_removing_posting`, `test_first_run_after_enabling_posts_with_the_existing_identity`, `test_snapshot_written_by_an_earlier_release_is_honoured`, `test_what_must_invalidate_an_identity_still_does`, `test_publish_action_is_added_to_an_existing_key_in_place`, `test_broken_posting_settings_block_posting_but_not_the_identity` |
| 13 | A CI key turns the opt-in on, or publishes without the action | flow routes deny CI keys; `execution:review:publish` | `test_ci_identity_cannot_enable_the_opt_in`, `test_publish_needs_the_explicit_action` |
| 14 | The opt-in is used with a credential that cannot be narrowed | save-time and publish-time tracker check | `test_opt_in_is_rejected_for_personal_token_and_non_github_trackers`, `test_opt_in_is_accepted_in_read_only_mode_only` |
| 15 | Access continues after admission is removed | dispatch authorization re-run before every attempt | `test_project_removed_from_the_flow_revokes_posting`, `test_disabled_identity_revokes_posting`, `test_identity_with_neither_trigger_nor_publish_cannot_cause_a_post` |
| 16 | An approval is posted without anyone asking for it | explicit `verdict_actions` only | `test_approve_and_request_changes_only_by_explicit_mapping` |
| 17 | The App lacks `statuses: write` and the status is silently dropped | review-only lease, recorded reason | `test_missing_statuses_permission_posts_the_review_and_says_why` |
| 19 | A cancelled attempt or dead worker leaves a review unposted forever | interrupted attempts are recorded retryable; stale claims are taken over | `test_attempt_cancelled_after_the_claim_is_completed_by_the_next_sweep`, `test_claim_abandoned_by_a_dead_worker_is_due_and_completed` |
| 20 | Stale retries of opted-out flows crowd out real ones; the sweep reaches back before the opt-in | retry closed on opt-out; sweep limited to runs that finished after posting was enabled | `test_retry_of_a_flow_that_opted_out_leaves_the_queue`, `test_sweep_is_bounded_by_when_posting_was_enabled_not_by_later_saves`, `test_enabled_at_is_set_by_the_server_and_kept_across_saves` |
| 18 | With the opt-in off anything changes | no claim, no lease, no call | `test_opt_in_off_mints_no_lease_and_makes_no_call`, `test_completion_path_does_nothing_without_the_opt_in_or_a_ci_binding` |
| 21 | A manual-mode flow posts without the caller asking | completion path and sweep post only in automatic mode; manual failures are not retried | `test_platform_review_manual.py`: `test_execution_finish_posts_only_in_automatic_mode`, `test_sweep_never_posts_for_a_manual_flow`, `test_failed_manual_attempt_is_not_retried_automatically` |
| 22 | A review is posted for a result, commit or flow configuration other than the one the caller validated | caller preconditions checked before the claim, inside the attempt and against the live pull request before any write | `test_platform_review_manual.py`: `test_each_mismatching_precondition_refuses_with_412_and_can_be_corrected`, `test_commit_moved_between_the_check_and_the_post_writes_nothing`, `test_result_changed_after_the_first_check_is_caught_at_post_time`, `test_flow_changed_after_the_caller_reviewed_it_refuses` |
| 23 | A forged or replayed webhook starts a run that posts | Signature check stays the only ingress. A second copy of the same delivery does not create a second execution. The binding is built from the tracker row and the server read, and it is immutable. | `test_forged_signature_never_starts_a_run`, `test_replayed_delivery_posts_once` |
| 24 | An event for repository B posts on A | Project and slug come from B's repository id. The lease and the review URL use B's slug. | `test_event_for_repository_b_posts_on_b_only` |
| 25 | The payload names a different head than the one reviewed | The stored head is the server-read head, and it must equal the webhook head or no row is created. A later push skips the review and sets the status on the stored SHA. | `test_webhook_head_that_disagrees_with_the_server_read_starts_nothing`, `test_moved_head_on_an_event_run_skips_the_review_and_keeps_the_status_on_the_reviewed_sha` |
| 26 | A fork pull request steers a review or starts one without maintainer consent | Forks require a live `preloop-review` label whose latest application and actor's write, maintain or admin permission are read from GitHub. Read and publish leases, checkout URL, review and status target the base only; `head.repo` never names a target. Label removal or replacement prevents the pending post. | `test_fork_pull_request_starts_no_posting_run`, `test_fork_pull_request_posts_on_the_base_repository_only`, `test_label_actor_without_write_starts_nothing`, `test_fork_label_removed_before_publish_skips_the_post`, `test_fork_label_proof_cannot_use_an_old_or_unrelated_application` |
| 27 | A user who cannot edit the flow causes a post by opening a pull request | The run starts only for a flow an administrator enabled, on a project in `trigger_project_ids`, for an allowlisted action, and only when `trigger_config` matches. Cost is the flow's existing limits and the account kill switch. One active run per pull request and `supersede_on_update` bound how many runs one pull request can start. There is no new rate limit. | `test_opening_a_pull_request_posts_only_inside_the_flow_filters` |
| 28 | Posting continues after the project is removed or the installation is suspended | `authorize_event_review` before every attempt. Project removed or flow disabled is `admission_revoked`. `suspended_at` set is `installation_suspended` and is not retried. | `test_project_removed_from_the_event_flow_revokes_posting`, `test_suspended_installation_stops_posting_without_a_retry` |
| 29 | A review is posted for a run whose record of what the reviewer read is incomplete | `platform_review.evidence` is `captured` or `complete`; the publication plan refuses with `evidence_incomplete` and the incomplete commit status, and a caller `expected_evidence` can only tighten that | `test_platform_review.py`: `test_captured_posts_when_records_are_complete`, `test_captured_posts_when_the_only_incomplete_record_is_a_masked_credential`, `test_captured_refuses_incomplete_evidence`, `test_complete_refuses_a_masked_credential`, `test_automatic_sweep_and_explicit_publish_agree_on_the_evidence_gate`, `test_later_publish_succeeds_once_nothing_is_missing`, `test_late_gateway_evidence_is_not_refused_or_posted_early`, `test_publish_reads_the_stored_records_once`, `test_status_projection_does_not_read_tool_evidence`; `test_platform_review_manual.py`: `test_expected_evidence_refuses_with_412_and_cannot_loosen_the_flow_setting`, `test_explicit_publish_answers_409_while_evidence_may_still_arrive` |
| 30 | A shared flow posts for, or starts an event review for, a project the administrator did not choose | `platform_review.project_ids`: checked at `publish_platform_review` on the project of the stored binding (both versions), again inside the attempt, closed with a terminal `skipped` publication when a run finishes outside the list (so a later widening of the list neither sweeps nor publishes it), in `build_event_review_binding` (no execution inserted) and in `authorize_event_review`; save refuses an id outside `trigger_project_ids`; the allowlist write prunes the list | `test_platform_review_project_scope.py`: `test_event_on_the_unlisted_project_inserts_no_execution`, `test_ci_run_of_the_unlisted_project_finishes_and_is_not_posted`, `test_sweep_closes_runs_outside_the_list_without_posting`, `test_unpublished_run_is_not_posted_after_its_project_is_added`, `test_automatic_finish_outside_the_list_records_a_terminal_skip`, `test_sweep_skips_the_run_after_its_project_is_added`, `test_explicit_publish_is_refused_before_and_after_the_list_grows`, `test_new_run_started_after_the_project_is_added_is_posted`, `test_run_stopped_outside_the_worker_is_not_posted_after_a_quick_widening`, `test_explicit_publish_out_of_scope_is_refused_with_its_own_reason`, `test_user_publish_out_of_scope_answers_409`, `test_ci_identity_publish_out_of_scope_answers_409`, `test_binding_project_decides_never_the_caller`, `test_project_removed_from_the_list_while_in_flight_is_not_posted`, `test_list_change_between_check_and_claim_is_not_posted`, `test_empty_list_posts_for_no_project`, `test_save_accepts_a_member_and_refuses_an_id_the_flow_does_not_admit` |
| 31 | Adding a posting list changes anything for a flow without one | absent or null is every project; no new key is stored or returned | `test_unset_list_starts_from_any_admitted_project_and_posts_ci_runs`, `test_explicit_null_list_is_the_same_as_unset` |
| 32 | A review is posted although the reviewer saw only part of a diff read, and nothing says so | Not refused. Hosted Codex cuts each tool result to a per-result limit (for a custom model, one tenth of its context window in tokens, at most 64,000; see `restricted-ci.md`, "Tool output limit and clipped results"). A result Codex cut is stored with `agent_clipped: true` and Codex's original token count, kept separate from Preloop's own `truncated`, and leaves `capture_complete` true. `tool_evidence` counts `agent_clipped_results`, and `bound_reads`, `clipped_bound_reads` and `unknown_bound_reads` for successful bound reads joined to their result by call id. The inspection floor is not proof of coverage; a controller checks `clipped_bound_reads == 0` and `unknown_bound_reads == 0` before publishing | `test_platform_review.py`: `test_summary_counts_a_clipped_bound_read`, `test_summary_reports_zero_clips_for_a_whole_read`, `test_running_session_read_is_unknown_not_whole`, `test_clipped_unrelated_result_is_not_a_bound_read`, `test_clipped_diff_read_still_posts_under_captured`; `test_execution_tool_evidence.py`: `test_clipped_exec_result_is_recorded_and_stays_complete`, `test_sentence_elsewhere_in_a_result_is_not_a_clip` |
| 33 | A failed or tampered execution is turned into a posted review | Human owner/admin only; controller capture provenance and a narrow failure allowlist; no stop, timeout or prior gate rejection; shared pure native selection and schema/binding/inspection/integrity evaluation; captured evidence floor and the configured stricter level; unchanged stored flow revision; preview digest rechecked with flow/execution locks; atomic outcome/audit receipt; normal publication authority, target checks and unique claim, with the recovered base SHA pinned on periodic attempts too | `test_execution_refinalize.py`: `test_envelope_is_not_authority`, `test_tampered_evidence_cannot_promote`, `test_live_rejection_and_timeout_receipts_cannot_be_overridden`, `test_flow_edit_cannot_reinterpret_old_answer`, `test_changed_result_invalidates_preview`, `test_base_moved_cannot_post_even_on_periodic_pass`, `test_publication_race_posts_once`; API: `test_ci_identity_cannot_preview`, `test_member_cannot_recover`, `test_agent_credential_cannot_inherit_owner` |
| 34 | A paused project is reviewed without current owner approval | Require explicit console confirmation for the current revision, retained checkout and posting scope. Refuse automatic and stale requests and changed candidates. | `test_paused_project_recovery_requires_owner_confirmation`, `test_paused_project_confirmation_preserves_other_checks`, `test_shared_checkout_does_not_imply_trigger_admission` |

## GitHub App permissions

The App installation that owns the repository needs, under repository
permissions:

- **Pull requests: Read and write** (create the review; read the pull
  request, its files and its reviews).
- **Commit statuses: Read and write** (create the status and read it back).
  Only needed when the flow sets `status`.

**Checks** is not used. **Contents** is not requested by the publish lease
(the read-only clone keeps using `contents: read`).

An installation token cannot exceed what the installation was granted. If
the App does not hold **Commit statuses**, GitHub refuses the combined lease;
Preloop then mints a review-only lease, posts the review and leaves the
publication `failed` with `reason: statuses_permission_missing` (the review
is recorded as posted). An organisation owner has to approve the added
permission on the App installation; a publish call then adds the status
without posting the review again.

## Not covered

- GitLab and Bitbucket. The opt-in is refused for them.
- Threaded replies, reactions, re-requesting review, dismissing an earlier
  review, or updating a previous review in place.
- Fork pull requests are not reviewed by default. Only a maintainer-applied
  `preloop-review` label opts a fork in. Other label actions and
  same-repository label actions do not start posting runs.
- A `pending` status at trigger time.
- Check runs and annotations.
- Verified against GitHub's documentation and a fake GitHub in tests, not
  against a live repository: installation-token label-event and collaborator
  permission reads, that GitHub echoes a review body byte for byte
  (the read-back compares a digest after normalising line endings), that
  reading a pull request works with `pull_requests` permission alone, and
  that a lease request beyond the installation's permissions answers 422.


## Stored execution re-finalization

`POST /flows/executions/{id}/refinalize` defaults to preview. It serves a
controller finalization failure with an intact stored review, including a native
capture transport persisted as the result after worker handover. It cannot
repair an agent answer or waive evidence. See the [operator
contract](../guide/flows/restricted-ci.md#re-finalize-a-saved-review-without-another-model-run).

`review_finalization.select_native_candidate` is a pure decision shared with the
orchestrator: explicit native failures win; otherwise a valid native candidate,
then a valid file candidate, then the native/file for failure diagnostics.
`evaluate_review_document` shares the controller validator and the live
schema → binding/inspection/integrity sequence. Recovery supplies only the
stored binding, verified diff receipt and captured inspection observations.
The tool-evidence gate uses `platform_review.evidence_satisfied`; recovery never
accepts less than captured evidence or a clipped/unknown bound read.

The transport key and result metadata are untrusted. Recovery requires the
controller's `_native_result` decision and completion capture source for an
envelope, refuses nested or unknown transports, and independently checks every
candidate. Controller-recorded gate rejection, stop and timeout evidence always
wins over candidate validity. Missing facts refuse recovery rather than being
inferred from model text. An agent-posted publication receipt requirement is
reported as an unavailable gate for this operation.

The apply digest covers raw stored JSON (including private transport members),
selection, gate outcomes, controller receipt, admission binding and flow
configuration. The existing monotonic `flow_revision` must match the execution;
a caller cannot supply a replacement schema or target. CRUD locks the flow and
execution, rechecks the preview, then atomically stores the selected document,
validation, status and an `execution_refinalize` audit event. The
`startup_receipt._refinalization` mark projects to the human execution read and
console. It records actor/time, previous and new status/category and result
digests. No migration, usage write, agent start or billing event is involved.
Refused applies are audited; previews and idempotent repeats write nothing.

Preview and posting share `publication_context` and `review_target_refusal`.
Preview performs no publication claim or provider write. Apply hands off to
`publish_platform_review` in automatic mode; manual mode, automatic recovery
cutoffs, closed posting scope and previous publication claims retain their
meaning. Every later attempt for a recovered run also requires the recorded
flow revision/result digest and exact bound base SHA. The existing unique
publication row and claim protocol arbitrate concurrent calls and the sweep.
