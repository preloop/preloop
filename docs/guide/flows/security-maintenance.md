# Supported-release vulnerability maintenance

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open source Preloop.

This controller keeps one durable work item per opted-in product, supported
release, and advisory/component pair. It is not a backport factory, not a
conformity assessment, and not an SLA. Finding absence on a later scan is not
resolution. Failed, incomplete, or unknown audits never become a new baseline.

Clone the [Automated Issue Implementation](automated-issue-implementation.md)
preset for the repair flow, and one of the read-only
[CRA audit presets](security-audit-presets.md) (SBOM Verify, SBOM Exploit
Check, Release Security Audit or Component Due Diligence Record, unchanged)
for the audit and recheck flow. The optional **Security Maintenance
Implementation** preset (`security-maintenance-implementation`) is a
conservative implementation overlay: isolated publication,
a verification gate, and no agent approval tools. Configure inventory through
the API, not by pasting a model-output URL. Scan ingest (`POST /api/v1/security-maintenance/scans`) must name an existing
tracker issue so implementation receives a real issue body, number, and
repository. The trigger payload carries the pinned build, SBOM bytes or path,
prior baseline result, and published SHA on the existing workspace/trigger
contracts. After human approval, a rebuilt SBOM for that published commit
must be submitted (`POST /api/v1/security-maintenance/items/{id}/build`); the controller does not rebuild
the product. Recheck then checks out the verified published commit. Human
decisions go through the platform approval workflow (owner, escalation, quorum,
expiry); approving the linked request in the console advances the item without
a second maintenance-specific call. Background reconciliation retries dispatch
and expired approvals without requiring a GET. GET returns the stored item.

## Opt in a release

`POST /api/v1/security-maintenance/releases` is the only enrollment path.
Unsupported product or release names fail closed on scan ingest.

```json
{
  "product_key": "example-widget",
  "release_key": "1.2",
  "display_name": "Example Widget 1.2",
  "project_id": "<project-uuid>",
  "pinned_build_ref": "v1.2.3",
  "sbom_input_ref": "sbom/image.spdx.json",
  "audit_flow_id": "<audit-flow-uuid>",
  "implementation_flow_id": "<implementation-flow-uuid>",
  "recheck_flow_id": "<recheck-flow-uuid>",
  "approval_workflow_id": "<approval-workflow-uuid>",
  "approval_owner_user_id": "<user-uuid>",
  "escalation_user_ids": [],
  "escalation_after_seconds": 604800,
  "max_retries": 3,
  "enabled": true
}
```

The implementation flow must use isolated publication and `verification.mode:
gate`. The audit/recheck flow must not publish, and should keep an empty MCP
tool list. Model and input-kind allow lists, when set, are enforced.

## Initial baseline

Schedule the source SBOM audit through the authenticated inventory API, then
accept only a completed bound execution:

```http
POST /api/v1/security-maintenance/releases/{release_id}/baseline/audit
{"sbom_content_base64": "<source CycloneDX or SPDX JSON>"}
```

That request pins the saved audit flow, `pinned_build_ref`, and
`sbom_input_ref`, writes a `PENDING` execution with the controller envelope,
commits, then dispatches through the existing flow trigger path. `GET
/api/v1/security-maintenance/releases/{release_id}` shows
`baseline_audit_execution_id` and `baseline_dispatch_state`. Dispatch takes a
short exclusive claim (the same stale interval as flow-execution recovery,
default 120 seconds). If the process stops after the claim is stored and
before the execution is handed off, the row stays `PENDING` with
`dispatch_state=dispatching`. After the claim expires, the same `POST` with
the same SBOM bytes, or background reconcile, redelivers that execution id.
A live claim is not duplicated. An execution that has already started or
finished is not restarted. Older `dispatching` records without a claim
timestamp are treated as expired. A dispatch failure that the process
survives leaves `dispatch_state=pending` so the same retry can run
immediately. `PENDING` or failed executions cannot be accepted.

After the audit execution is `SUCCEEDED` and evidence is stored:

```http
POST /api/v1/security-maintenance/releases/{release_id}/baseline
{"audit_execution_id": "<execution-uuid>"}
```

Acceptance still requires the envelope `release_id` and the digest of the
supplied SBOM bytes. Filename and pin matches alone are not enough.

## What happens

1. A trusted scan ingest names findings. The same identity updates the existing
   item. A disappeared finding is recorded as unverified and does not close the
   item or open a second pull request.
2. One implementation execution is dispatched through the existing flow worker.
   Completion reads controller publication receipts (`head_sha`) and
   controller-owned verification for that commit. `SUCCEEDED` without a test
   receipt does not pass. Implementation and recheck use the same expiring
   dispatch claim as the initial-baseline audit: background reconcile retries
   an abandoned `PENDING` execution after the claim expires, and does not
   restart a running or finished execution.
3. Tests failing holds the item. Tests passing opens a platform approval
   request. Agent `result.approved` is ignored. An execution API key cannot
   approve its own repair. Denied or expired approvals hold or escalate; they
   never auto-release. The approval owner must already be on the selected
   workflow; maintenance does not rewrite shared workflow rows.
4. After a human approval, submit a rebuilt SBOM bound to the published SHA
   (`POST /api/v1/security-maintenance/items/{id}/build`). Reusing the original
   SBOM bytes is rejected. The controller parses the submitted CycloneDX or
   SPDX JSON and derives component identities from those bytes; a model
   inventory that omits a still-present target cannot prove removal. Removal
   requires a supported CycloneDX JSON (`specVersion` 1.2 to 1.6) or SPDX JSON
   (`spdxVersion` SPDX-2.2 or SPDX-2.3) document with an explicit component
   list (`components` or `packages`). Omitted or null lists, unsupported
   versions, and malformed nesting are rejected; an explicit empty list is
   a valid empty inventory. This is inventory integrity, not full SBOM schema
   validation. Malformed, ambiguous, incomplete, or unadvertised SBOM input
   is rejected. A recheck execution then checks out the published SHA against
   that new inventory. CRA results are validated by the contracts layer.
   Missing evidence, unknown `preloop.cra.*` schemas, incomplete scans, and
   unscreened components cannot prove the advisory is gone. Checkout proof is
   the controller-verified frozen publication checkout (observed bundle SHA
   or `product_provenance` repositories with `sha_status=verified`), not
   agent-writable `HEAD.txt` and not `payload.sha`. Audit and recheck flows
   must name `git_clone_config.repositories[].repository_url`. When
   `pinned_build_ref` or the published SHA is an exact git object name, the
   controller writes a `product_provenance` mapping onto the trigger.
   Hosted and private audit/recheck post-exec export that checkout into the
   existing evidence `branch.bundle` path even when there are no code
   changes, no target branch, and publication is off. The export does not
   commit, push, open a pull request, or receive writer credentials.
   Isolated publication keeps its own exporter. Completion verifies the
   mapping against those frozen bundle members. The mapping is checkout
   observation, not a signed build attestation. Tag-like pins stay
   unverified until a bundle proves the checkout. Initial
   baseline acceptance requires the audit execution scheduled above.
5. Only an accepted recheck writes a new baseline. Prior decisions stay
   append-only. Resume retries without rewriting history.

## What this is not

This is **not** automatic backporting, **not** a Cyber Resilience Act filing,
**not** a certification, and **not** a promise that every supported release
will be patched on a calendar. Operators still choose which products are
opted in, which flows run, and which humans approve a repair.
