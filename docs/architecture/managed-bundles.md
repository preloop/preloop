# Managed bundle registry and control expectation storage

Core provides storage and authenticated registration. Fleet evidence generation,
drift evaluation, settings integration and finding resolution are extension work.
Nothing in this registry claims installation, attestation or effective control.

## Registration and revision bytes

The CLI emits `policy_revision_hash` as lowercase SHA-256 over exactly the
`managed-settings.json` UTF-8 artifact bytes, including its two-space indentation
and trailing LF. Only the rendered policy is hashed. `manifest.json` and
`preview.txt` are excluded. Identical exports have identical hashes.

The `claude-code` hook export stays offline unless `--register` is supplied. That flag writes the bundle
first, then posts the manifest to `POST /api/v1/agents/managed-config/bundles`
with the selected CLI authentication. There is no policy-content upload. The API
rejects unknown fields, including account overrides and credential fields.
`manage_agents` is required for POST; `view_agents` for GET. Core's normal OSS
account-member permission behavior and optional authorizer/RBAC apply. The account
always comes from the authenticated membership.

`RegisteredBundleRevision` stores immutable metadata per
`(account_id, app_id, platform, policy_revision_hash)`. Only one revision is active
per account/app/platform. An identical registration is idempotent. New registration
retires the prior revision and its active bundle-origin expectations in one
transaction. Other platforms, accounts and manual rows are untouched. Changed
metadata for an existing hash or replaying a retired revision raises a conflict;
there is no implicit rollback through replay. Historical rows retain `retired_at`. Registration audit entries include the
authenticated `user_id` and `config_type="managed_bundle"` for timeline filtering;
trusted system callers may omit the optional CRUD `user_id`.

GET returns active `bundles`, their `generated_count`, and an account-wide
`generated_count`. Counts include all active `origin="bundle"` rows, without a
500-row settings/display cap. POST returns the registered bundle and its count.
Neither endpoint generates expectations. In core alone, the count stays zero.

## Expectation mapping

OSS previously had no `ControlExpectation` model. The new table maps the drift
identity directly to these columns:

| Drift identity | OSS column |
| --- | --- |
| Authenticated evidence source | `source_ref` (UUID) |
| Workstation fingerprint | `workstation_fingerprint` (SHA-256 hex) |
| Evidence application kind | `agent_kind` |
| Hashed configuration path | `config_path_hash` (SHA-256 hex) |
| Control axis | `axis` (discovery `ControlAxis` vocabulary) |
| Policy revision | `policy_revision_hash` (SHA-256 hex) |

`account_id` and `origin` namespace this tuple. Separate `bundle` and `manual`
rows may coexist for an identical tuple so regeneration never takes ownership
of manual data. `required_scope` carries the scope requirement. Bundle rows also
have `bundle_revision_id`; a composite foreign key enforces the same owning
account. Manual rows cannot reference a bundle. `retired_at` preserves lifecycle
history without requiring settings JSON updates.

Manifest app `claude-code` maps to evidence `agent_kind="claude_code"` (the
existing CLI evidence reporter spelling). This bundle declares only
`axis="native_tool_hook"`, `required_scope="managed_config"`. No other axis or
application is inferred from its metadata.

## Extension generator contract

Use `from preloop.models import models` and import the following instances from
`preloop.models.crud`. All calls require an explicit trusted `account_id` and
share the caller's transaction; CRUD flushes but does not commit.

1. Reconcile on registered-revision changes, new/changed evidence contexts and
   scheduled evaluation. Core does not invoke a generator or use user enrollments
   as generation input. Call `crud_bundle_revision.list_active(db, account_id=...)`
   to obtain the registered app/platform/revision and its ID. Administrative API
   clients use POST/GET `/api/v1/agents/managed-config/bundles`.
2. Read the account's observations with
   `crud_discovery_observation.list_for_account(...)`. Page or partition reads as
   appropriate; its default result limit is not the fleet's size. Match the
   registered platform to `evidence.os_family`, and the app to an application in
   `evidence.applications`. Use that report's source UUID, workstation fingerprint,
   evidence agent kind and configuration path hash. User-config enrollment from
   `agents onboard` is insufficient.
3. Build `ControlExpectationInput` from the tuple above and call
   `crud_control_expectation.upsert(db, account_id=..., expectation=...,
   origin="bundle", bundle_revision_id=...)`. CRUD independently checks the
   current registration and persisted account/source/workstation/application/
   platform/context evidence, plus the declared axis/scope. A stale generator
   cannot write a superseded revision. Repeated eligible writes update the same
   row, and can revive a retired context while its revision is still current.
   If an identical tuple moves between matching platform registrations, its
   bundle reference follows the latest eligible write.
4. Read `crud_control_expectation.list_active(db, account_id=..., origin="bundle")`
   and combine these with manual settings expectations for evaluation. Keep the
   settings PUT confined to manual settings; generated rows live outside that
   document. Do not accept generated row edits through a settings endpoint.
5. When a context is retired, call
   `crud_control_expectation.retire_bundle_scope(db, account_id=..., source_ref=...,
   workstation_fingerprint=..., agent_kind=..., config_path_hash=...)`. This retires
   only that context's bundle rows. Revision registration already retires the
   superseded revision's rows. Reconcile open findings against active tuples and
   resolve removed/superseded scopes in the extension's finding lifecycle.
6. Expose `crud_control_expectation.generated_count(db, account_id=...,
   bundle_revision_id=...)` in extension settings responses. The optional bundle
   filter can be omitted for the account total. Commit generator changes and
   finding transitions together, or roll back together on failure.

`origin="manual"` is available to trusted CRUD callers without bundle eligibility;
core does not migrate existing manual settings into this table. Registration and
bundle writes serialize using the same account lock as observation ingestion, so
concurrent registration cannot leave active rows for a retired revision. There is
no public expectation-write endpoint.

## Extension enforcement overlays

`app_id="claude-code-extensions"` registers the independent
`50-preloop-extensions.json` artifact. It retains the existing manifest schema
identifier and bare lowercase SHA-256 hash format. Registering this app never
retires the `claude-code` hook revision. Its `delivery` field is informational:
`endpoint_file` or `vendor_console`. Existing hook manifests can omit it.
Registration remains immutable per app/platform/hash, including delivery metadata.
Changing delivery on the same registered hash therefore conflicts; it is not an
installation receipt or a record of multiple deployments.

The `extension_enforcement_policy` model stores one revisioned document per
account and agent kind. `GET/PUT /api/v1/agents/extension-policy/claude_code`
requires `view_agents`/`manage_agents`; PUT replaces the document with a required
integer `If-Match` revision. An account lock protects both first-create races and
updates. GET before first save returns revision-zero defaults.

The `manage_agents` renderer endpoint at the same path plus
`/managed-settings?platform=darwin|linux|windows` reads all durable approvals
through CRUD. A pure renderer maps only explicit Unapproved marketplace plugin
IDs to denials; the merged content-pin `effective_state` and the separate
`preloop.extension-policy.v1` offline check export are not enforcement inputs.
The renderer's provenance includes revision, count and latest approval timestamp.
A verified, dated vendor-key table gates every setting. Nothing to enforce is
409; empty restricted marketplace allow-lists are 422; the managed-hooks lock
requires an active hook registration for that platform (409 otherwise).

The console downloads this renderer response, which differs from **Download
policy file** used by `agents extensions check`. The extension exporter calls the
renderer online by default; `--from-file` is entirely offline. Both support a
reviewable manifest, preview and explicit output directory; `--dry-run` emits a
preview without writing or registering. Neither exporter installs managed files.
See [extension restrictions](../operations/mdm-recipes.md#extension-restrictions)
for paths, precedence, minimum version, rollback and the unverified vendor-console
channel for Preloop-routed agents. Extension bundles do not create native-hook
control expectations; that axis belongs only to the original hook bundle.

### Device delivery and runtime denial

Enforcement stays off until an administrator turns on **Deliver to devices**
(`options.deliver_to_devices`). Then any member's device can read
`GET /api/v1/agents/extension-policy/claude_code/device-overlay?platform=…`,
which answers `write` with the exact renderer bytes, `remove` when delivery is
off or nothing is left to enforce, or `keep` with a reason when today's policy cannot be delivered
automatically (header-bearing marketplace sources, or a policy the renderer
refuses). `preloop agents enforcement sync`, onboarding of Claude Code with
approvals, and the resident runner every ten minutes apply that answer to the
managed-settings drop-in. They write atomically, verify the hash, and refuse
symlinks and foreign keys. They also refuse an `allowManagedHooksOnly` overlay
unless a managed settings source already registers the Preloop permission hook.
A hidden `.preloop-extensions.owner` file records the hash Preloop last wrote,
so `remove` never deletes a hand-installed file and `keep` leaves the file
untouched. Each device reports `delivered`, `not_delivered` (with the reason,
for example "needs administrator") or `removed`, stored per workstation
fingerprint in `extension_policy_delivery`. A runner reports through
`POST /api/v1/runners/{id}/extension-enforcement/deliveries` with its own
credential, and only for its own fingerprint. The manual route
`POST …/claude_code/deliveries` requires `manage_agents` and is
administrator-asserted. `GET …/deliveries` counts devices holding today's
bytes, an older revision, or none. `POST /api/v1/agents/extension-policy/status`
takes up to 200 identities and explains, for each Unapproved one, whether it is
blocked on N of M devices, will be blocked once a switch is on, or cannot be
blocked and why.

Unapproved MCP servers render as `deniedMcpServers` (by `serverName`) behind
`block_unapproved_mcp_servers`. Names outside `[A-Za-z0-9._-]` are omitted with
a reason rather than failing the whole overlay. On Claude Code 2.1.332 a denied server never
starts and its tools are unavailable.

**Deny calls to unapproved extensions** (`deny_unapproved_at_runtime`) makes
`POST /api/v1/agents/permission-check` deny a `Skill` call naming an Unapproved
skill or command (or a skill of an Unapproved plugin), and an `mcp__<server>__…`
call to an Unapproved MCP server. This covers every agent whose Preloop hook
reaches permission-check. When Preloop is unreachable the hook keeps its
installed failure mode (closed unless `--fail-open`). Hooks themselves are not
tool calls, so this layer cannot stop them.
