# Delivery Report preset

**Delivery Report** (`backend/presets/022-delivery-report.yaml`, slug
`delivery-report`) is a scheduled flow with tracker writes off by default.
See what landed, what the
available evidence supports against stated criteria, and which gaps deserve
investigation. It reads tracker and forge data only, so it works whether or
not a Preloop-managed agent did the work.

An account gets a Delivery Report flow only when a user adds it from the
preset, or when an operator enables it for that account (see
[Operator maintenance](#operator-maintenance)). Connecting a tracker does not
create one. The first scheduled run is the next weekly slot and covers the
prior seven days. Additional trackers use the same flow. Its deterministic report still
runs when the account has no model configured; in that case the email names
the skipped assessment. Bind a model to the flow to enable its one-time
onboarding assessment. The account policy can turn the report off or change
its cadence and scope. An assessed schedule resolves its enabled, linked
code-host repositories into read-only checkouts when the run starts.

Pull requests opened by the GitHub Copilot coding agent are recorded too,
with origin `copilot`, and linked to the synced issues they close or name in
their branch, so they show up in the delivery record and fleet history.

## Schedule

The default schedule is weekly, Monday 07:00 UTC. For a daily report change
`schedule_config` to `{"type": "daily", "at": "07:00"}`. You can also run
the flow manually at any time. The run covers
`trigger_event.payload.window` (see
[the run's time window](flow-triggers.md#the-runs-time-window)). A manual
run with no window covers the seven days before it starts.

On a report page, choose a project in the header and select **Re-run project**.
This starts a manual execution for that project and the report's original
window, with a link to the new execution. The current report policy still
controls scope, assessment budgets and tracker writes; disconnected or
disabled projects cannot be re-run from the report.

The console's **Attention** page lists only report proposals that need a
person: reopen requests, proposed follow-ups, and tracker writes whose
outcome needs checking. Dismissing an attention item silences that reminder
until its pending proposals change; deciding or dismissing a proposal takes
place on the report. Verdicts and evidence gaps alone do not create alerts.

An execution that produced a pull request shows its recorded forge state
and newest assessment for the PR's current revision. A new revision without
an assessment says **Not assessed**. **Unverified** means an evidence gap
and uses the same warning tint as on the report, never a failure colour.

Keep `payload.previous_result_execution_id: last` in the schedule. It makes
the previous report available to the run as `previous/result.json`.

## What the run reuses

The report does not pay twice for a judgement that already exists.

- **Merge audits.** When the
  Merged Issue Completion Audit
  (`backend/presets/013-merged-issue-completion-audit.yaml`) has completed for a closed issue at its closing merge SHA, the report takes
  that result as the purpose assessment (source `audit`) and does not assess
  the issue again. The run receives the window's completed audits as
  `previous/merge_audits.json`, and the platform applies them again when it
  finalizes the report, whatever the run wrote. An audit at another revision
  is not used.
- **Jira completion audits.** With the
  [Jira and Bitbucket completion audit](jira-bitbucket-completion.md) enabled for
  a Jira project, the report takes the published verdict, whose evidence was
  already checked. An agent's own claim is never used. A ticket whose latest
  merge in the report is not the audited one stays unverified. The report does not propose
  reopening Jira tickets from these verdicts.
- **Previous assessments.** A closed issue whose `updated_at` and closing PR
  head SHA are the same as in the previous report keeps that assessment
  (source `cache`).
- **Change briefs and review summaries.** A PR body may carry a
  `<!-- PRELOOP_BRIEF -->` block (sections What changed, Why, Assumptions,
  Not verified, Rollback, Decisions, closed by `<!-- /PRELOOP_BRIEF -->`)
  and the reviewer's `<!-- PRELOOP_SUMMARY -->` block (with **Not verified**
  and **Must know** lines). The report parses both without a model call. A
  brief is the author's claim, not an assessment. Its "Not verified" bullets
  become evidence gaps on the change. A PR with a brief or a summary gets no
  model risk pass unless a deterministic flag fires.
- **Metadata only.** Dependabot PRs and PRs that only touch docs or the
  README are reported from metadata with no model call (source `metadata`).
  The platform derives the label from the author and the listed files when
  the run leaves it out; a file list the forge reports as incomplete is not
  enough to call a change docs-only.
- **Reopen, not follow-up.** When a closed issue's criterion is shown not
  met (for example its last comment, after the last criteria edit,
  measures it), the issue was closed too early. A follow-up the run
  proposed for that issue becomes a reopen request pinned to the closing
  merge SHA, with the follow-up's and the criterion's evidence. The
  follow-up stays when the closing merge SHA is unknown, when no unmet
  criterion cites evidence, or when the run already opened it. An evidence
  gap (`met: null`) never becomes a reopen request. The run returns each
  change's `files` and `files_changed` so the platform can derive the
  metadata-only label.

Only closed issues with no audit and no unchanged previous assessment, and
PRs with neither a brief nor a summary, go to the model (source `report`).

A Jira key in a pull request title links the change to its ticket when that
ticket is synced. Keys in the description count after a closing word, such as
`Closes OPS-7`.

## Deterministic checks

The run receives `tools/delivery_report_checks.py`, the source of
`backend/preloop/services/delivery_report_checks.py` (standard library
only), and calls it instead of following prose rules:

- `scope <pr.json> --criterion "..."` gives the bounded input for one PR:
  the file list, the added test names, the last `PRELOOP_SUMMARY` block and
  the check conclusion. Review threads are included only when the PR closes
  an issue that states criteria, or a code-scanning alert or a HIGH or
  CRITICAL finding is present. Source diff hunks are included only for
  criteria that no added test name matches, capped at 200 lines per file
  and 400 lines across the PR. Truncation is marked in the scope output.
- `parent-check --repo <clone> --merge <sha> --path <file> --term <name>`
  looks for the removed or changed name in each file at `<merge>^1`. The
  run puts the output on the criterion as `parent_check`. When the platform
  finalizes the report, only an explicit "update X accordingly" criterion
  naming the checked paths and search terms can become met from a matching
  record showing no references at the known closing merge. Other misses
  remain misses. An "accordingly" criterion without usable, matching evidence
  becomes an evidence gap; never rewrite the source criterion to fit a record.

## Measuring prompt changes

`backend/tests/fixtures/delivery_report/eval/` holds the first measured
week of this repository's report: 40 closed issues with the right `met`
value for every criterion, checked by hand (15 covered, 7 partial, 18
unverified), whether a reopen is the right proposal, and 8 merged PRs
without an issue (`no_criteria`; dependency bumps and docs-only changes are
metadata-only). Score a run's `result.json` against it with:

```bash
cd backend && python -m preloop.services.delivery_report_eval result.json
```

Add `--min-accuracy 0.9` to use it as a gate: the command exits 1 when
verdict accuracy is below the value. Without it, it only prints the score.

The score covers verdict accuracy and a confusion table, criterion
agreement, reopen proposals (correct, false, missed) and the shipped rows.
`baseline_spike_assessors.json` is the week's first assessor output: it
scores 37 of 40 verdicts and misses both reopens.

## Tools

The run can call `search_issues`, `get_issue`, `get_pull_request` and
`search_sessions`, and it reads git history in a read-only clone. It never
pushes or opens pull requests. `create_issue`, `update_issue` and
`add_comment` are listed too, but the MCP endpoints refuse every call from a
report run that the report policy does not allow (see Tracker actions
below), on top of the account's tool policy.

## Report policy

Each account has one report policy, and each repository can override part
of it. Set it on the Account settings page (Delivery Report) and, per
repository, on the tracker's Projects tab. The API is
`GET`/`PUT /api/v1/delivery-report/policy` for the account and
`GET`/`PUT`/`DELETE /api/v1/delivery-report/policy/projects/{project_id}`
for a repository. A save stores only the fields it changes; the
effective policy is the defaults, then the account, then the repository
(`resolve_policy()` in `backend/preloop/services/delivery_report.py`).

| Setting | Default | Who sets it |
|---|---|---|
| Report on | yes; one toggle turns it off | account, repository |
| Cadence | weekly (Monday 07:00 UTC); daily or manual | account |
| Scope | every linked project | account |
| Report mode | `deterministic` (no model call) | account |
| First report assessed | yes, once, under the per-run budget | account |
| Per-run budget | $5, applied as `agent_config.limits.max_usd` | account |
| Monthly budget | $25 | account |
| Drop first when short of budget | risk detail, then assessments beyond 25 changes; the shipped list is never dropped | account |
| Open PR window | 7 days | account, repository |
| Inactive issue window | 14 days | account, repository |
| Merge audit CI wait | 30 minutes, maximum 24 hours | account, repository |
| Criteria source | the issue's triage assessment section, else an "Acceptance" heading | account, repository |
| UI screenshot threshold | 40 changed frontend lines | account, repository |
| Tracker writes | create follow-up: off (a proposal in the report); reopen: approval; close: always deny | account |
| Recipients | the account owner, or a sponsoring lead; anyone can opt out | account |
| Per-member updates (`per_member_updates`) | off (`false`); short updates require Preloop Enterprise | account |

The per-member updates switch requires the
`delivery_report_member_updates` feature. When `delivery_report_recipients`
is also enabled, it appears in the Recipients section and policy managers
save it through the recipients API. A plugin that enables member updates
without the recipients feature keeps the standalone account-policy switch,
saved with `manage_budgets` through the policy API. A registered
`delivery_report_distributor` service can use the completed report and its
forge engagement facts to send these short updates. Without that extension,
the core distributor sends the standard report email.

### Enterprise recipients

With `delivery_report_recipients` enabled, Account settings shows the
Recipients section to members with `view_policies`. It lists active account
members, their RBAC roles, effective report role, role source, saved delivery
and opt-out. Changing recipients, role overrides or opt-outs requires
`manage_policies`, independently of the `manage_budgets` permission used for
report cadence and budgets. Repository settings do not show this roster.
Each recipient can still change their own email subscription without either
management permission.

Report roles control report delivery; changing one does not grant an RBAC
permission. The account owner has the fixed `owner` report role. Other members
use an explicit report-role override first, then the sponsoring-lead role,
then their RBAC mapping:

| Account RBAC role | Default report role |
|---|---|
| `owner`, `admin` | `owner` |
| `tracker_manager` | `lead` |
| `editor`, `executor`, or no mapped role | `member` |
| `analyst`, `viewer` | `viewer` |

When someone holds several mapped roles, the widest report role wins
(`owner`, then `lead`, `member`, `viewer`). Choose **Follow account role** to clear
an override and return to that resolution. The sponsoring lead is selected
from the account's active member list.

The designated account owner and sponsoring lead receive the full report.
When member updates are enabled, other `owner` and `lead` report roles also
receive the full report, `member` roles receive a short update, and `viewer`
roles receive no email. A saved opt-out stops all delivery for that person,
including the account owner or sponsoring lead; turning the report off stops
all delivery. The roster's delivery column shows the saved result, so save
draft changes before relying on it.

`GET /api/v1/delivery-report/recipients` returns the current account's
`per_member`, `recipients`, `sponsoring_lead_user_id`, `opted_out_user_ids`
and `members`. `PUT` at the same path accepts those settings plus `roles`,
a map from active member IDs to `owner`, `lead`, `member`, `viewer` or
`null` (clear the override). Send only changed fields: omitted fields remain
unchanged, while `opted_out_user_ids` replaces the saved opt-out list. For
example, this request changes one report role without changing recipients
or opt-outs:

```json
{"roles": {"00000000-0000-4000-8000-000000000002": "viewer"}}
```

The server derives the account from the authenticated membership and rejects
IDs outside that account's active roster. Budget saves preserve the latest
recipient settings, including when the recipients feature is hidden.

The deterministic report (shipped, closed, open, the delta and the
deterministic risk flags) costs nothing and is on by default. The first
report is assessed once, capped by the per-run budget, so the account sees
what an assessment adds. After that, runs stay deterministic until the
account sets `report_mode: assessed`, which the API accepts only together
with both budgets. Saving the account policy copies the cadence and the
per-run budget onto the account's Delivery Report flows; a manual cadence
turns the flow's schedule off.

When a run starts, the platform decides whether it may pay for a model pass
(`assessment_decision()`): off, deterministic, assessed, the onboarding
assessment, or skipped because the month's report spend has reached the
monthly budget, the hosted credit wallet is empty, or no model is bound. A run that may not
call a model never starts the agent. The platform builds the report from
what the tracker sync and the pull request ledger already stored, so it
still goes out, with one line saying assessments were skipped
(`summary.assessments_skipped_reason`: `budget`, `no_credit`, or `no_model`). An
assessed run gets the effective policy as `payload.report_policy`.

The pull request ledger keeps each PR's title, body and file list, so the
deterministic report describes every change and runs the file-based risk
flags and change brief gaps without a model. Pull request webhooks store
the title, the body and the author's login. Webhooks carry no file list, so
before a deterministic run the platform reads it from the forge for up to
50 merged PRs in the window that have none, once per PR, with the account
owner's access (GitHub, GitLab and Bitbucket Cloud). Patches are kept only for migration
files, which the missing-downgrade rule reads. Each shipped change carries
`body_summary` (the first prose paragraph of the PR body, outside the brief
and review summary blocks), `files` and `files_changed`.

### Repository checkout and failed runs

Scheduled assessed reports with automatic scope use synced repository push,
issue and merge activity to skip repositories that were inactive in the reporting
window. Unknown activity keeps the repository in scope. Report contents, policy
scope and checks for active repositories are unchanged.

Repository setup is delivered as a compressed file instead of a separate launch
script block for every repository. Hosted Kubernetes runners mount a Job-owned
Secret; Docker uploads the file before startup. Private runners use the existing
chunked seed protocol and do not need a CLI upgrade for Docker execution.
Native host profiles use a checkout plan and a repository path-map file; more
than eight repositories requires the CLI containing this change. The existing process and
transport size limits still apply, with a specific `launch_payload_too_large`
failure that includes repository count, measured bytes and the limit.

Kubernetes deployments must include the chart's agent-manager permission to
create Secrets in the agent namespace. Each launch creates a uniquely named
setup Secret, so no permission to read or update Secrets is needed. Deployments
using their own kubeconfig must grant `create` on Secrets there. Without that
permission the platform logs a warning and sends the setup in chunked
environment entries of the Job instead, as private runners receive it. The
entries are compressed, not encrypted: anyone who can read Jobs in the agent
namespace can recover the short-lived repository credentials, so grant the
Secret permission where you can. The setup removes the entries before the agent
starts. A setup that still cannot be delivered fails the run with the
repositories, the file and the cluster's own error. The Job owns
the Secret, so Job cleanup also removes its setup data and credentials. The
setup file is readable only by the user that runs the container's setup
commands, and Docker removes it after extraction. In root-started pods (the
default) the agent harness runs as a separate user and cannot read the
credential store. With `AGENT_RUN_AS_NON_ROOT=true` or a numeric container
user, setup and harness share one uid, so the harness can read the `0600`
credential store, as it could read the credentials in its environment
before.

A failed report appears on the Delivery Report page even if its agent never
started. The report recipients (the policy's owner or sponsoring lead) receive
one short failure email per failed run, with the reason in plain words and a
link to the failed run, without needing flow notifications configured. A
durable `failure_notice` record permits one delivery attempt per run across
workers. Opt-outs, disabled reports and missing SMTP configuration are
respected. When that email went out, the flow's consecutive-failure alert
still sends its push notification but not a second email. Enterprise custom
roles and per-member distribution use the Enterprise plugin; this failure path
covers the policy's recipients.

When a report flow's last two or more scheduled runs failed, the Delivery
Report page shows a warning line naming the flow, the reason for the latest
failure and a link to that run. Manual runs neither start nor end the streak.

In the new console the Inbox shows one item for the flow from the first failed
scheduled run. Further failures raise its count instead of adding items, whatever
their causes and however long ago the first one was. A scheduled run that
succeeds, or disabling the flow, removes it. A dismissed item returns with the next
failure.

Accounts the operator runs itself can be listed in `OPERATOR_ACCOUNT_IDS`
(Helm: `notifications.operatorAccountIds`). A failed report in one of those
accounts also goes to the admin alert channels (`PRODUCT_TEAM_EMAIL`, Slack
and Mattermost webhooks), once per failed run, and logs an
`ALERT delivery_report_failed` line for log-based alerting.

For a local synthetic launch check, see
[large-account report verification](../../testing/delivery-report-launch-size.md).

### Email

When a run finishes, deterministic or assessed, the report is emailed to
its recipient: the account owner, or the sponsoring lead when the policy
names one (the owner when that user is no longer an active member). The
email has the summary, what needs you, the shipped changes with their
summary and files, the line saying assessments were skipped when they were,
and a link to the report page. A run sends once; the outcome is stored on
the result as `distribution` (`sent`, `failed`, `disabled`, `no_recipients`,
`not_configured`). `not_configured` means `SMTP_HOST` is not set.
The `sent_to` and `failed` lists record each recipient's outcome; a `failed`
record may still have a non-empty `sent_to` when only some recipients were reached.

Every email carries a signed opt-out link, also sent as the
`List-Unsubscribe` header. Opening it shows a confirmation button, so a
mail scanner that follows links opts no one out; a POST to it opts out,
which is also what a mail client's one-click unsubscribe sends. Signed in,
the recipient can switch their copy off and on in the Delivery Report card
on Account settings (`GET`/`PUT /api/v1/delivery-report/subscription`).
Opt-outs belong to each person: saving the account policy keeps them.

A repository can change only its windows, its criteria source and whether
it is in the report. Budgets, cadence, scope, tracker writes and recipients
stay on the account, because one run covers every repository and spends
one budget.

The deterministic report generates follow-up proposals from each risk flag,
with its file evidence, except for dependency-bot and docs-only PRs reported
from metadata. Proposals appear in the console, Markdown report and owner email. It also proposes reopening a closed issue when a merge
audit at its closing revision cites a criterion that was not met. The audit
must still match the issue's criteria, and the issue must not have been edited
after the audit. A missing audit, an unpinned revision or a pure evidence gap
does not produce a reopen proposal. These proposals require no model call.

Tracker writes start off. Follow-up issues and reopen requests are proposals
in the report, and opening one is the approval. Automatic creation is a
per-account setting (`create_follow_up: allow`), meant to be enabled once
the proposals have proven precise on that account. The report never closes
an issue: a policy with `close` set to anything but `deny` is refused.

### Tracker actions

A person acts on a proposal from the report page, through
`POST /api/v1/delivery-reports/{id}/actions`:

- `{"kind": "open_issue", "index": N}` opens follow-up N as a tracker issue
  labelled with `follow_up_label` (`preloop:proposed`), with the reason, the
  evidence and a link back to the report. Needs `create_issues`.
- `{"kind": "reopen", "ref": "owner/repo#N"}` reopens the issue and comments
  with the assessed revision, the unmet criteria and the evidence. Needs
  `edit_issues`. A stale request (the issue was edited, or new commits landed
  on its closing pull request, after the assessment) is refused with 409
  `stale`: assess the issue again first.
- `{"kind": "dismiss", "key": "follow_up:N" | "reopen:<ref>", "reason": "..."}`
  records the decision without touching the tracker.
- `{"kind": "close"}` is always refused with 403 `close_denied`.

The click is the approval, so it does not depend on the run's write rules.
Each proposal takes one decision; it is stored on the run under
`proposal_actions` and a second click gets 409 `already_decided`.
When the tracker refuses the write, the proposal is free for another
click. When the outcome is unknown (a timeout or a dropped connection), the
decision is kept as `unconfirmed` and further clicks get 409 `unconfirmed`,
so a retry cannot open a second issue: check the tracker, then dismiss the
proposal. Dismiss also clears a claim left `pending` for 15 minutes.

The run itself writes only where the account allows it:
`create_follow_up: allow` lets it open follow-ups (the platform adds the
label and the report link), `reopen: allow` lets it reopen and comment. A
reopen that also edits the title, description, labels, assignee or priority
is refused, as is any other write from a report run and every close (403).

Every write, refusal and dismissal is in the audit log as
`delivery_report_tracker_write`, with what allowed or refused it
(`allowed_by: click` or the policy rule). For a run's own write the row
records the policy decision (status `allowed` or `denied`), not whether the
tracker applied it.

## The report

The report is the run's `result.json`. When the agent exits, the platform
finalizes it:

- **Summary**: how many changes shipped, how many issues closed, how many
  changes carry risk flags and how many items are open past the window.
  Then separate numbers, never one score, all computed from the structured
  report rather than model prose:
  - linkage: shipped changes with a linked issue, of all shipped changes;
  - criteria available: closed issues that state criteria, of all closed
    issues;
  - evidence available: criteria of closed issues with checkable evidence,
    of all those criteria;
  - verdict counts: closed issues that are covered, partial, unverified or
    without criteria.
- **Needs you**: proposed reopens, closed issues with an evidence gap or
  partly covered (with the criteria not shown met), risk flags, and aged
  items.
- **Shipped**: each merged change with its area, linked issues and a purpose
  verdict:
  - `covered`: every criterion is met, each with cited evidence (a file and
    line, a test result or a review comment).
  - `partial`: the evidence shows at least one criterion not met, for
    example the issue's latest measurement misses its target and the
    closing PR adds no newer one.
  - `unverified`: an evidence gap. Nothing shows a criterion unmet, but
    the available evidence cannot decide at least one of them, however
    many others are met. It is not a failure and never triggers a reopen
    by itself.
  - `no_criteria`: the issue states no criteria. Such an issue is never
    reported as `covered`.

  Each verdict names its source: `audit`, `report`, `cache`, `metadata` or
  `none`. Each risk flag cites the evidence that raised it. Deterministic
  flags come first and cost nothing:
  - sensitive path: auth and session code, migrations, billing and
    payments, public API surface and OpenAPI, CI and release workflows,
    secrets handling;
  - hot path without tests, and public API without a version note;
  - UI without a screenshot, only when a style or view file changes or the
    changed frontend lines exceed the threshold;
  - migration without a downgrade, except Alembic merge revisions, whose
    no-op downgrade is by design;
  - incomplete file list, when the forge reports more changed files than
    were read.

  The model adds a risk only where a deterministic rule cannot.
- **Closed issues**: each closed issue with its verdict and source. When the
  issue's latest comment measures a criterion as not met and the closing PR
  adds no newer measurement, the run proposes a reopen that names the
  revision it assessed. For Jira tickets one line says how many have a verdict
  from the [completion audit](jira-bitbucket-completion.md), and one names the
  projects where that audit is not enabled, with a link to the setup.
- **Open past the window**: open PRs and inactive issues older than the
  policy windows.
- **Since the previous report**: each open question from the previous
  successful report, marked answered or still open.
- **Open questions**: the questions this run asked plus the ones still open
  from earlier reports. They are saved with the report even when the run
  fails, so they are never dropped.
- **What this run spent**: cost and tokens taken from gateway usage. The
  agent cannot set these numbers. If the gateway could not price the run,
  the cost shows as unknown rather than zero.

## In the console

In the new console, **Reports > Delivery** shows the newest week's estimated
cost per merged pull request even if the report failed. Open the **Cost** tab
of a finished report to compare **Delivered work** with the cost of the
**Report run** itself. The report saves estimates through the end of its
window. Later price changes can affect live figures in Spend. Older reports
keep their original costs. Individual weekly emails can include the average
when the recipient has cost access.

Choose **Spend > Group by > Pull request** to see spending inside the selected
period. Open a row for the cost to date, including review attempts, other runs
and shares of agent sessions. A session that named two work items contributes
half to each. The total to date includes up to 90 days of sessions. If the
session data is incomplete the breakdown uses runs alone and says so.
**No pull request** includes the remaining spend.

The merged average counts each pull request with agent work once, in the
period it merged, including earlier work. At least five changes and 80% of
the set must be fully priced. Otherwise check the known total and coverage.
Partial costs and changes covered entirely by subscriptions are excluded
from the average. API prices for covered requests are shown separately.
The Home Delivery row can show both the merged average and the review
average. It omits the merged average when sessions could not be counted.

**Audit > Delivery reports** (`/console/delivery-reports`) lists every run
that stored a report: period, projects, shipped changes, closed issues that
are partial or have an evidence gap, proposals and spend. Open a run for the
full report. Its summary strip shows the linkage, criteria availability and
evidence availability ratios and the closed-issue verdict counts as separate
numbers. "Unverified" is drawn as an evidence gap, never as a failure. Each
section and each project has an anchor, and a change's or an issue's
criteria and evidence expand in place.

A reopen request shows as stale once the issue was edited, or new commits
landed on its closing pull request, after the assessment, and its Reopen
button is disabled with the reason. Each proposal offers Open issue or
Reopen and Dismiss (see [Tracker actions](#tracker-actions)); once decided
it shows the decision instead. The server reports which actions it supports
(`actions` on `GET /api/v1/delivery-reports/{id}`), and a server that
reports one as unsupported gets it rendered disabled.

The platform rechecks the agent's verdicts. A verdict that its cited
evidence does not support is downgraded, and a risk flag with no evidence is
dropped. A markdown rendering of the report is stored as
`report_markdown`.


## Operator maintenance

Earlier releases created a Delivery Report flow in every account that
connected a tracker. An operator command removes the ones nobody adopted and
enables the report for a chosen account. Both commands print JSON describing
what they would do and change nothing unless `--apply` is given:

```sh
# Report flows the system created that no user created or edited (an
# enable/disable toggle does not count) and that never had a successful run.
python -m preloop.services.delivery_report_maintenance remove-unclaimed
python -m preloop.services.delivery_report_maintenance remove-unclaimed \
    --account-id <account-id> --apply

# Install the Delivery Report flow in one account.
python -m preloop.services.delivery_report_maintenance enable \
    --account-id <account-id> --apply
```

Removal uses the same path as `DELETE /api/v1/flows/{id}`: running
executions and restricting references refuse the delete (exit status 1, with
the reason), executions are deleted with the flow, and the deletion is written
to the audit trail as a system action.

## Local acceptance tests

The [three-case acceptance test](../../testing/delivery-report-three-cases.md)
runs the real deterministic orchestrator against PostgreSQL with fake forge,
tracker and email transports. It exercises one-click reopening and labelled
follow-up creation through the console API, and records the EE boundary for
member relevance.

## Weekly reviewer assessment

Select a connected GitHub project and the flow that reviews its pull requests.
Users with project, flow and cost read access can download two consecutive
seven-day assessments. The endpoint reads local facts and makes zero model or
forge calls. For example, with the instance URL, an API token and the two UUIDs
in your environment, run:

```sh
curl --fail --get "$PRELOOP_URL/api/v1/projects/$PROJECT_ID/reviewer-week" \
  -H "Authorization: Bearer $PRELOOP_TOKEN" \
  --data-urlencode "reviewer_flow_id=$REVIEWER_FLOW_ID" \
  --data-urlencode 'as_of=2025-02-10T00:00:00Z' > reviewer-week.json
```

Omit `as_of` to end at the current instant. Supply the same timezone-aware
cutoff to revisit a window, or advance it by seven days for the follow-up.
Both windows include their start and exclude their end. Each uses evidence up
to its own close. Save the download to retain the exact result across data
retention, ledger corrections or a repository rename.

A flow editor can enable prospective evidence and a weekly download through
the existing flow editor or `PUT /api/v1/flows/{flow_id}`. Merge these fields
into the existing `agent_config`, preserving its other settings.

- On the reviewer, set `weekly_assessment_project_id` to the confirmed project
  UUID. Matching PR webhooks then record a compact trigger observation before
  deduplication and dispatch. Platform-posted reviews also record admission after
  the provider binding checks. A matched head coalesced before admission
  remains visible with unknown eligibility. This captures eligible heads even
  if dispatch never creates an execution.
- On the Delivery Report flow, set `reviewer_week` to
  `{"project_id":"<project UUID>","reviewer_flow_id":"<reviewer flow UUID>"}`.
  Keep its weekly schedule. Each new report offers **Download weekly reviewer
  assessment** in the console, pinned to the scheduler window end. The server
  checks the reader's current permissions on download. The assessment also
  works independently of the Delivery Report schedule.

The JSON lists each observed PR number and full head SHA once per window.
It preserves repeated trigger observations and separate execution attempts,
including earlier attempts on the same head within a 28-day lookback before
each week (`history_from`). The first confirmed delivery is the earliest one
observed for these attempts. Test-mode executions are excluded. A matched webhook on an ordinary reviewer, an admitted provider binding or a
recorded webhook execution establishes eligibility. An open or
merge fact in the Delivery Report ledger alone leaves eligibility unknown.
The ledger also supplies PRs refreshed during the week.
A PR whose historical SHA cannot be recovered appears under
`unresolved_pr_numbers`. Unseen webhook traffic has unknown coverage.

| Report field | Interpretation |
| --- | --- |
| `eligible_delivered_heads / eligible_heads` | Confirmed coverage among observed eligible heads. An empty denominator has unknown coverage. |
| `missed` | A matched head had no recorded execution at the cutoff. |
| `pending` | An execution or platform publication was still open at the cutoff. |
| `unconfirmed` | Execution ended without a matching destination receipt. A captured result alone leaves delivery unconfirmed. |
| `latency_seconds` | Earliest retained webhook ingress (or observed trigger match) to first local receipt creation or platform confirmation. The report names both timestamp sources. A missing or reversed boundary yields null. |
| `queue_seconds` | Execution creation to the controller's launch request, where both times are known. |
| `cost` | USD prices on customer gateway requests for attributable attempts created in the window, including retries. Provider-reported charges are also broken out. Request and execution counts show price coverage. Missing prices remain null and recorded zero stays zero. |

The service bounds each fact projection to 1,000 rows and the spend input to
10,000 gateway requests per window. It refuses a comparison
that would silently drop observed heads or attempts. Other forges, reconstruction
of historical trigger decisions, non-gateway spend and automatic reviewer
configuration changes are outside this first slice.

## Weekly velocity

In New, open **Reports → Delivery → Velocity**. Connect a
[Linear tracker](../linear-tracker.md) for issues. Connect GitHub or GitLab
projects for merged pull requests and CI. The numbers use synced issues and
live forge data, including work that never ran through Preloop. No model or
assessment is needed. A reader needs account-wide work visibility, report,
project and issue access. Tracker scope and project permissions still apply.

The two columns compare completed Monday-to-Monday weeks in UTC. Expand a
value for its evidence. **Export CSV** saves the visible groups, coverage
and source links. **Schedule report** uses the existing project delivery
schedule, including its recipients, time zone, Inbox and optional email.
Enable the velocity link to include a repository view for the last completed
week. Opening that link checks permissions again and reads live data.
Links support the latest week and the prior twelve weekly boundaries.

- **Issues** count creations, completions and the open backlog at each
  boundary. Cancellations leave the backlog without counting as completions.
  Linear's latest timestamps cannot reconstruct every reopen or historical
  reassignment.
- **Timing** uses one sample per merged pull request. The total is elapsed
  hours from issue creation to merge. The phases use the recorded start,
  PR creation and merge times. Missing or reversed intervals drop only the
  affected sample. Coverage shows the sample count over all merged PRs in
  the group. With fewer than two samples, the report withholds percentiles.
- **Linking** requires a unique issue from an attachment URL, an exact issue
  key in the branch or title, or a closing phrase such as `Fixes APP-42`
  in the description. Conflicts and missing links count as unlinked.
- **Groups** use current Linear team or, when the account owner opts in,
  current assignee. Person grouping is off by default. It is not a
  performance score. Repository issue counts cover issues linked to merges
  in the compared weeks. A shared issue may appear in multiple repositories.
- **CI** uses the CI health adapters and statistics. Success counts passed
  runs over passed plus failed runs. Queue time measures jobs. Run time
  measures run creation to the last job finish. Runner minutes sum job
  durations. A flaky job both passed and failed on the same commit in the
  same workflow and repository. No CI time is assigned to people or teams.

The report looks up open issues and issues closed within a year before the
selected week end. It stops above 10,000 candidates in one Linear project.
Issues marked removed after a full Linear sync leave the backlog without
counting as completed. An old link, missing permission or interrupted sync
can leave a PR unlinked.

Issue and pull request metrics appear first. CI loads separately for runs
created during the two displayed weeks. Each repository contributes up to
1,000 updated PRs and 500 CI runs. Repositories share a CI request budget.
If time or requests run out, the report keeps the runs already listed and
shows how many have job data. Check that coverage before comparing job
durations, flaky jobs or runner minutes.
