# Full-repo review presets (architecture-strategy, code health, standards walk, docs currency)

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

These flow presets review a **whole repository** rather than a diff. They
complement the diff-scoped [Pull Request Reviewer preset](pull-request-review.md): PR review runs
on every change and stays cheap; these run rarely (per release, on a
schedule, or on demand), sample the repository deterministically, and
declare exactly what they covered. Each run is a single execution that
ends by writing `/workspace/result.json` with a versioned schema, plus a
human-readable evidence pack under `/workspace/evidence/`. Preloop captures
`result.json` as a first-class execution artifact, retrievable via
`GET /api/v1/flows/executions/{execution_id}/result`.

| Preset | Lens | result.json schema |
| --- | --- | --- |
| Architecture and Strategy Conformance Review | Declared intent vs observed structure: conformance register over the repo's own architecture/mission/ADR declarations, drift findings (responsibility drift, dependency direction violations, undeclared load-bearing components, dead declared components, technology drift, non-goal violations) | `preloop.review.arch/v1` |
| Full Repo Code Health Review | Correctness risk, quality, performance hotspots, dead code, and test coverage **shape** over a sampled whole-repo pass, with a per-module health register | `preloop.review.codehealth/v1` |
| Standards Compliance Walk | Payload-named standards normalized into a requirement register (`met | gap | partial | declared` plus mandatory `not_checkable`) | `preloop.review.standards/v1` |
| Docs Currency Review | Is the README still true: five checkable claim types (entry points, services, dependencies, environment variables, build or run commands) extracted from the documentation and verified against the code, emitted as a drift list of (claim, where the doc says it, what the code shows) | `preloop.review.docscurrency/v1` |

**A repository full of separate projects** is one layer above these four:
the [Portfolio Review preset](portfolio-review.md) discovers the projects
in such a repository from manifests only, asks a human which ones to
review, then starts one child execution per selected project per lens
(docs currency, code health, release security audit) and aggregates what
they reported into `preloop.review.portfolio/v1`. It reuses the lenses
below unchanged rather than restating them. Its agent is read only on
the same terms as the four: what leaves that run (the report as a pull
request, the approved follow ups as issues) is written by the platform
after the agent has exited, never by a tool on its allowlist.

They are a **family sharing one skeleton**, not one parameterized preset:
the four lenses have different required inputs, different failure modes
when inputs are missing, different result schemas, and different run
cadences, and the layered preset loader lets an installation override or
disable one lens without touching the others.

**Security posture is not re-reviewed here.** SBOM verification,
vulnerability matching, secrets hygiene, and CI hardening belong to the
[security audit presets](security-audit-presets.md) (referenced, not
duplicated). If a review pass trips over something security-shaped, it
files one referral finding pointing at that family (a `file:line` pointer
only, never a secret value) and moves on. The Standards
Compliance Walk marks security rows of a named standard
`covered_elsewhere: release-security-audit` instead of re-checking them.

**One-minute verdict cover.** Every review report leads with the same
one-page cover every [audit preset](security-audit-presets.md) requires
on its human-readable report (`audit-report.md`, `vuln-report.md`,
`dossier.md`), so nobody has to write a verdict summary by hand. The
cover sits at the top of `architecture-review.md`,
`code-health-report.md`, `standards-report.md`, or
`docs-currency-report.md`: a verdict sentence
first, then three labelled boxes (What we checked / What we did not
check / What you should do next week). Strictly one page. The cover may
only summarize findings already present in the body; the "What we did
not check" box is mandatory and may not be empty when anything was out
of scope (security always is, so that box always names the Release
Security Audit family at minimum). The machine `result.json` contract is
unchanged.

### Flow-level result schema

Any flow (not only these presets) can set an optional **result schema**: a
JSON Schema (draft 2020-12, at most 64 KiB) for the `result.json` its agent
writes. Set it under *Result schema* in the flow form, or as `result_schema`
(with `validate_result`, default true) in the flows API. A schema that is
too large or is not a valid JSON Schema is rejected when the flow is saved.

When the flow has a schema and *Validate result* is on, the captured
document is checked at capture time. A run is SUCCEEDED only when the agent
reported success **and** the document matches the schema. Otherwise the
run ends FAILED with `failure_category: result_schema_invalid`; the errors
(JSON path and message, at most 20) are stored on the execution and listed
on the execution page, and the document itself is still stored so you can
inspect it. `GET /api/v1/flows/executions/{id}/result` returns them as
`schema_validation: {valid, errors[], error_count}` (null without a
schema), and `flow.execution.finished` carries `result_schema_valid`
(`true`, `false`, or `null`). Flows without a schema behave as before. The
CRA security-audit presets keep their dedicated validator and are exempt
from the generic one. Platform metadata such as `container_termination` is
not part of the checked document.

## The shared skeleton

All four presets follow the same guarantees:

- **Strictly read-only.** No issue creation, no comments, no commits, no
  pushes, no external mutation. `allowed_mcp_servers` and
  `allowed_mcp_tools` are both empty: a repo walk needs only the checkout
  and the sandbox, and every deliverable leaves through the artifact
  channel.
- **One repository per run.** Checkouts from the flow's git clone config
  live under `/workspace` (`target_repo_path` disambiguates when several
  exist), or the payload supplies `repository_url` for an anonymous
  read-only clone. Every `file:line` pointer refers to the recorded HEAD
  commit SHA.
- **Phased for cost.** A command-only inventory first (`git ls-files`,
  size/extension buckets, churn from `git log` name-only output), then a
  **deterministic sampling plan** (entry points, module boundary files,
  top-by-size and top-by-churn per module, everything under
  `focus_paths`, nothing under `exclude_paths`), no random sampling, so
  consecutive runs stay comparable.
- **Declared coverage.** `result.json` carries a `coverage` block
  (`files_total`, `files_opened`, `plan_completed`, per-module sampling
  basis (`full_repo_searches` in the standards walk, which does not
  sample), `not_reviewed`). Absence claims are valid only for opened files
  or recorded full-repo searches, and `pass` requires the plan to have
  completed.
- **Budget knobs** (payload, all optional): `depth`
  (`quick | standard | deep`, default `standard`: 60, 150 or 400 files opened),
  `max_files_opened`, `max_file_kb`, `focus_paths` / `exclude_paths`,
  plus a per-finding verification budget (at most 2 greps and 2 file
  reads) inherited from the Pull Request Reviewer.
- **Freeze-floor drift.** Deliver a previous run's `result.json`
  (`previous_result_path` in the seed, a hygiene-checked URL, or
  `previous_result_execution_id` naming a previous execution, see
  [Baseline from a previous run](#baseline-from-a-previous-run)) and the
  run classifies everything as new / persisting / resolved. Previous open
  items are a floor: each must reappear re-verified against the current
  checkout or be resolved with a reason and evidence; silently dropping
  one fails the `freeze_floor` check. With no baseline delivered, `drift` is
  `null`; a baseline is never guessed.
- **Verdict honesty.** Verdicts (`pass | pass_with_findings | fail`) are
  computed only from open findings, open gap/partial rows, coverage, and
  the freeze floor. **The register can never upgrade a verdict**: `met`
  rows, `declared` rows, resolved items, and positive prose never raise
  it, and `declared` (a stated commitment the files cannot verify) is
  not a pass. `not_checkable` is required, never empty by assumption.
- **One-minute verdict cover.** The human-readable report artifact
  opens with a verdict sentence and the three-box cover described
  above, before any table or finding list. Additive on top of the
  existing report body; `result.json` is unchanged.
- **Evidence envelope.** Same `checks[]` (deterministic facts) vs
  `assessments[]` (marked judgment) split as the Observe/Eval and
  security presets; every artifact carries the line:

> Machine-generated review evidence. Not a certification, audit opinion,
> or legal advice.

Payload URLs are treated as hostile input, with the same hygiene rule as
the security presets: http(s) only, refusing loopback, private-range,
link-local, and cloud-metadata targets, with refused URLs recorded as
skipped inputs.

## Input contracts per lens

### Architecture and Strategy Conformance Review

Declared intent is attached or discovered, in order of precedence:

1. Payload `intent_docs`: workspace-relative paths (deliverable inline
   via the standard [`workspace_files` seed](../../webhook-triggers.md#seed-files-into-workspace-workspace_files))
   or hygiene-checked URLs.
2. Repository conventions: `ARCHITECTURE.md`, `docs/architecture*`,
   `README.md` (head), `MISSION.md`, `STRATEGY.md`, `VISION.md`,
   `ROADMAP.md`, accepted ADRs under `docs/adr/` or `docs/decisions/`,
   `CONTRIBUTING.md` (head), and agent instruction files (`AGENTS.md`,
   `CLAUDE.md`).

Every declaration entering the conformance register carries a
`file:line` source pointer: a declaration the agent cannot point to
does not exist. **No intent docs is not a failure**: the run records "no
declared intent" as a gap row, marks conformance rows `not_checkable`,
still reports the observed architecture, and caps the verdict at
`pass_with_findings`. Purpose/fit commentary (does the code serve the
declared mission?) appears only in `assessments`, marked as judgment.

### Full Repo Code Health Review

Needs nothing beyond the checkout. It reads the project's own
conventions first (agent instruction files, README head, lint/formatter
configs) and judges the code by those, not generic taste. Five lenses:
correctness risk, quality, performance hotspots, dead code, and test
**shape**: the test map is derived from file layout (test-to-source
ratios, untested entry points) and is never presented as measured
coverage. Output includes a per-module health register (one row per
lens) and a findings ledger with stable ids
(`health:<lens>:<path>:<slug>`).

### Standards Compliance Walk

The payload must name the standards: the preset **refuses to run
without one** (guessing which standard applies would contaminate the
register):

<!-- example: fragment -->
```json
{
  "standards": [
    {"id": "styleguide", "name": "Example in-house style guide", "source": "docs/styleguide.md"}
  ],
  "depth": "standard",
  "previous_result_path": "previous/result.json"
}
```

`source` is inline text, a seeded workspace path, or a hygiene-checked
URL. Alternatively `"repo_declared": true` walks only the standards the
repository itself declares (lint configs, CONTRIBUTING rules, referenced
style guides, agent instruction files). With neither, the run ends with
an `error` verdict naming the missing input. Standards are normalized
into atomic requirements (`<standard>:R<n>`) with obligation levels
(`mandatory` vs `recommended`) taken from the standard's own wording; a
`gap` is an absence claim and must be backed by a recorded full-repo
search pattern, and requirements a repository cannot evidence
(organizational process, runtime behavior, personnel, hosted
infrastructure) land in `not_checkable`, never faked. Any `mandatory`
gap fails the run.

### Docs Currency Review

Needs nothing beyond the checkout, and takes `project_path` when the
project under review is one directory of a larger repository (everything
read, searched, and claimed is scoped to that subtree; `docs_paths`
overrides document discovery). It extracts claims from the project's
documentation and checks each one against the code. **Five checkable
claim types only** (`entry_point`, `service`, `dependency`, `env_var`,
`command`), because a sixth would turn the lens into a prose critic.
Everything else a document says is out of scope: no finding about
writing quality, tone, structure, or completeness is ever emitted, and
missing documentation is not drift (a claim that was never made cannot
be wrong). Statements skipped for being an unsupported claim type are
counted in `coverage.unsupported_statements_skipped`, never reported as
findings.

Each claim carries a `<path>:<line>` pointer into the document and the
**recorded search** that classified it (the exact pattern, the scope it
ran in, and the matches it returned), then lands in one of three
statuses:

| status | meaning | family grammar |
| --- | --- | --- |
| `holds` | the search found what the document says | `met` |
| `drifted` | the search was complete over its scope and the documented thing is absent, renamed, moved, or contradicted | `gap` |
| `not_checkable` | the checkout cannot decide it (hosted infrastructure, an operator-held credential, a tool installed elsewhere, a budget exhaustion), recorded with its reason | `not_checkable` |

`partial` and `declared` are not used by this lens, and a
`not_checkable` claim is never counted as holding. Severity applies to
drifted claims only: `high` when a reader following the document fails
immediately (a build or run command or an entry point that does not
exist), `medium` for a service, dependency, or environment variable the
code does not show, `low` when the documented thing still exists but
moved. Any high-severity drift fails the run; `pass` needs a completed
plan with nothing drifted and nothing `not_checkable`.

## Baseline from a previous run

Drift needs a baseline, and until now the only way to deliver one was to
attach the previous `result.json` as a file: `previous_result_path`
pointing at a [`workspace_files` seed](../../webhook-triggers.md#seed-files-into-workspace-workspace_files), or a
hygiene-checked URL. Both need a human holding the previous result, and
the seed transport is capped at 96 KiB base64 per file, below a full
review envelope.

`previous_result_execution_id` avoids handling the file. The
payload names a previous **execution**; the runner reads that execution's
stored result and writes it into the workspace at `previous/result.json`
before the agent starts, which is exactly where a seeded baseline would
have landed:

<!-- example: fragment -->
```json
{
  "previous_result_execution_id": "0f1d4c0e-7a1c-4a9a-9a8f-2f0b1d4c0e7a"
}
```

`"last"` means this flow's own most recent execution that reported a
result, which is what a subscription wants: a schedule cannot know an
execution id in advance, and a pinned id would freeze every future run
against one baseline.

<!-- example: fragment -->
```json
{
  "previous_result_execution_id": "last"
}
```

Rules, in the order they bite:

- **Explicit file wins.** If the payload also names
  `previous_result_path` or `previous_result_url`, or seeds a file at
  `previous/result.json`, the execution id is ignored and nothing is
  fetched. The caller who attached a file said what they wanted.
- **Account scoped.** The lookup is scoped to the account that owns the
  flow, so an execution in another account behaves exactly like one that
  never existed: same outcome, same reason string, nothing to probe
  with.
- **Degrades, never fails.** An id that does not resolve, an execution
  that stored no result, or a result over the cap does not fail the run.
  The runner writes `previous/baseline-mismatch.json` instead
  (`{"baseline_mismatch": true, "reason": "..."}`), the preset sets
  `baseline_mismatch` in `result.json`, `drift` stays `null`, and the run
  continues. Reasons are `previous_result_unavailable` (unknown, foreign
  or malformed id), `previous_result_missing` (no stored result), and
  `previous_result_too_large`.
- **Size cap.** A stored result above **256 KiB** of serialized JSON is
  refused with the `previous_result_too_large` marker rather than
  truncated: truncated JSON is not a baseline, it is a parse error. The
  presets keep `result.json` under 200 KB, so the cap sits above the
  contract it serves.

### Scheduled review subscription

A schedule carries a static `payload` alongside its timing, which is how
a scheduled run states the key (a schedule has no request body):

<!-- example: schedule -->
```json
{
  "type": "weekly",
  "days": ["mon"],
  "at": "07:00",
  "timezone": "Europe/Athens",
  "payload": {"previous_result_execution_id": "last", "depth": "standard"}
}
```

Every Monday run then diffs against the previous Monday's result with
nobody in the loop: `drift` names new, resolved and persisting items, and
the freeze floor is enforced against the baseline the runner delivered.
The schedule payload is bounded (20 keys, 4 KB) and may not declare
`workspace_files`: inline file seeding belongs to a caller who can read
the response, not to a stored config.

## Evidence pack layout

```
/workspace/evidence/
  inventory.json               # phase-1 command-only inventory (all four)
  findings.json                # machine-readable findings/register ledger (all four)
  drift-report.md              # only when a baseline was delivered (all four)
  architecture-review.md       # human-readable review; opens with the one-minute cover
  conformance-register.md      # declaration register (architecture-strategy)
  code-health-report.md        # human-readable review; opens with the one-minute cover
  health-register.md           # per-module register (code health)
  standards-report.md          # human-readable walk; opens with the one-minute cover
  requirements-register.md     # requirement register (standards walk)
  docs-currency-report.md      # human-readable review; opens with the one-minute cover
  claims-register.md           # claims register (docs currency)
```

`result.json` stays under 200 KB; long listings live in the pack and are
referenced from `artifacts`. The execution page Report tab reads those
`evidence/` files from the pack (the report, `findings.json`, and the
register) instead of asking the operator to download the archive.

## Honest limits

- Coverage is sampled and declared, not total: a clean register row
  means "clean in the opened sample", and the `coverage` block is the
  scope of every claim.
- These are engineering reviews, not conformity assessments: no
  regime profile, no certification, and the standards walk checks only
  what a repository can show.
- The docs currency lens checks whether documentation is **true**, never
  whether it is well written, and it never edits a document: a clumsy
  but accurate README passes with zero findings, and documentation that
  simply says nothing about an area produces no claim at all.
- Freeze-floor enforcement is reported by the run and owned by
  downstream validation; the agent never self-grades the floor.

## Native Codex structured results

A hosted Codex flow uses `agent_config.native_result: true` with a
`result_schema` and `validate_result: true`. When the flow does not set the
key, it defaults to `true` for the Codex review presets (Pull Request
Reviewer, the four full-repo lenses above, and Portfolio Review) and for every
flow in read-only review mode (`git_clone_config.publication_mode:
read_only`), provided the flow has a result schema with validation on;
without a schema the default stays off, because there is nothing to
constrain the answer to. An explicit `false` is always respected. The
setting a run actually used is recorded on the execution's trigger details
under `_native_result` (`{"value": true, "source": "default"}`). A Codex run
that exits 0 without confirming success says in its failure message whether
`agent_config.native_result` was on and points to this section. The adapter passes the schema to the
pinned CLI's `--output-schema` and captures its final answer with
`--output-last-message`. Native completion instructions ask for that final answer
in the required format. In read-only reviews, capture preserves the final answer
separately from an agent-written `/workspace/result.json`: a usable native answer
wins, otherwise the file must pass schema and review integrity checks. An explicit
native failure remains authoritative. Other native flows retain the existing
`/workspace/result.json` capture path. The normal capture-time schema and
completion-status gates still decide success. See the
[read-only review contract](restricted-ci.md) for details. A schema-valid native verdict
confirms completion without an additional `status` field or printed success
marker: `approve` and `request-changes` both describe a finished review. Explicit
failure/incomplete statuses and required publication gates still apply.
Setting a schema alone keeps
the existing file-writing contract.

For native results on OpenAI model families (including Azure and OpenAI models
routed through another provider), saving a flow checks the strict structured-output
schema: every object, including array items and definitions, must set
`additionalProperties: false` and require every declared property. Use nullable
types for optional values. Unsupported schema compositions are rejected with the
schema path. These checks also apply when an update enables native results or
changes the model. The stored schema is preserved; capture-only schemas and other
model families, including JSON-mode fallbacks, retain their existing validation.
Provider schema rejections end the run with `model_config`.

For Responses requests translated to Chat Completions, the gateway maps
`text.format` to `response_format`. The gateway checks provider/model support for
structured output and returns an explicit error when the schema is unsupported,
so the schema is never dropped silently. Other unsupported OpenAI options are
still dropped as usual, preserving provider compatibility. The pinned CLI resume
command lacks the schema flag, so follow-up rounds in this mode (PR comment
follow-ups, restored sessions) start cold: the prior agent session is not
restored, and the execution timeline and agent log say so. Feedback and
`max_resumes_per_pr` settings stay valid; the follow-up runs without the prior
conversation context. Unconstrained recovery rounds
and completion reminders remain disabled. Native schema output cannot
ensure completion within a token/time budget, or execute an arbitrary trusted
helper. Consumers requiring a helper-bound diff/challenge must still verify those
requirements independently; a valid JSON shape is insufficient. Hosted
read-only reviews additionally expose a controller-computed
[diff identity and completion evidence](restricted-ci.md#reproduce-the-reviewed-diff),
which bind the admitted repository input without relying on model-authored fields.

The **Observe / Eval** preset (`observe-eval`) includes the documented
`preloop.eval.result/v1` schema. It requires schema, status, summary, numeric
metrics, named boolean checks with details, and string artifact references.
Sync the global preset through the normal preset-sync deployment operation;
existing customized account flows are not silently rewritten. Observe / Eval is
not a review preset, so native generation stays an explicit opt-in there.
