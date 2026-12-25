# Jira Cloud completion audits with Bitbucket Cloud

## Design and trust boundary

Use a private copy of [audit 013](issue-lifecycle.md), not a new reviewer or
an automatic rollout. A Jira `issue_status_changed` delivery is a wake-up,
not evidence. Re-read the synced issue by key, check its immutable ID and
project and require the live status category `done`. Resolve the existing
[repository binding](jira-repository-binding.md) under the account, with
both trackers' access policies. Only a single canonical Bitbucket Cloud PR
remote link on that issue is admissible. A title, branch, comment, commit
message, webhook, or earlier successful implementation flow cannot substitute.
Read the PR again and require matching number, destination workspace/path,
synced repository UUID, `MERGED` and full merge hash, never source head.
No selection by recency. Missing, ambiguous or unreadable authority means
no dispatch; repair the link or access and reconcile. Merge before closing;
a later Bitbucket event alone does not dispatch an audit.
Transport failures reading the issue, links or PR leave the audit unpublished.
Retry the delivery or use `POST /api/v1/issues/{issue_id}/lifecycle/audit/reconcile`
after access recovers. No retry timer runs before a merge is established.

An issue editor (`edit_issues`) reads the lifecycle revision with
`GET /api/v1/issues/{issue_id}/lifecycle` (`view_issues`) and submits a
`ReadinessContract` with that `issue_revision` and `criteria` to `POST` on
the same path plus `/refine` before closure. Automated refinement is disabled
for this adapter. Resolve dependencies and decisions first. Use unique stable
IDs and observable outcomes, e.g.
`{"id":"persist","outcome":"The saved theme survives restart","verification":"check:restart-theme"}`.
The verification value names a dedicated trusted CI status key (1–74 ASCII
letters, digits or `_.:-`). Refinement rejects other verification formats and
deployment-required criteria. Restrict
status writers and Jira link editors; these records are not signed attestations.
Only use jobs whose success actually asserts the stated outcome. Generic
build success is not acceptance. Missing criteria are not inferred.

Collect statuses from the bound repository at the exact merge commit.
Require a successful matching check both at dispatch and at the final live
recheck (`runtime_evidence.completion`), cited by ID with an observation in the
independent result. Code/test prose alone cannot pass. Missing, inaccessible,
pending, failed or mismatched proof stays unknown (unverified if none met).
Only cited, previously successful checks supporting a claimed pass need a
final read. A transport outage during that read leaves the audit queued for
reconciliation. A successful read with the check absent is not an outage:
the criterion stays unknown. Later CI cannot supply missing dispatch proof.
Deployments need separate verification. Store the contract, PR, revision,
runtime provenance and result locally, linked to the execution. Serialize by
account and issue and reuse one audit per merge SHA. Recheck authority before
accepting completion. Do not write comments, labels, follow-ups or transitions.
No Jira pickup or deployment audit. GitHub retains its integer issue numbers,
multi-PR history, evidence rules and publication policy.

## Isolated verification

1. Use a disposable account, synthetic Jira Cloud project and private Bitbucket
   Cloud test repository. Sync both. Grant Jira browse and remote-link read
   access, Bitbucket repository and pull-request read, no write credentials.
2. Configure a repository binding, `issue_lifecycle.audit_flow_id`, and a
   disabled copy of 013 scoped to that Jira project. Select the Jira status
   change trigger, enable clone without explicit repositories or publication,
   remove all MCP access and notifications. Add to the copy's prompt:
   “For each criterion cite the exact `check:<key>` in `verification` and
   describe the observed result. Only SUCCESSFUL can support completion.
   This audit stays in Preloop. Propose no follow-ups.” Review sandbox and test profile
   permissions before manually enabling in isolation. Keep production off.
3. Record the contract, link the test PR, merge and record the dedicated CI
   result at the merge SHA. Close the ticket. Inspect lifecycle history and
   assessment, compare checkout SHA and check ID. Replay closure and verify
   one execution. Repeat on fresh issues without CI, with competing PR links,
   and with an open PR. Verify both tracker histories remain untouched.

## Replay and limits

With a migrated disposable PostgreSQL test database, run
`PRELOOP_DISABLE_TELEMETRY=true PYTHONPATH=$PWD/backend .venv/bin/pytest -v backend/tests/services/test_issue_lifecycle.py -k jira`.
The fixture normalizes `pullrequest:fulfilled` and `jira:issue_updated`, uses
the typed PR subject's URL as the Jira remote link, then independently reads
the PR and status API via a fake transport. It simulates an independent
result claiming completion even when proof is absent. Only the matching
restart check supports `covered`. Waiting cases advance past the configured
CI deadline. Duplicate delivery and terminal callbacks reuse the audit.

Read the checked verdict in lifecycle history or the linked assessment, not
the raw agent result. The [Delivery Report](delivery-report.md) shows the same
checked verdict next to each closed ticket, and names the Jira projects where
this audit is not enabled. It never reads the raw agent result, which precedes
the final authority check. This integration
does not ingest Pipelines logs, previews, deployment evidence or devinfo.
The replay does not test live permissions, webhook delivery, sandbox/model
execution, or a real tenant. No flow is enabled by installing this change.
