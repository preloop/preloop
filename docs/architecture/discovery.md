# Discovery Source Observations

Editions: Preloop (open source) stores observations. Correlation and read policy come from an optional plugin in Preloop Cloud and Preloop Enterprise. Contributor documentation for this repository.

This page explains how discovery evidence is split between the core and a plugin. It covers how observations are stored, how reads are scoped to a tenant, and how the console shows them.

## Claude organization discovery

The [organization block](../guide/clients/claude-organization.md) registers
the hooks. Plugin registrations defer to them. The shell reports a thin
inventory and caches extension decisions. Once the optional CLI exchanges
the device token, the same hooks invoke its engine and the per-user runner
takes over reporting. Bootstrap preserves the user's Claude settings.

```mermaid
flowchart LR
    A[Organization block] -->|Enrollment key| B[Claim or report missing plugin]
    B -->|Device token after claim| C[Plugin]
    C -->|Report and fetch decisions| D[Preloop API]
    C -->|Device token| E[CLI bootstrap exchange]
    E -->|Inventory runner credential| F[User service]
    F -->|Discovery and extension reports| D
```

The shared enrollment key cannot read inventory. The device token scopes
reports, policy and exchange to one device. The runner token cannot lease
flow jobs. The exchange adds the account-salted fingerprint to the same
device row and retires that profile's plugin inventory. Optional telemetry
has a separate ingest key and cannot establish seat identity.

## Discovery evidence storage

Optional versioned evidence extends the existing discovery report via the named
`discovery_evidence` plugin service. Generic immutable observation storage and
tenant-scoped CRUD live in `preloop.models`; commercial correlation/read policy
lives in the optional plugin. Candidate deduplication and discovered events
remain unchanged. Collector assertions preserve provenance and scan gaps, and
do not establish runtime verification or device attestation.

## Codex managed policy

The CLI reads bounded allowlisted configuration and macOS preferences on the
device. Evidence schema 8 attaches fixed policy facts to each reported Codex
profile and records one machine configuration context. The cloud policy layer
is unavailable to this collector. An older endpoint that rejects schema 8
receives a report with Codex policy, managed scope and its load states omitted.

The immutable discovery observation retains the policy. Core device detail
reads the latest retained Codex report in the account. The extension CRUD layer
persists the reported load state beside the usual installation metadata and
preserves managed rows when an older collector or incomplete managed scan
cannot establish their absence. Managed hook content stays on the device.
See the [Codex discovery guide](../guide/agent-discovery-reporting.md#codex-managed-policy)
for source, provider and block vocabularies.

## Expected-device inventory

Expected-device inventory uses the shared `ExpectedDevice` model and
`crud_expected_device` persistence boundary. An account-local roster is separate
from reported discovery candidates, immutable source observations and device
credentials. Atomic roster replacement serializes on the account, preserves
receipt history for retained entries and never grants a credential or enrollment.
Latest collection windows remain independent per authenticated reporting source;
commercial import policy and coverage endpoints are provided by the optional
fleet service.

The console compares authenticated reports with explicit expected device
fingerprints. Optional fleet data enriches only authorized matches. An exact
agent release decision changes inventory verdicts independently of runtime
credentials. Pending setup serializes key replacement with cancellation and
returns plaintext only on issuance.

## Agents page and agent detail

The Agents page shows managed and discovered agents only. Shared fleet lifecycle
models, CRUD and lazy console components live in this repository, but fleet routes,
evaluation and delivery belong to the optional service plugin. The `fleet_coverage`
capability and owner/admin permissions gate Settings > People & access > Device
fleet, its runner links and Attention items. Without the capability these surfaces
are hidden and direct navigation redirects. Device identity is an exact tenant-salted
fingerprint match; legacy runners remain separate and hostnames are hints only.
Fleet findings and audited alert settings persist in core; device projections are
computed by the plugin. None of this enables or advertises a fleet feature in the
open-source edition. The device table combines runner, governed/ungoverned agent
and roster-state filters over the bounded projection. Its limits disclosure
explains observation freshness and identity hints. Roster administration requires
`manage_device_fleet`: the console reviews a selected CSV and obtains explicit
consent before complete replacement through the optional service's multipart
endpoint. Person/group display-name retention is opt-in; backend validation
rejects an invalid snapshot atomically.

Agent detail obtains device links from the optional fleet service, using the same
projection and fleet read permission as the device page. Standalone instances and
older plugins return no device links. Model detail reads configured consumers
through `/ai-models/{id}/used-by`: active explicit agent bindings, legacy enrollment
configuration, and saved flow model selections (default, label routing and enabled
retry). Gateway auto-registration and historical traffic remain observed usage,
separate from configuration. Consumer reads stay in the current account and apply
both resource visibility and the permission to view each consumer kind.

## Fleet map

`GET /api/v1/fleet/map` combines the optional device projection with bounded,
tenant-owned agent, runner, model and user reads, plus the available hosted model
when enabled. Hosted operator credentials and routing stay private. Each resource
kind retains its read permission and account visibility checks. The map,
`/fleet/code-activity` and `/fleet/usage` carry no whole-route permission: any
member may call them, a source the caller may not read is skipped and named in
`unavailable` and `restricted` (devices need `view_device_fleet`), code activity
drops calls from agents the resource authorizer hides before work items are
built, and usage keys work totals only by the work items that code activity
returned. Account realtime topics are not filtered per member on the server, so
the map drops a member's events that name an agent or flow it does not hold. Credential references group model
accounts without resolving secrets. Configured and observed edges stay distinct;
explicit impact directions support dependency and affected-owner traversal without
crossing into unrelated accounts at the same provider. Decommissioned agents are
never read (only a visibility-filtered count is returned), and each agent carries an
`agent_state` (onboarded, discovered, or inactive when suspended or not seen for 14
days) with `last_seen_at`. Model rows collapse into canonical models keyed by
identifier; the agent-to-model edge names the provider account it goes through, an
account names its provider as `parent_id`, and an agent's provider facet follows its
account, so one model offered by two providers does not join their blast radius.
Omitted visible nodes are
summarized by type, and source/output truncation and unavailable projections remain
explicit so a partial graph never claims complete blast-radius coverage.
`active_within_minutes` (1 to 527,040) narrows the graph to recent activity: agents, devices and
runners count by their own last-seen evidence or runtime sessions in the window;
models, provider accounts and providers need their own gateway ledger rows in the
window (being configured on, or bound to, an active agent is not activity), and
people and devices stay when something they hold is active. Configured idle
resources return only without a window or with `include_idle=true`, flagged
`idle`; every node carries `last_active_at`. Ledger rows of an agent's runtime
principal also draw an observed `uses_model` edge. People nodes carry the stored
`avatar_url` (SSO picture or manual upload), never a third-party lookup. The response echoes
the window. The console defaults to 30 days, lights the line live gateway traffic and
approvals travelled (throttled, a state change rather than an animation), and offers
instance administrators a spatial arrangement, with positions stored per user, also
as an alternative to the Overview inventory table.

## Fleet usage

`GET /api/v1/fleet/usage` adds gateway request, input/output token, optional cache
read/write token and estimated cost totals keyed by the graph's canonical model
and provider ids. A bounded visible model configuration mapping applies the same
tenant, model permission and resource visibility rules as the graph, including
available hosted models without exposing operator credentials. CRUD performs one
SQL GROUP BY per grouping over account-scoped `model_gateway` ledger rows, using
the gateway account/window indexes and excluding replay validation. The echoed
window includes UTC bounds; omitted "any" and windows over 90 days read at most
90 days. A 1,000-configuration cap sets truncation and partial flags. Missing
input/output/cost data stays explicit, cache sums remain nullable, and mixed
currencies yield no combined cost rather than an unlabelled conversion. Explicit
unpriced markers also exclude legacy numeric zero costs and mark totals partial.
Resolved prices take precedence over preflight budget pricing metadata.
Currency and pricing markers require heap reads through the existing gateway
window indexes; this endpoint does not claim an index-only scan. Deleted or
invisible model configurations contribute no node totals.

## Code activity

`GET /api/v1/fleet/code-activity` is the map's code layer: pull and merge requests
opened, commented on, reviewed and merged in the same window, counted per agent, flow
and owning person, plus the flows to place and the 40 most recent events. It reads
successful code tool calls (`runtime_session_activity`, served by the partial index
`ix_runtime_session_activity_work_tools`, capped at 5,000 rows) attributing a call in
a flow run to the flow and any other call to the managed agent whose runtime
principal made it, and forge-reported merges (`issue_cost_pull_request.merged_at`,
capped at 500 merged PRs, joined through `ix_issue_cost_execution_account_pr_key`)
attributed to the flows whose runs touched the pull request. A flow's tool-call merge and the forge's
webhook for it count once. The generic `add_comment` counts only when the wrapper
recorded a pull request target (`code_target`, a boolean kept instead of the target);
issue comments and operator notes never count. "Any time" reads 90 days. Live, the `code_activity` realtime topic carries each successful code
tool call and each first merge. The collection toolbar shares
`list-toolbar` with the other console collections; accounts are an optional layer.
The hosts give the canvas its height. Device fleet and full screen pan on wheel,
while the Overview card lets plain wheel scroll the page. Where the wheel pans
(Device fleet, full screen), Fit keeps spatial scale at least 0.85 and leaves
overflow reachable by panning; on the Overview card, where it does not, Fit
contains every node (down to the 0.2 zoom-out limit). Code activity toasts sit
in the free spot nearest the stage's top right that covers no node.

## Work history and classified calls

The optional `work` and `work_truncated` fields seed history with at most 200
distinct issues and pull requests, newest activity first, in that same bounded
window. CRUD reads each source once: successful issue/PR tools (5,000 rows,
`ix_runtime_session_activity_work_tools`), PR milestones (separate 500-row active
and merged windows in one query), current tracker snapshots and lifecycle recency
(201 rows), cost/lifecycle run links (5,000 rows), and compact execution subjects/publication
URLs (5,000 rows). Sentinel rows expose source truncation. Existing references
enrich old tracker/PR snapshots within those queries, with no per-object lookup.
Titles come from stored tracker rows or compact subjects, labels from tracker
snapshots; bodies, prompts, diffs and tool results are excluded. A stored opening
or earliest approval is not proof of current open state or latest review verdict,
so unknown values stay null. Work actors require explicit in-window run or tool
links, are visibility filtered, deduplicated and capped at five; agent ownership
and forge merge stamps alone never identify a human actor. Ambiguous and
unassigned cost links supply neither actors nor issue associations. The PR query
keeps independently capped active and merged windows, so new openings cannot
crowd an older merge out of the counts. Stored milestone merge counts retain
their contributing-flow semantics, with bounded
fan-out and explicit truncation. Issue snapshot recency is not a delivery journal
or a guarantee that every creation path preserved current labels. The normal
tool summary producer records argument sizes, not references. Such rows cannot
identify work or actors; only an explicitly stored reference can do so. This
projection neither adds argument capture nor infers an issue's creator.

Classified work calls close that gap without argument capture. The MCP call
recorder (`dynamic_fastmcp`) and the native permission hook
(`/agents/permission-check`, PreToolUse) store a compact `work_ref` in the
activity metadata (`services/fleet_work_refs.py`): the source (built-in tool,
`gh`/`glab` CLI, GitHub or GitLab MCP server by server-name pattern), the action,
the object reference (`#N`/`!N`), the repository, the forge host and up to five
issue keys parsed from a title or body as closing or plain references. Never the
arguments, the body or the command line. Native shell calls are classified at
PreToolUse with the decision's status, so an allowed command counts even if it
later failed. The PostToolUse and PostToolUseFailure hooks that Claude Code
onboarding installs report only a content-free `tool_end` row (tool id, name,
exit code, error flag, duration) through `/agents/session-event`. That row moves
the session's derived `turn_state` (`crud/runtime_session_turn_state.py`) and
does not reclassify work. The partial index
`ix_runtime_session_activity_work_ref` serves these rows next to the tool-name
index. Code activity then returns typed, deduplicated `relations` (at most 500)
among the returned work items, flows and agents: `touched` (agent or flow to an
item, with actions and call count), `resolves` (rollup PR/issue pair, closing
run links, parsed closing references), `mentions`, `triggered` (a run's trigger
subject) and `produced` (a run's published PR). `flows` lists every flow with a
run, a gateway request or code activity in the window, with `model_node_ids`
from its ledger rows (`api_usage.flow_id` or the execution's flow), falling back
to the configured model. Issue snapshots enter a window by forge update time,
creation or lifecycle revision, never by the local `updated_at` bookkeeping that
every sync bumps. `GET /fleet/usage` adds `agents`, `people`, `flows`, `devices`
and `work` totals keyed by node id: gateway tokens and estimated cost with the
same honesty rules, tool calls, approvals, PR actions, review comments and
distinct issues and PRs touched, one grouped, account-scoped query per source.

## Layout and presentation

Spatial (canvas) layout packs measured owner/machine islands first, then flows,
then providers holding their accounts and models, then work, with block gaps of
at most 48px and shelf gaps of at most 96px.

Every fleet reader resolves a runtime principal to its managed agent the way the
session explorer does (`services/fleet_principals.py`): a `managed_agent` principal
by id, the exact source pair, then the base before the first `:` of a
per-conversation id (`claude-code-<install>:<conversation>[:<subagent>]`,
`codex-<id>:<thread>`), so hook calls, approvals and gateway rows of every
conversation count for their agent. GitHub issues store the forge's own update
time in `last_updated_external` and Jira issues keep Jira's `created`/`updated`
(read from `fields` in REST results), so a sync never makes an untouched issue
look active. All three endpoints accept `users=<id,...>` (at most 50,
`services/fleet_scope.py`): the scope is computed once on the unwindowed graph
(selected people, the devices they own, the agents and runners they own or that
run on those devices, the models and provider accounts those agents use and
their providers) and then intersected with the window. Code activity keeps the
in-scope agents' work, counts, events and relations; usage keeps in-scope node
totals and counts model/provider totals only from those agents' principals and
the people's direct requests. Flows are outside a person's scope because a run
stores no triggering user. Model nodes carry `provider_id` (the provider of most
of their configurations) and `provider_account_ids`; provider nodes carry
`model_ids` and `account_ids`, provider accounts `provider_id` and `model_ids`, so
the console can draw provider > account > model containment without a lookup.

Spatial layout packs measured owner/machine islands beside the model/provider core,
with attached issue/PR rows in the work lane. The first drag stores the complete
visible arrangement per user and scope. Membership updates preserve those positions
and the camera, place arrivals beside their relationships and retain inactive slots
for seven days. A growing machine moves only the following boxes in its island.
Arrange (an icon button beside Fit, canvas only, hidden on an empty map) clears
manual positions and repacks the current nodes. Reset layout additionally clears folded groups and expanded columns.
Both spatial actions offer a six-second Undo, with reduced-motion support. Unowned layouts repack on every membership
change (people islands, flows, provider core, work) and the camera refits when a node joins, unless the user has recently
navigated. Columns (the lanes view) puts flows under the agents in one lane with a sub-header
(`FleetMapLayout.columns[].groups`, titled by `laneTitle`) and stretches the row
pitch (10px to 64px) to the stage height; where the wheel scrolls the page, Fit
also contains the tallest lane. `containers()` and `providerContents()` nest
models in their provider (optional `provider_id`, then `provided_by`, then
`provider_ids`) whenever the provider is shown. `scopeToUsers()` applies the
server's `users=` rule in the browser until a response echoes `users`; hosts
refetch on `fleet-map-users-change`. The words "Lanes" and "Canvas" live in
`utils/fleet-map-words.ts`; stored arrangement values stay `columns`/`spatial`. Bubbles are placed by
`utils/fleet-map-bubbles.ts`: beside their node, never on another node's box, at
most two per node. Lit lines carry the specific label of what travelled them
(model and tokens, native tool and status, approval, or the work action), never
a kind; MCP calls light no device line. Gateway calls carrying `flow_id` add an
observed flow-to-model line. Code activity seeds the window's merged PRs from
forge merge events, and up to 200 work items from the optional
`FleetCodeActivity.work` list. Optional `relations` join canonical work identities
and draw resolves, mentions, triggered, produced and touched edges, deduplicated
by kind and endpoints. Resolves is solid, mentions dashed; selected or live lines
carry at most six bounded labels. Explicit relations keep PRs and issues separate;
older responses retain legacy containment. `model_node_ids` adds every observed
flow model, falling back to `model_node_id`. Missing new fields remain supported.

The frontend honours optional per-node `idle` evidence. Idle nodes only appear
when Show includes Idle (configured), which makes the host request
`include_idle=true`; the active count excludes them. Nodes with explicit activity
flags do not depend on agent-binding reachability to survive a facet filter.
Optional `avatar_url` supplies a lazy 24px round image for people and their panel
headers, falling back to initials and then the generic icon.

`GET /fleet/usage` populates an In this window section for every selection. The
client accepts optional agents, people, flows, devices and work buckets alongside
models/providers, displaying only reported counters and preserving null token or
cost values as unknown. Cost is labelled est., including four decimal places below
one cent. Work usage joins live URL identities to server work ids. The work panel
also lists attributed actors, available action counts and related work links.
A window change clears old fetched totals before loading the next window.

The shared `list-toolbar` has an opt-in condensed mode for canvas hosts. Fleet Map
keeps search, Show, Users, Window (each trigger names its value), count, arrangement and More on
one row when space permits; below 1280px or inside a narrow card it uses a search
popup, Filters and the arrangement switch. The Overview keeps one stable Inventory
component in its grid, giving Map a bounded full-width row. Embedded sizing excludes
full screen so either host can cover the viewport and restore body scrolling on
exit. The Show choice remains stored per user and scope.

## Live activity and flow context

Gateway starts light the sender; real completions light the model and show measured
input/output tokens. Native permission activity identifies its managed agent
explicitly, without treating a runtime principal ID as a registry ID. Tool activity
lights the node and relationship and feeds a bounded client tally and Recent list,
labelled as events seen since the map opened. Permission allowed is not execution
success. Bubbles show four bounded metadata notes for four seconds, with a neutral
hairline and reduced-motion support. Approval commands use the existing display
payload with additional credential scrubbing; model prompts, replies and generic
argument bags are never selected by this layer. Product and model-family marks
remain in `utils/fleet-map-icons.ts`. The `bare` property hides presentation chrome.

Flow start/status messages project `fleet_context` from already-loaded execution
metadata: compact trigger refs, safe object URLs and actual parent/retry/resume/thread
IDs. They add no reads, migrations or content capture. The live story folds concurrent
runs per flow, expires completed runs after 60 seconds and retains observed work
associations as hairlines after their six-second highlight. Controlled publication's
existing `result.pr_url` attaches a PR to its recorded issue; structured reviewer
verdicts are explicitly labelled reported. Forge merge metadata confirms a merge,
but contributing flows are not a human merger. Richer normalized issue/PR events can
supply titles, label changes, confirmed review states and verified actors. Missing
fields remain unknown. This in-memory view is not a durable tracker event journal.


## Provider callbacks

Provider callback adapters can reuse account-owned encrypted secret references and [durable callback receipts](callback-receipts.md) to commit content-free verdicts and audit entries atomically across workers.


## Extension inventory and content

The console groups installations by account, agent kind, extension kind and ID.
Seat reports remain separate from authenticated agent, device and session links.
Review reads only metadata. Under the discovery writer lock, a save checks the
decision revision and observed evidence, then records the chosen hashes, pin
changes and replay receipt in one transaction.

The first inventory for a computer and agent sets a receipt time in
`discovery_start`, even when the list is empty. The unruled Inbox and pending
deliveries use the same test for later additions and changes. For older
installations the first receipt on that computer and agent provides the
starting point, including rows later marked absent. This creates no decision.

An opt-in discovery rule routes new identities, changed content and reported
releases to Inbox. The rule revision, backlog selection, reviews and Inbox
notices commit together. Both runtime evaluators share the predicate for
supported refusals. Assigning a repair leaves the gap open until fresh evidence
matches the device, policy revision and expected settings.

The Inbox groups first-scan reviews by computer and agent before counting or
paging. Individual review records still control refusals. A reviewer opens
the list and confirms its digest. Under the discovery writer lock the server
rechecks the route, current evidence and decisions before pinning versions.
A reported hash without uploaded files is marked as lacking text. Withheld
or unverified uploads, mixed hashes and missing versions require a separate
decision.

The Inbox lists what waits newest first by the date of the change
(`discovered_extension.content_changed_at`, written when a reported hash
differs or a release changes without a hash). Changes from before that column existed have no
recorded date. They sort by the last decision, and the console says "after"
that date. Items of one marketplace, plugin or publisher, or with the same
content, are served next to each other at the place of the newest one, so a
page never splits a group by order. The publisher is what the extension says
about itself and is worded that way.

A row can be approved or denied in place when exactly one unapproved version is
reported. The console shows the difference from the version approved last, or
the text when there is none. Before it saves, it reads the evidence again and
sends the shown hash only if that version is still the one that waits. The
server compares revision, evidence and hashes in the same transaction. A
version that is partly or not readable needs its own confirmation and never
joins a group decision. Several open versions, or an unreadable one, lead to
the extension's own page. A bulk decision accepts one new version per
extension. A device that still runs the approved version keeps its approval
through `keep_existing_pins`. The decision is held in the browser for five
seconds, so Undo means that nothing was sent.

### Risk check of extension text

A model can check stored text from the inventory or the Inbox. A check
never changes a decision. `extension_risk_check`
holds one row per account, kind, hash, approved hash and check version, so the
same comparison is never paid for twice. The rows are also the queue: a worker
claims one with `SKIP LOCKED`, at most two of one account run at a time, and a
claim that nobody renews for five minutes returns to the queue. A restart
continues on the next read of the overview or the next device report. Better
text for a hash drops its result, and deleting the text deletes it.

- **Input.** Only text that the device already redacted, with line numbers and
  marks for what changed since the approved version. Characters nobody sees are
  written out. An item is read in parts of 14 kB, twelve at most.
- **Trust.** The text is data between random markers. The answer must have a
  fixed shape, and a finding counts only when its quote is in the text. A
  second set of plain rules in code runs over every line. It can raise the
  risk and never lowers it. Text that addresses the checking model is itself a
  finding.
- **Result.** `none`, `look` or `high`, a sentence, and quoted lines by
  category. `coverage` is `full` only when every file was read and the stored
  text was verified against the hash. Anything else is shown as partly checked
  or not checked, with the reason. The console says "No risk found by
  <model>", never "safe".
- **Order.** In the Inbox a risk comes first, then everything open, then items
  without a risk (`rank_of` and `rank_sql` in `crud/extension_risk_check.py`).
  **Approve all** takes the rows of `GET /console/inbox?clear=true`: fully read,
  no risk, one open version. It asks once, can be undone, and the server
  compares every version again, as for any other bulk decision.
  A row whose check found a risk, has not finished or did not read everything
  offers **Review** in place of **Approve this version**. Select all and
  group actions leave it out too; a group of such rows can only be denied. The counts of the
  overview add up to the waiting items: agent types and items with several open
  versions are `no_version`.
- **Inventory.** The preview reads present versions independently of review
  state, groups copies by kind and hash and prices the distinct readable
  versions without decrypting them. A manual request carries the exact version
  keys and a digest of the estimate. The server checks them again before
  queueing. The worker verifies the confirmed destination against the models
  the requester can still use. Removing or redirecting it stops the check.
- **Consent and cost.** Nothing is sent until a person starts it. The first
  press names the model, the number of items and the estimate, and can turn on
  checks of new changes (`Account.meta_data["extension_risk"]`, permission
  `manage_policies`, and `manage_agents` because the checks run as that
  person). A request that names another model than the one that
  would answer is refused with 409. Calls run as the person who started them,
  under the account's budgets, with usage purpose `extension_risk_check`, and
  Spend lists them as Extension risk checks. No model, a used-up allowance or a
  timeout ends as a reason in the row and stops what that person asked for, not
  the checks of others. Manual review does not depend on it.
- **Workers.** A process has four threads for all accounts (`RiskWorkers`). They
  take one item per account in turn, at most two at a time for one account.
- **Reading a result.** The list carries fixed words only. The sentence and the
  quotes are encrypted at rest and served by an audited read that needs
  `manage_agents`, like the text. Logs name neither.

`scripts/measure_extension_risk.py` runs the check over a labelled synthetic
set against any OpenAI-compatible server and prints missed harmful items and
false alarms. Run it before changing the prompt, the rules or the version.

Each distinct settings report appends an account-scoped receipt. A reporter
can supply an event ID and observation time to deduplicate retries. A runner can report
only for its own device. An administrator's manual report retains its source.
The latest snapshot advances by observation time, capped at server receipt
time. Older observations remain in the paged history. Fetching an overlay
creates no receipt. Only an authenticated session can link a load to a device.
Settings receipts stay separate from runtime outcomes.

The audited account setting controls inventory and content ingress for CLI and
runner collectors. Turning collection off preserves the retention rules for
existing data.

Reports carry bounded v5 metadata per extension: descriptions from front
matter, the plugin manifest or its marketplace listing (bodies and READMEs stay
in the opt-out content pass), invocation, publisher, marketplace, homepage and
repository hosts, licence, declared tools, hook events, bundle contents and MCP
transport. The server derives a plain-words capability list from those facts
(`preloop/schemas/extension_capabilities.py`), stores its keys per row for the
console's capability filter, and computes the labels at read time for the
"What it can do" column.

Installed agent extension inventory, including standalone MCP servers, uses a
bounded, metadata-only v4 discovery contract. Nullable JSONB `details` carries
bounded descriptions and invocation.
`discovered_extension` stores presence per account, device, profile and agent;
`extension_approval` stores account-wide decisions independently of
inventory retention, and `extension_approval_pin` pins a decision to reviewed
content hashes. Every change to either (approve, unapprove, bulk decision,
pin, unpin) also appends an `extension_decision_event` row with the replaced
state and the decider, and writes an `extension_approval` audit row after
commit, so the current row can be overwritten without losing who decided
what. CRUD owns reconciliation, approval joins and the single
`effective_state` derivation (`content_changed` when a pinned approval meets an
unpinned hash). Only complete
app scans prove absence; older reports cannot replace newer inventory. The
inventory record carries no extension file, command or source URL. See the
[discovery reporting guide](../guide/agent-discovery-reporting.md#extensions).

Extension content for review is a separate, on-by-default upload that follows a
manual or automatic runner report. MCP servers are inventory-only: their definitions
are hashed, and their bodies are not uploaded. The collector redacts text on the
device (the vendored gitleaks default rules in `cli/internal/redact` plus local rules), asks the
server which reported hashes it lacks and uploads only those. `extension_content`
stores one Fernet-encrypted document per account, kind and inventory hash; the
server recomputes the hash from the uploaded manifest and verifies unredacted
text against its digest. Reads need `manage_agents` and are audited. The account
setting, the device flag and per-extension exclusions turn it off; see the
[content contract](../guide/agent-discovery-reporting.md#extension-content).
[Session identity](gateway.md#runtime-session-identity) covers subagent lineage.
