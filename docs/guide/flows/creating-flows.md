# Creating Flows

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Create a flow that runs an AI agent when an event fires (a GitHub PR, a GitLab MR, a Jira ticket, or any HTTP webhook) with approval routes enforced on every prelooped tool call.

---

## Overview

**Flows** are event-driven automation workflows in Preloop. Each flow:

- **Triggers** on events (GitHub PR, GitLab MR, Jira ticket, webhook)
- **Executes** AI agent tasks using configured tools
- **Respects** approval routes on prelooped tools
- **Logs** complete audit trail of all actions

**Key Concepts:**

- **Flow** - The automated workflow definition
- **Trigger** - Event that starts the flow (webhook or tracker event)
- **AI Agent** - The agent runtime (harness) that executes the flow, for example Codex CLI, Gemini CLI or OpenCode
- **AI Model** - The LLM powering the agent (for example GPT-5.4 or Claude Sonnet 4.7)
- **Prompt Template** - Instructions for the agent (supports variable interpolation)
- **Tools** - MCP (Model Context Protocol) tools the agent can use (respects approval routes)
- **Execution** - Single run of a flow (triggered by an event)

**Loop engineering and the software factory.** Two terms describe what flows are for. *Loop engineering* is the practice of designing the loop that drives an agent: what starts it, how its work is checked, when it retries and when it stops, instead of prompting it by hand. A flow is one such loop, with a trigger, a budget, a tool policy and a record of every call. A *software factory* is what you get when several loops are connected to your tracker and your CI, for example triage, implementation, review and release, with people signing off the work. The presets are ready-made loops to start from, for example [issue triage](issue-triage.md), [issue implementation](automated-issue-implementation.md) and [pull request review](pull-request-review.md).

---

## Creating Your First Flow

![The Flows page with five flows, their triggers and recent runs](../../assets/screenshots/guide/flows.png)

### Step 1: Navigate to Flows

1. Click **Flows** in the left sidebar
2. Click **Create flow**

### Step 2: Choose Creation Method

You have two options:

**Option A: Use a Preset**

Start from a template for common automation scenarios (auto-triage issues, deploy on PR merge, create a ticket from a webhook). Click a preset card to select it.

Flows cloned from a preset track their source: if the preset is later updated, the flow shows a **preset update available** badge and you can apply or dismiss the update. Applying overwrites the prompt/tools unless you customized them (customizations are flagged as `prompt_customized` / `tools_customized`).

To apply any preset to a flow that already exists, use
`POST /api/v1/flows/{flow_id}/apply-preset` with `{"preset_id": "...", "dry_run": true}`
to preview, then again without `dry_run` to save. It copies the preset's
description, icon, prompt, harness (`agent_type`), MCP server and tool
allowlists, result schema, `validate_result` and `precheck`, and merges the preset's
`agent_config` keys over the flow's, except run limits: the flow's `limits` are always kept and a preset's `limits` are ignored (the response, dry run included, reports them as `ignored_preset_limits`).
Preset fields that are unset never clear a value. The flow keeps its identity,
webhook credentials, review grant, preset link and execution and trigger
settings. The response lists `changed_fields` with `before` and `after`
values (and the saved `flow` when not a dry run), `preset_schedule` (the
schedule timing the preset pairs with its content, such as the hourly
schedule a pre-check relies on) and `not_applied_fields` (differing execution
and trigger settings, such as timeout, enabled state, approval window and
public webhook settings). The flow's schedule changes only
when you send `"apply_schedule": true`: the flow then takes the preset's
schedule timing and keeps its own schedule payload; a flow not triggered by
a schedule is refused with `422`. The change runs the same
validation as `PUT /api/v1/flows/{flow_id}`, so it cannot grant anything a
normal edit by you could not; it bumps the flow revision, accepts `If-Match`,
and is recorded in the audit log as `preset_applied`. The console does not
offer this action yet.

For the Pull Request Reviewer, the review delivery gate is off unless the flow
itself sets `git_clone_config.review_publication.required: true`. The current
preset copies that block into new flows; existing derived flows never inherit
it from the preset or a catalog sync. Opt each existing flow in only after
verifying a consistent API and worker deployment with the API writing review
receipts. During version skew, a successful review tool call for the triggering
PR with no receipt can yield `unverified` / `receipt_unavailable`: the run
succeeds with a warning, but publication for the reviewed head is unproven.
See [Review delivery check](pull-request-review.md#review-delivery-check).
The [API opt-in example](pull-request-review.md#enable-an-existing-flow)
preserves the full clone configuration and describes the canary check.

Four presets (SBOM Verify, SBOM Exploit Check, Release Security Audit, Component Due Diligence Record) turn a CI-emitted SBOM into a versioned `result.json` plus a human-readable evidence pack for a human assessor: see [Security audit presets (CRA evidence packs)](security-audit-presets.md).

**Option B: Blank flow**

Build a custom flow from the ground up. Pick **Blank flow** at the top of the form.

For this guide, we'll start from a blank flow.

---

## Flow Configuration

The name, trigger, agent/model, prompt and tools remain open in the form.
**Advanced** sections summarize model routing, runner/image settings, Git
workspace, feedback, notifications and limits. A saved non-default value opens
its section automatically. Validation opens the section containing an invalid
field and focuses that control.

The sticky action bar keeps **Cancel** and **Save** reachable. Leaving a changed
form asks whether to discard edits, including Back/sidebar navigation and closing
or reloading the browser tab. Successful saves clear the prompt; failed saves
keep the draft. Starting GitHub authorization preserves the draft across its
redirect.

### Basic Information

**Name** (required)
- Clear, descriptive name
- Shows in flow list and execution logs

**Description** (optional)
- What the flow does
- When it should trigger
- Any special conditions

**Examples:**

```yaml
Name: Auto-triage Critical Issues
Description: Automatically labels GitHub issues as "critical" when created with "urgent" in title

Name: Deploy to Staging on PR Merge
Description: Triggers deployment to staging environment when PR is merged to main branch
```

---

### Trigger Configuration

Flows can be triggered by:

1. **Webhooks**: HTTP POST from any external service
2. **Tracker events**: GitHub, GitLab, Jira events
3. **Schedules**: an interval, daily or weekly time, or cron expression, see [Schedule Triggers](flow-triggers.md#schedule-triggers)

#### Option 1: Webhook Trigger

**When to use:**

- Custom integrations
- Services without native tracker support
- Manual triggers via API
- Testing and development

**Configuration:**

1. Set **Trigger type** to **Webhook**
2. Save the flow, then on the flow details page click **Rotate webhook secret**
3. Copy the new URL (it is shown only once) and use it to trigger the flow

**Webhook URL format:**

```
https://<your-preloop-host>/api/v1/webhooks/flows/{flow_id}/{webhook_secret}
```

**Example payload:**

```json
{
  "event": "payment_received",
  "amount": 1500,
  "customer_id": "cust_123",
  "contract_id": "contract_456"
}
```

**Access in prompt template:**

```
Customer: {{trigger_event.payload.customer_id}}
Amount: ${{trigger_event.payload.amount}}
```

#### Option 2: Tracker Event Trigger

**When to use:**

- GitHub PR/issue events
- GitLab MR/issue events
- Jira ticket events
- Automated workflows based on development activity

**Configuration:**

1. **Trigger type:** Tracker event

2. **Tracker**: choose from your configured trackers
   - If no trackers exist, add one under **Trackers > Add tracker** (see [Trackers and code hosts](../integrations/index.md#trackers-and-code-hosts))

3. **Organization**: the GitHub org, GitLab group, or Jira project

4. **Projects (optional)**: specific repository or project
   - Can leave empty to trigger on all projects in organization

5. **Events**: what triggers the flow
   - GitHub: Issue opened, PR opened, PR merged, push, etc.
   - GitLab: MR opened, MR merged, issue opened, pipeline, etc.
   - Jira: Issue opened, issue updated, comment created, etc.
   - A flow can subscribe to multiple event types at once (`trigger_event_types` is an array), for example, trigger on both `issue_opened` and `issue_updated`

**GitHub Event Types:**

- `issue_opened` - New issue created
- `issue_updated` - Issue title or description edited
- `issue_labeled`, `issue_unlabeled` - Label added to or removed from an issue
- `issue_assigned`, `issue_unassigned` - Issue assignee changed
- `issue_closed` - Issue closed
- `issue_reopened` - Issue reopened
- `pull_request_opened` - New PR created
- `pull_request_updated` - PR edited or new commits pushed
- `pull_request_review_requested` - Reviewer requested on a PR
- `pull_request_ready_for_review` - Draft PR marked ready for review
- `pull_request_closed` - PR closed without merge
- `pull_request_merged` - PR merged
- `pull_request_reopened` - PR reopened
- `comment_created` - New comment on issue/PR
- `comment_updated` - Comment edited
- `push` - Code pushed to repository
- `release` - New release published
- `workflow_run`, `check_run`, `check_suite` - GitHub Actions and check events

**GitLab Event Types:**

- `issue_opened`, `issue_updated`, `issue_closed`, `issue_reopened`
- `merge_request_opened`, `merge_request_updated`, `merge_request_closed`
- `merge_request_merged`, `merge_request_approved`, `merge_request_reopened`
- `comment_created`, `comment_updated`
- `push`, `tag_push`
- `pipeline` - Pipeline event (success, failure, etc.)
- `release` - Release published

**Jira Event Types:**

- `issue_opened` - New issue created
- `issue_updated` - Issue field changed
- `issue_deleted` - Issue deleted
- `issue_labeled`, `issue_unlabeled` - Labels added or removed in an edit
- `issue_status_changed` - Issue moved to another status
- `comment_created`, `comment_updated`, `comment_deleted`

**Event Filters (Optional)**

Narrow when the flow triggers with filters:

- **Author/Creator** - Username who created the issue/PR
- **Assignee** - Who it's assigned to
- **Reviewer** - Requested reviewer (PR/MR only)
- **Labels** - At least one of the specified labels (use `labels_all` to require every label)
- **Milestone** - Milestone name (GitHub/GitLab only)
- **Priority** - Jira priority (Highest, High, Medium, Low, Lowest)
- **Issue Type** - Jira issue type (Task, Bug, Story, Epic, etc.)
- **State** - PR/MR state (open, closed, merged)
- **Draft** - Filter draft PR/MRs
- **Merged** - Only trigger if PR/MR is merged
- **Mergeable State** - GitHub: clean, unstable, dirty, blocked
- **Target branch** - Branch a PR/MR merges into (`target_branch`, set through the API)

**Filter logic:**

- All filters are AND (all must match)
- Within `labels`, any one label is enough (OR)
- Empty filters match everything

**Example: Only Critical Bugs**

```yaml
Event: issue_opened
Filters:
  labels: [bug, critical]   # bug OR critical
  assignee: jane-doe
```

**Example: Only Merged to Main**

```yaml
Event: pull_request_merged
Filters:
  target_branch: main  # in trigger_config
```

**Access Trigger Event Data in Prompt:**

This GitLab example reads the issue fields. GitHub and Jira payloads use other
paths:

```
Issue Title: {{trigger_event.payload.object_attributes.title}}
Issue URL: {{trigger_event.payload.object_attributes.url}}
Author: {{trigger_event.payload.user.username}}
Labels: {{trigger_event.payload.labels}}
```

See [Flow Triggers](flow-triggers.md) for the payload of each event type.

---

### AI Agent Configuration

Flows need an AI agent to execute the automation tasks.

#### Select the agent runtime

Pick the agent in **Agent runtime**. Hosted options:

1. **Codex CLI** (default)
   - Fast, non-interactive agentic coding (`codex exec`)
   - Best for: Code generation, file manipulation, git operations

2. **Gemini CLI**
   - Google's terminal agent
   - Best for: Google ecosystem integrations

3. **OpenCode**
   - Lightweight multi-provider agentic coding CLI
   - Best for: Quick code tasks, scripting, automation

4. **Pi** and **DeepSeek Harness**
   - Additional hosted harnesses; see [Pi and DeepSeek Harness adapters](../../architecture/flows.md#pi-and-deepseek-harness-adapters)

**Agent CLIs on your own machines.** The same list offers **Cursor on my
runner** and the Copilot CLI, Claude Code and Devin CLI private runner host
profiles. A flow can run these agents on a private runner that reports the
harness as signed in. Turn on **Route by harness**, pick the model, and
choose what happens when no runner is eligible (`harness_fallback`:
`queue`, `fallback_server` or `fail`). Those runs use the runner user's own
login and seat; Copilot, Cursor and Devin runs are not gateway metered. See
[Your machine as a Preloop runner](../runners/your-machine.md#flows-on-your-machine)
and [Model routing](model-routing.md).

#### Codex tool profiles

Hosted Codex flows can set `agent_config.codex_tools` to `default` or `lean`.
Omitting it is identical to `default`: existing flows and every shipped preset
keep their current behavior. Unknown values are rejected when saving a flow.

For a flow that needs shell commands and its MCP allow-list, opt in with:

```json
{
  "agent_config": {
    "sandbox_type": "exec",
    "codex_tools": "lean"
  }
}
```

When updating an existing flow through the API, preserve its other
`agent_config` fields; this object replaces the stored configuration.

`lean` disables Codex web search, subagents, goals, image viewing, sleep,
interactive user input and the plan tool. It preserves the flow's shell policy
and MCP allow-list. It does not disable MCP tools such as `ask_user` or
`run_flow`. This profile is verified for hosted Codex **0.153.4**; selecting it
with another `codex_cli_version` is rejected until that version is supported.
The configuration also applies to resumed sessions and recovery attempts.
It does not configure Codex sessions launched by a private runner.

Codex still includes three MCP resource helpers whenever MCP is attached.
Some models also keep `apply_patch` and defer MCP definitions behind
`tool_search`. These have no independent off switch in this CLI version.
Flows with no MCP tools or servers do not attach MCP at all. A native structured
result is an output contract and adds no tool definition. `lean` never enables
the shell on a flow whose `sandbox_type` disables it.

Under `lean`, Preloop omits its additional `get_approval_status` helper when
the flow has no possible approval path. It retains it for existing approval
results, human-checkpoint tools, applicable tool or sensitive-data policies,
and external tools whose owner or grant policies may require approval.
Incomplete policy metadata retains the helper. The `default` profile continues
to include it whenever the MCP allow-list is nonempty. This changes discovery
only; approval enforcement and replay authorization remain in force.

Canary a clone before changing a working reviewer: verify repository inspection,
review quality, publication, structured results, and approval park/resume/replay.
Repository instructions may need tools that `lean` removes. Revert to `default`
to restore those tools. Smaller definitions recover context space on every
request; monetary savings depend on cached-input pricing and actual cache hits.
They do not make the unchanged Pull Request Reviewer prompt fit an 8K context.

#### Configure AI Model

Each flow needs an AI model (LLM) to power the agent.

**If you have no models configured:**

1. Under **AI model**, click **Add AI model**
2. Fill in:
   - **Name:** Descriptive name (e.g., "GPT-5.4")
   - **Provider:** OpenAI, Anthropic, Google, Qwen, DeepSeek, or OpenAI-compatible
   - **Model:** Select from dropdown (filtered by agent compatibility)
   - **Credentials:** Configure the upstream provider credential or secret reference when the model needs direct provider access
   - **Gateway Routing:** Enable Preloop gateway routing when you want model traffic to flow through Preloop's OpenAI-compatible or Anthropic-compatible gateway
3. Click **Save**

**If you have existing models:**

- Select from the dropdown (filtered by agent type compatibility)
- Or click **Add AI model** to add another

**How model routing works:**

- **Gateway-enabled models** send model traffic through Preloop so budget checks, attribution, runtime-session telemetry, and captured gateway events stay centralized
- **Direct-provider models** can still be used when a gateway path is unavailable or not yet supported for that agent/provider combination
- **Secret-backed credentials** let Preloop keep provider secrets behind the model record instead of embedding them directly into flow definitions

**What the agent receives at runtime:**

- The resolved prompt and tool allowlist
- The selected model identity and agent-specific configuration
- Either direct provider access details or Preloop gateway settings such as a managed base URL, model alias, and short-lived bearer token

The model dropdown filters to providers the selected agent supports.

After the flow runs, you can inspect model traffic in execution-scoped gateway events, account usage summaries, runtime session views, and per-model observability screens.

#### Write the Prompt Template

The prompt tells the agent what to do. It supports template variables from the trigger event.

**Template Variables:**

Access trigger event data using `{{trigger_event.*}}` syntax:

```
{{trigger_event.payload.object_attributes.title}}
{{trigger_event.payload.user.username}}
{{trigger_event.payload.labels}}
{{trigger_event.payload.any_field.nested_field}}
```

**Example Prompts:**

**Auto-triage GitHub Issues:**
```
A new GitHub issue was created:

Title: {{trigger_event.payload.issue.title}}
Body: {{trigger_event.payload.issue.body}}
Author: {{trigger_event.payload.issue.user.login}}
Repository: {{trigger_event.payload.repository.full_name}}

Your task:
1. Analyze the issue content
2. Determine if it's a bug, feature request, or question
3. Add appropriate label using the update_issue tool
4. If it's a bug and mentions "crash" or "error", also add the "urgent" label
5. Use the add_comment tool to acknowledge receipt and estimated triage time
```

**Deploy on PR Merge:**
```
A pull request was merged to main branch:

PR Title: {{trigger_event.payload.pull_request.title}}
PR Number: #{{trigger_event.payload.pull_request.number}}
Author: {{trigger_event.payload.pull_request.user.login}}
Repository: {{trigger_event.payload.repository.full_name}}

Your task:
1. Use the deploy_to_staging tool to deploy this branch to staging environment
2. Run the smoke_tests tool to verify the deployment
3. If tests pass, post a success comment on the PR with the staging URL
4. If tests fail, post a failure comment with logs and rollback the deployment
```

**Process Payment (Webhook):**
```
A payment was received:

Customer ID: {{trigger_event.payload.customer_id}}
Amount: ${{trigger_event.payload.amount}}
Contract ID: {{trigger_event.payload.contract_id}}
Payment Method: {{trigger_event.payload.payment_method}}

Your task:
1. Use the pay tool to process the payment to the contractor
2. The pay tool has a rule that sends amounts above $1,000 to the CFO approval route
3. After payment completes, update the contract status using update_contract tool
4. Send confirmation email to the customer
```

**Prompt Best Practices:**
- Be specific about what tools to use
- Include all relevant context from trigger event
- Specify success/failure handling
- Mention approval routes if relevant
- Keep it concise but complete

---

### Tool Selection

Select which MCP tools the agent can use during execution. Use **Search allowed tools** to filter the list. See [Built-in tools](../tools/builtin.md) and [External MCP servers](../tools/external-mcp.md).

**Tool Categories:**

1. **Built-in Tools** (Preloop MCP server)
   - `get_issue`, `create_issue`, `update_issue`, `search` (available when a tracker is connected)
   - `add_comment`, `update_comment`
   - `get_pull_request`, `create_pull_request`, `update_pull_request`
   - `estimate_compliance`, `improve_compliance`
   - `request_approval`, `get_approval_status` (manual approval requests)
   - `ask_user` (ask a human a question mid-execution)

2. **External MCP Tools**
   - Tools from your added MCP servers
   - Payment, deployment, database, cloud provider tools
   - Custom tools from your own MCP servers

**Selection:**
- **By default:** No tools are selected
- **Customize:** Check/uncheck specific tools
- **Disabled tools:** Cannot be selected (shown grayed out)

**Security Note:**
- Only selected tools are available to the agent
- Agent cannot use tools outside this list
- Approval rules still apply to prelooped tools

**Best Practice:**
- Select only tools needed for this flow
- Reduces attack surface
- Prevents accidental misuse
- Clearer agent context

---

### Git Workspace Cloning (Optional)

Automatically clone repositories before the agent starts.

**When to use:**

- Flow needs to read/modify code
- Agent will create commits
- Multi-repository operations

**Configuration:**

Open **Advanced Git workspace** in the flow form.

**1. Enable git workspace cloning**
- Check **Enable git workspace cloning**

With the toggle off, the agent runs without a checkout: the trigger repository
is not cloned. A flow created through the API that turns cloning off but still
lists `repositories` keeps cloning those entries, and the run log says so;
remove the list or turn cloning on to make the intent explicit.

**2. Git author**
```yaml
Git author name: Preloop
Git author email: git@preloop.ai
```
Used for git commits made by the agent. These are the defaults.

**3. Branch Configuration**
```yaml
Source branch (optional):   # blank follows the trigger's branch
```

The branch the agent creates for its commits is auto-generated. To name it,
set `git_clone_config.target_branch` through the API; the form has no field
for it.

**Source branch** is optional, and blank is usually right. Blank means "use
the branch from the trigger payload": for a pull or merge request, its source
branch. When the trigger names no branch (an issue, a comment, a schedule),
the run uses the repository's default branch: the one the code host reports
for the synced project or in the event, otherwise whatever the remote's HEAD
points to. A repository whose default branch is `master` or `develop` works
without configuration. A flow created through the API with `source_branch`
omitted behaves the same way. A value pins every run to that branch, whatever
branch the trigger names. If a clone fails, the run log names the branch it
tried and the repository's default branch. Pin a branch only for flows that always work on the same branch, such
as a scheduled sweep of `main`. A pull request reviewer must leave it blank, or
every review starts from the pinned branch instead of the change under review;
the form warns when a reviewer flow pins a branch.

**4. Pull Request / Merge Request**
- Check **Create a pull or merge request on commit**
- The title and description are optional and set through the API
  (`git_clone_config.pull_request_title` and `pull_request_description`)

**5. Repositories**

In both **Create flow** and **Edit flow**, expand **Advanced Git workspace**,
enable workspace cloning, then select **Add** under **Repositories** for each checkout.
You can edit or remove entries independently. Saving and reopening the flow keeps
the full list. Saving with cloning disabled clears the explicit repository list
so the executors do not clone it. Re-enabling before saving keeps the entries in
the open form. Jira repository bindings and other Git settings are preserved.

The first entry is marked **Default** and supplies the agent's starting working
directory. Select **Make default** on another entry to move it first. Each entry
needs a distinct clone path; for example, `/workspace/backend` and
`/workspace/frontend` make both repositories available in the same execution.

With cloning enabled and no explicit repositories, cloning falls back to the
trigger project or [Jira repository bindings](jira-repository-binding.md). Explicit entries take
precedence over those bindings; adding or removing entries preserves the saved
bindings.

**Per Repository:**
- **Tracker:** Select a GitHub, GitLab, or Bitbucket tracker
- **Project (optional):** Select a repository project from that tracker
- **Repository URL (optional):** Leave empty to use the selected project or the trigger project
- **Clone path:** Where to clone (for example `/workspace`). Absolute, or relative to `/workspace/`
- **Branch (optional):** Pin this repository to a branch. Blank uses the flow
  source branch, or the trigger's branch when that is blank too

**Example 1: Single Repo (from trigger)**
```yaml
Repository 1:
  Tracker: GitHub
  Repository URL: [empty - auto-detect from trigger]
  Clone Path: /workspace
  Branch: [empty - use default]
```

**Example 2: Multi-Repo**
```yaml
Repository 1:
  Tracker: GitHub
  Repository URL: https://github.com/acme/backend
  Clone Path: /workspace/backend
  Branch: main

Repository 2:
  Tracker: GitHub
  Repository URL: https://github.com/acme/frontend
  Clone Path: /workspace/frontend
  Branch: main
```

**How It Works:**

1. Flow triggers
2. Preloop clones repositories
3. Agent starts with repos available
4. Agent can read/modify files
5. If Create PR enabled, commits are pushed and PR created automatically

Use repository cloning and PR creation when the flow needs to inspect or modify source code during execution.

#### Submodules

Hosted runs check out submodules after the clone and before setup commands and
the agent. There is nothing to turn on. Each submodule is checked out at the
commit the parent repository records, including nested ones, up to three levels.

`.gitmodules` is part of the change being worked on, so Preloop does not trust
it. A submodule is fetched only when its repository is one of these:

- a repository in the flow's own list
- for a flow that lists no repository and clones the one that triggered it,
  an active project of your account on the same tracker

Preloop then uses the URL and credential it already has for that repository,
so `https://`, `ssh://`, `git@host:path` and relative URLs (`../library.git`)
all work. Any other repository is left out, public ones included: fetching one
would let a pull request make the run contact an address of its author's
choice. For a change that comes from a fork, only repositories that the run
already clones are used. [Read-only reviews](restricted-ci.md#submodules-in-a-read-only-review)
have a stricter rule.

A submodule that is not fetched leaves an empty directory and never fails the
run. The run log has one line for each:

```text
Submodule "libs/codec": checked out 1f0c9e7a2b44 from github.com/acme/codec; the base commit 90ab12cd34ef is available there too.
Submodule "libs/fonts": NOT fetched: this run may not use github.com/example/fonts. To fetch it, add the repository to the flow's repositories. ...
```

When a pull request moves a submodule, nested ones included, its previous
commit is fetched as well, so `git -C libs/codec diff <old> <new>` shows the change.

Limits: 20 submodules, 512 MiB each and 1 GiB together, two minutes per fetch
and five minutes in total. Each is fetched without history; run
`git fetch --unshallow` in a setup command if you need it. Git LFS files stay
pointers. To fetch a public submodule that is not in the list, use a setup
command such as `git submodule update --init --depth 1 -- libs/fonts`. That
command uses the URL in the change and the run's git credential, so use it
only where you trust everyone who can open a pull request.

Persistent agents and private runners that use a host profile do not check out
submodules. A flow started from an issue tracker through a repository binding
may use only the bound repository, so its other submodules stay empty. To fetch
them, list the bound repository and the submodule repositories in the flow's
repositories instead.

---

### Custom Commands (Admin Only)

Custom initialization commands run inside the container before the agent starts (for example, `pip install -r requirements.txt` or a setup script). They execute sequentially, and any failure stops the execution.

Commands run with full container privileges, so they are restricted: administrators configure them, and the flow details page shows them read-only. The create form has no custom-commands editor.

---

## Saving and Testing

### Save the Flow

1. Review all configuration
2. Click **Create flow** (or **Save changes** if editing)

New blank flows start **Enabled** and trigger on matching events immediately. Preset copies start **Disabled**: configure their tracker and project scope, save, then explicitly enable them from Flows. Built-in presets remain disabled templates. Use **Pause** on the flow details page if you want to stop it from triggering, and **Resume** to turn it back on.

### Changing a flow safely through the API

Every flow has a configuration revision. It starts at 1 and goes up by one
each time the flow's configuration changes: prompt, model, harness, triggers,
clone settings, webhook settings, result schema, custom commands, enable or
disable, a preset update being applied, and so on. Runs, run counters and
the "a preset update is available" notice do not change it. A write that
sends the values already stored does not change it either.

`GET /api/v1/flows/{flow_id}` returns the revision as `revision` and as the
`ETag` response header, which is the revision in quotes (`"7"`). To change a
flow without overwriting someone else's change:

1. Read the flow and keep its `ETag`.
2. Send the change with that value in `If-Match`:

    ```http
    PUT /api/v1/flows/{flow_id}
    If-Match: "7"
    Content-Type: application/json

    {"prompt_template": "Review only the changed files"}
    ```

3. On `200` the change is saved and the response's `ETag` is the new
   revision (`"8"`). Use it for your next change.
4. On `412 Precondition Failed` nothing was saved: another editor (a person
   in the console or another API client) changed the flow after you read it.
   The body names the current revision and the `ETag` header carries it:

    ```json
    {"detail": {"code": "flow_revision_mismatch",
                "message": "The flow changed since it was read. ...",
                "current_revision": 8}}
    ```

    Read the flow again, decide whether your change still applies to what is
    there now, and send it again with the new `ETag`.

The check and the write happen together under a lock on the flow, so of two
clients that send the same `If-Match` at the same moment exactly one
succeeds. `If-Match: *` only requires that the flow exists. A malformed
`If-Match` is refused with `400`. Without `If-Match` a write is applied
unconditionally, as before, and the response still carries the new `ETag`.

What a `PUT` replaces and what it merges: top-level fields you send replace
the stored value and fields you leave out are kept. A nested object you send
(`agent_config`, `git_clone_config`, `webhook_config`, `result_schema`,
`custom_commands`, `schedule_config`, `notifications`) replaces the stored
object whole, so read it, change it and send all of it. Two exceptions: an
omitted webhook secret is kept, and `max_budget`, `max_iterations` and
`max_total_tokens` sent without an `agent_config` are merged into the stored one. Because a nested
object is replaced whole, a read-modify-write of one is exactly where
`If-Match` matters.

The same `If-Match` is accepted by the other flow write actions:
`POST /api/v1/flows/{flow_id}/webhook-secret/rotate`,
`POST /api/v1/flows/{flow_id}/apply-preset`,
`POST /api/v1/flows/{flow_id}/apply-preset-update`,
`POST /api/v1/flows/{flow_id}/dismiss-preset-update` (which does not change
the revision) and `PUT /api/v1/ci-identities/shared-flows/{flow_id}`.

To run only the configuration you reviewed, send `If-Match` on
`POST /api/v1/flows/{flow_id}/trigger` as well. If the flow has changed the
trigger is refused with `412` and no execution is created. Every execution
records the revision it was created with as `flow_revision`.

The console uses the same check: if you save a flow that someone changed
after you opened it, nothing is saved, your edits stay in the form, and you
can reload the latest version.

### Run now

Start a run by hand before real events trigger it. The run is a real one and spends like any other:

1. Click **Run now**
2. If the prompt has `{{trigger_event.*}}` variables, the **Values for the trigger event** dialog opens
3. Fill in values for each variable:
   ```
   trigger_event.payload.recipient: test@example.com
   trigger_event.payload.amount: 150
   trigger_event.payload.contract_id: TEST-001
   ```
4. Click **Run now**
5. You'll be redirected to the execution page to watch it run

---

## Flow Execution

### Monitoring Executions

Each time a flow triggers, an **execution** is created.

**View Executions:**
1. Go to flow details page
2. Scroll to **Recent executions**
3. Or go to `/console/flows/executions` for the runs of all flows (see [View executions](flow-execution.md#view-executions))

**Execution States:**
- `PENDING` - Queued, not started yet
- `INITIALIZING` - Preparing the execution environment
- `STARTING` - Container starting up
- `RUNNING` - Currently executing (stays RUNNING while a tool call waits on approval)
- `SUCCEEDED` - Completed successfully
- `FAILED` - Execution failed (see logs for details)
- `STOPPED` - Stopped by a user
- `SKIPPED` - A [pre-check](flow-triggers.md#pre-check-skip-a-tick-when-there-is-nothing-to-do) found nothing to do, so the agent never started.
  Consecutive skips fold into one row with a count. The executions list hides
  them until you turn off **Hide skipped**

See [Execution States](flow-execution.md#execution-states) for details.

### Viewing Execution Details

Click an execution to see:

1. **Overview**
   - Status, start time, duration
   - Trigger event details
   - Agent output

2. **Agent Logs**
   - Real-time streaming logs
   - Tool calls made by agent
   - Approval requests (if any)
   - Errors and warnings

3. **Tool Calls**
   - List of all tools called
   - Arguments passed
   - Results returned
   - Approval status

4. **Approval Requests**
   - If agent called prelooped tools
   - Shows approval status
   - Links to approval details

Execution pages update in real-time via WebSocket. See [Flow Execution](flow-execution.md) for retrying executions, gateway-event inspection, and debugging.

---

## Common Flow Patterns

### Pattern 1: Auto-Triage Issues

**Trigger:** GitHub issue opened

**Prompt:**
```
Analyze this issue and apply appropriate labels:

Title: {{trigger_event.payload.issue.title}}
Body: {{trigger_event.payload.issue.body}}

Rules:
- Contains "bug", "error", "crash" → add "bug" label
- Contains "feature", "enhancement", "request" → add "feature" label
- Contains "question", "help", "how to" → add "question" label
- Contains "urgent", "critical", "blocker" → add "priority:high" label

Use the update_issue tool to add labels.
```

**Tools:** `update_issue`, `add_comment`

**Result:** Issues automatically labeled within seconds

---

### Pattern 2: Deploy on PR Merge

**Trigger:** GitHub pull request merged

**Filters:**
```yaml
merged: true
target_branch: main
```

**Prompt:**
```
Deploy the merged PR to staging:

PR: {{trigger_event.payload.pull_request.title}}
Branch: {{trigger_event.payload.pull_request.head.ref}}

Steps:
1. Use deploy_to_staging tool
2. Run smoke_tests tool
3. If tests pass, post success comment on PR
4. If tests fail, rollback and post failure comment
```

**Tools:** `deploy_to_staging`, `smoke_tests`, `rollback` (from your MCP servers), `add_comment`

**Git Workspace Cloning:** Enabled (to access code)

**Result:** Automatic deployment on every merge

---

### Pattern 3: Payment Processing with Approval

**Trigger:** Webhook

**Prompt:**
```
Process contract payment:

Amount: ${{trigger_event.payload.amount}}
Recipient: {{trigger_event.payload.recipient}}
Contract: {{trigger_event.payload.contract_id}}

Use the pay tool (requires CFO approval for amounts > $1000).
After payment, update contract status.
```

**Tools:** `pay` (prelooped with amount > 1000 condition), `update_contract`

**Result:** Automated payments with approval for large amounts

---
