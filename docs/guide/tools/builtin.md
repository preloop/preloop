# Built-in Tools

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Call Preloop's built-in MCP tools from any connected agent, and gate them with access rules and approval routes. This page is the argument reference for every built-in tool.

---

## Overview

Preloop provides two categories of built-in tools:

1. **Always-Available Tools**: `request_approval`, `ask_user`, and `get_approval_status` work immediately
2. **Tracker-Dependent Tools**: issue, comment, and pull-request tools appear only when a tracker (GitHub, GitLab, or Jira) is connected; the pull-request and comment-editing tools additionally require a GitHub or GitLab tracker

All built-in tools return **strings**. Tracker tools return the result serialized as JSON; the "Returns" blocks below are illustrative examples of that JSON, not a separate schema.

All built-in tools can be protected by the Safety Layer with access rules and approval routes.

### Access Rules & Tool Configuration

Each tool supports multiple **access rules** with fine-grained control:

- **Actions**: `allow`, `deny`, or `require_approval` decides whether a tool call proceeds, is blocked, or needs human approval
- **CEL conditions**: Match rule application to specific argument values (e.g. production vs staging, high-value transactions)
- **Priority ordering**: Rules are evaluated in priority order (lowest priority value first); the first matching rule applies

See [CEL Expressions](../approvals/cel-expressions.md) for condition syntax and examples.

---

## Always-Available Tools

These tools work immediately without any setup.

### `request_approval`

Request approval for any action with custom context.

**Purpose:** Let agents explicitly request approval before risky operations

**Arguments:**

- `operation` (string, required) - Description of the operation requiring approval
- `context` (string, required) - Additional context about the situation
- `reasoning` (string, required) - Explanation of why this operation is needed
- `caller` (string, optional) - Name of the agent or flow requesting approval (auto-populated if not specified)
- `approval_route` (string, optional) - Name of the approval route to use (defaults to the account default)

**Returns:** a string describing the decision, e.g. `Approval granted for operation: ...` on approval, or `Approval denied: ...` with the reason.

**Example:**

```python
result = request_approval(
    operation="Deploy version 2.3.0 to production",
    context="Changes: new API endpoints, fix for bug #123",
    reasoning="Release window closes at 18:00 UTC",
)

if result.startswith("Approval granted"):
    deploy(version="2.3.0", env="production")
```

**When to use:**

- Agent needs to decide when to request approval
- Want to provide rich context about WHY approval is needed
- Multi-step workflows where timing matters

**Difference from policy-gated tools:**

- Policy-gated tools: Automatic interception
- `request_approval`: Explicit agent decision

See [MCP Tool Integration](../../architecture/mcp.md) for details.

---

### `ask_user`

Ask the human a question and wait for their answer, with multiple-choice
options, a free-text reply, or both. Where `request_approval` is a yes/no gate,
`ask_user` returns the human's actual answer so the agent can act on it.

**Purpose:** Let an agent pause and ask the operator to choose between options
or provide input, routed to the same human approval surfaces (mobile, watch,
Slack, email, console).

**Arguments:**

- `question` (string, required): the question to ask
- `options` (string[], optional): answer options to offer as tappable buttons
- `allow_free_text` (boolean, optional, default `true`): let the user type a
  free-text answer
- `context` (string, optional): extra context shown to the human
- `approval_route` (string, optional): name of the approval route to
  route the question to (defaults to the account default)

**Returns:** a string containing the user's answer, e.g. `User answered:
production`, or `No answer provided.` if the human declined to answer. If
somebody dismissed the question instead, the text says that it was closed
without a decision, that this is not an approval, and not to ask again.

**Decline to answer** is an answer: the agent receives it. When the route names
several approvers, it is recorded as that person's decline vote: the question
leaves their inbox and approvals queue, and stays open for the other approvers
until the route's quorum resolves it. **Dismiss** closes the question for
everyone without an answer, and starts or resumes nothing. See
[Dismiss a request without deciding it](../approvals/async-approvals.md#dismiss-a-request-without-deciding-it).

**Example:**

```python
answer = ask_user(
    question="Which environment should I deploy to?",
    options=["staging", "production"],
    allow_free_text=False,
)
# answer -> "User answered: staging"
```

The operator sees the question with one button per option (plus a text field
when `allow_free_text` is true) in the mobile and watch apps; the chosen option
or typed text is returned to the agent. Answers flow through the same audit
trail as approvals.

**The question outlives the wait:** for a caller that is not a flow run, how
long the call waits and how long the question stays open are separate. When the
wait ends before anybody answered, the tool returns that the question is still
open instead of an expiry:

```json
{
  "status": "question_open",
  "request_id": "0a6f6a36-0000-4000-8000-000000000002",
  "open_until": "2030-01-08T12:00:00Z",
  "message": "Nobody has answered yet. The question is still open ..."
}
```

- The question stays answerable for 7 days and then expires.
- The agent should not ask again or guess. When a person answers, the answer
  is delivered to the session that asked, or to the session that continues its
  work. See [What a decision does next](../approvals/async-approvals.md#what-a-decision-does-next).
  The agent can also read it with `get_approval_status(request_id)`.
- The same question from the same agent while one is open does not add a second
  item. The open question is updated: the repeat is counted, the new call
  waits on it, and its 7 days start again.
- With a `default_option`, and when a person allowed it for the route or the
  account, the question ends with `timeout_seconds` instead of after 7 days: the
  default is applied and the result says that nobody answered. See
  [Questions with a default answer](../approvals/timeout-decisions.md#questions-with-a-default-answer).
- A caller that disconnects while it waits no longer loses the answer. The
  question stays open and its answer is delivered the same way.
- The tool's arguments are unchanged. A flow run keeps its own rules: it parks
  on the question and resumes with the answer. A question on a route that
  decides by itself at the timeout also keeps that deadline.

**When to use:**

- The agent needs a decision *between options*, not just allow/deny
- The agent needs a value from the human (a name, an id, a short instruction)

**Human items (opt-in per account):** when an administrator sets
`human_items_enabled` in the account settings, `ask_user` also takes:

- `kind`: `decide` (default), `act` (the person has to do something) or
  `provide` (the person has to supply information)
- `urgency`: `now`, `today` or `whenever`. What people see as `now` is derived
  from whether the agent is actually waiting, not from this field
- `due`: ISO 8601 date-time the answer is needed by
- `apply_default_at_due` with `default_option` (decide only, `due` at least 24
  hours out): apply the default at the due date, not at the end of the call's
  window, unless a person switched auto-defaults off for the account
- `blocks` and `source`: what the answer unblocks and where the question
  came from
- `continuation`: `{mode, brief}`. `waiting` (default) blocks for the answer as
  before; `resume` files the question and returns at once, and the answer
  together with the brief (at most 1,500 characters) reaches a later session of
  the same user in the same repository; `record` only records the answer.
  `resume` and `record` need `blocks` or a brief

A person answers an `act` item with Done or Skip, and a `provide` item with
the value (it cannot be answered without one). A skipped item is not a declined
approval: the agent is told "The person skipped this", with the person's note
if they left one.

A question filed by the CLI's terminal bridge passes the same sensitive-data
rules and access rules as an `ask_user` call over MCP. A call a rule denies is
not filed.

Accounts without the flag see the tool exactly as described above.

---

### `get_approval_status`

Check the status of a pending approval request. Used with [async approvals](../approvals/async-approvals.md): when a gated tool returns a `pending_approval` response, poll this tool until the request resolves.

**Arguments:**

- `request_id` (string, required) - ID of the approval request to check

**Returns:** a JSON string with the request status (`approved`, `declined`, `expired`, or still pending), an event log of notifications, votes, and escalations, and the final tool result once approved.

**Example:**

```python
status = get_approval_status(request_id="req_abc123")
# Poll periodically (e.g. every 15 seconds) until resolved
```

---

## Tracker-Dependent Tools

These tools only appear when you've connected at least one tracker (GitHub, GitLab, or Jira).

### Why Tracker-Dependent?

Built-in issue tools operate on tracker data:

- No tracker = No issues to query
- Connect GitHub → tools work with GitHub issues
- Connect Jira → tools work with Jira tickets

The pull-request tools (`get_pull_request`, `update_pull_request`, `create_pull_request`) and `update_comment` require a **GitHub or GitLab** tracker specifically.

Connect GitHub, GitLab, or Jira from the console before using tracker-dependent built-in tools.

---

## Issue Management Tools

### Issue references

Tools that take an issue (`get_issue`, `update_issue`, `add_comment`,
`estimate_compliance`, `improve_compliance`) accept any of these forms:

| Form | Example |
| --- | --- |
| GitLab key | `group/subgroup/project#12` |
| GitLab issue URL | `https://gitlab.example.com/group/project/-/issues/12` |
| GitLab work item URL (GitLab 18.10 and later) | `https://gitlab.example.com/group/project/-/work_items/12` |
| GitHub key or URL | `owner/repo#12`, `https://github.com/owner/repo/issues/12` |
| Jira key or URL | `PROJ-12`, `https://jira.example.com/browse/PROJ-12` |
| Bare number | `12` or `#12` (also the integer `12`) |
| Preloop issue ID | the issue's UUID |

Both GitLab URL forms name the same issue; query strings and `#note_...`
fragments are ignored. A bare number matches the issue number exactly (`12`
never matches `#112`); when it matches issues in more than one project the
tool returns an error listing the candidate keys, so pass one of them.

When an issue is missing locally, `get_issue`, `update_issue`, and issue
comments fetch it from GitHub, GitLab, Jira or Azure Boards and store it using
the normal sync path. Use a full project key or issue URL; the project must
already be synced in your account. Azure Boards accepts `acme/My Project#12`
and `https://dev.azure.com/acme/My%20Project/_workitems/edit/12`.

Bare numbers, partial or ambiguous keys, and compliance batches remain
database-only. A missing project is never imported automatically. Tracker
lookups have a timeout: authentication, rate-limit and connection failures
report an upstream error rather than claiming the issue does not exist.
Pull requests use `get_pull_request`. GitLab epics, objectives and key results
are not issues. For GitLab comments, `group/project#12` targets only issue 12.
Use `group/project!12` or an MR URL for merge request 12. If the requested
resource is unavailable, the comment fails without trying the other resource.

For GitLab issue URLs, `get_issue`, `update_issue`, and `add_comment` check
the host, project path and issue number against the synced issue. This also
applies to legacy `/group/project/issues/12` URLs and percent-encoded paths
such as `/group/project/%2D/work_items/12`.

### `get_issue`

Fetch full details for a single issue.

**Arguments:**

- `issue` (string, required) - Issue reference in any [accepted form](#issue-references) (e.g., "PROJ-123", "group/project#12", "https://gitlab.example.com/group/project/-/work_items/12")

**Returns (illustrative):**

```json
{
  "id": "PROJ-123",
  "title": "Fix login bug",
  "description": "Users unable to login...",
  "status": "in_progress",
  "priority": "high",
  "assignee": "alice@acme.com",
  "labels": ["bug", "security"]
}
```

**Example:**

```python
issue = get_issue(issue="PROJ-123")
```

**When to preloop:**

- ⚪ Usually NOT needed (read-only operation)
- ✅ Preloop if reading sensitive/confidential issues

---

### `create_issue`

Create a new issue in a connected tracker.

**Arguments:**

- `project` (string, required) - Project/repo to create the issue in
- `title` (string, required) - Issue title
- `description` (string, required) - Detailed description
- `labels` (string[], optional) - Labels/tags
- `assignee` (string, optional) - Assign to user
- `priority` (string, optional) - Priority level
- `status` (string, optional) - Initial status

**Returns (illustrative):**

```json
{
  "id": "PROJ-124",
  "url": "https://github.com/acme/repo/issues/124"
}
```

**Example:**

```python
issue = create_issue(
    project="acme/repo",
    title="Add user authentication",
    description="Implement OAuth2 authentication",
    priority="high",
    labels=["feature", "security"],
    assignee="bob@acme.com"
)
```

**When to preloop:**

- ✅ **Always** - Creating issues can spam your tracker
- ✅ Especially for bulk operations
- ✅ When AI agents create issues automatically

**Recommended policy:**

```yaml
approval_routes:
  - name: "tracker-writes"
    approvals_required: 1
    approver_users: [team_lead]

tools:
  - name: create_issue
    source: builtin
    approval_route: "tracker-writes"
    conditions:
      - expression: "true"
        action: require_approval
        condition_type: cel
        description: "All issue creation needs approval"
```

---

### `update_issue`

Modify an existing issue.

**Arguments:**

- `issue` (string, required) - Issue to update, in any [accepted form](#issue-references)
- `title` (string, optional) - New title
- `description` (string, optional) - New description
- `status` (string, optional) - New status
- `priority` (string, optional) - New priority
- `assignee` (string, optional) - Reassign
- `labels` (string[], optional) - Update labels

**Example:**

```python
result = update_issue(
    issue="PROJ-123",
    status="closed",
    priority="low"
)
```

**When to preloop:**

- ✅ **High priority/critical issues** - Require approval for status changes
- ✅ **Bulk operations** - Updating many issues at once
- ⚪ Low priority issues - Usually safe without approval

**Recommended policies:**

**Conditional (only high priority):**

```yaml
tools:
  - name: update_issue
    source: builtin
    approval_route: "tracker-writes"
    conditions:
      - expression: 'args.priority == "critical" || args.priority == "high"'
        action: require_approval
        condition_type: cel
        description: "High-priority updates need approval"
```

**Status-based:**

```yaml
tools:
  - name: update_issue
    source: builtin
    approval_route: "tracker-writes"
    conditions:
      - expression: 'has(args.status) && args.status == "closed"'
        action: require_approval
        condition_type: cel
        description: "Closing issues needs approval"
```

---

### `search_issues`

Search issues and comments across connected trackers using similarity or fulltext search. Read-only.

> Compatibility note: The legacy name `search` is supported as a deprecated alias and will be removed in version 0.18.0. Existing access rules, approval rules, flow allow-lists, tool configurations, and `tool_enabled_overrides` written against `search` continue to match through the alias during the deprecation window. A tool configuration or override that disables either name disables both. A required justification on either name is required on both.

**Arguments:**

- `query` (string, required): Search query
- `project` (string, optional): Limit search to one project identifier or slug
- `limit` (number, optional): Max results (default: 10)

**Example:**

```python
results = search_issues(
    query="authentication bug",
    project="acme/repo",
    limit=10,
)
```

**When to preloop:**

- ⚪ Usually NOT needed (read-only)
- ✅ Preloop if searching sensitive or confidential data

---

## Comment Tools

### `add_comment`

Add a comment to an issue, pull request, or merge request. Supports inline code comments and thread replies.

**Arguments:**

- `target` (string, required) - Issue/PR/MR to comment on (URL, key, or ID)
- `comment` (string, required) - Comment text
- `path` (string, optional) - File path, for inline code comments
- `line` (number, optional) - Line number, for inline code comments
- `side` (string, optional) - Diff side for inline comments
- `in_reply_to` (string, optional) - Comment ID to reply to as a thread

**Example:**

```python
add_comment(
    target="acme/repo#42",
    comment="LGTM after the retry fix",
)
```

**When to preloop:**

- ✅ Comments are visible to your whole team and external collaborators: gate if agents comment autonomously

---

### `update_comment`

Update or resolve an existing comment on a pull request or merge request (GitHub/GitLab only).

**Arguments:**

- `target` (string, required) - PR/MR the comment belongs to
- `comment_id` (string, required) - Comment to update
- `body` (string, optional) - New comment text
- `resolved` (boolean, optional) - Resolve/unresolve the thread (review comments only)
- `thread_id` (string, optional) - Thread ID for resolution
- `comment_type` (string, optional) - `review_comment` (inline) or `issue_comment` (conversation); omit to auto-detect

**Example:**

```python
update_comment(
    target="acme/repo!17",
    comment_id="123456",
    resolved=True,
)
```

---

## Pull Request Tools

Available with a GitHub or GitLab tracker. Platform is auto-detected from the URL or project.

### Pull request references

`get_pull_request` and `update_pull_request` take a pull or merge request in
any of these forms. `add_comment` accepts the URL and `group/project!12`
forms for a merge request.

| Form | Example |
| --- | --- |
| GitLab merge request reference (any subgroup depth) | `group/subgroup/project!12` |
| Path reference | `group/project#12`, `owner/repo#12` |
| GitLab merge request URL | `https://gitlab.example.com/group/project/-/merge_requests/12` |
| GitHub pull request URL | `https://github.com/owner/repo/pull/12` |
| Bitbucket / Azure Repos URL | `.../workspace/repo/pull-requests/12`, `.../_git/repo/pullrequest/12` |
| Bare number | `12`, `!12`, `#12` (also the integer `12`) |

URL suffixes such as `/diffs`, `/files` and `#note_1` are ignored.
For GitLab merge requests, `add_comment` requires the configured tracker
host. `get_pull_request` and `update_pull_request` can resolve a project
through another host name. Paths match case-insensitively and can include
a relative URL root such as `https://example.com/gitlab/group/project/...`.

A bare number resolves against the project that triggered the flow run
(`!12` considers only GitLab projects).
Outside a flow run, or when the trigger names no project, pass `project`
(`group/project`). Without `project`, the number must belong to the only
pull-request project in tracker scope. If several projects are in scope, the
error lists `group/project!12` candidates to choose from.

Errors say what was looked up. A project path that matches no synced project
returns 404 with the accepted forms. The "outside this tracker's scope"
error appears only for a project that really is outside the tracker scope,
and it names that project.

### `get_pull_request`

Get details of a pull request (GitHub) or merge request (GitLab): metadata, comments, and file changes.

**Arguments:**

- `pull_request` (string or integer, required) - PR/MR in any [accepted form](#pull-request-references)
- `include_comments` (boolean, optional, default `true`) - Include comments
- `include_diff` (boolean, optional, default `true`) - Include file changes
- `project` (string, optional) - Project path a bare number belongs to

**When to preloop:**

- ⚪ Usually NOT needed (read-only)

---

### `create_pull_request`

Create a pull request (GitHub) or merge request (GitLab).

**Arguments:**

- `project` (string, required) - Project as slug (`owner/repo`), full path, or URL
- `title` (string, required) - PR title
- `source_branch` (string, required) - Branch with your changes
- `target_branch` (string, required) - Branch to merge into
- `description` (string, optional) - PR description
- `draft` (boolean, optional, default `false`) - Open as draft
- `assignees` (string[], optional) - Assignees
- `reviewers` (string[], optional) - Reviewers
- `labels` (string[], optional) - Labels
- `milestone` (string, optional) - Milestone
- `extra_options` (object, optional) - GitLab-specific options like `squash`, `remove_source_branch`

**When to preloop:**

- ✅ Opening PRs triggers CI and notifies reviewers: gate for autonomous agents

---

### `update_pull_request`

Update a pull request's metadata, submit a review, and/or manage reactions.

**Arguments:**

- `pull_request` (string or integer, required) - PR/MR in any [accepted form](#pull-request-references)
- `project` (string, optional) - Project path a bare number belongs to
- `title`, `description`, `state`, `labels`, `assignees`, `reviewers`, `draft` (optional) - Metadata updates (`state`: open/closed)
- `review_action` (string, optional) - `approve`, `request_changes`, or `comment`
- `reviewed_commit` (string, optional) - With `approve` on GitHub or GitLab: the commit you reviewed, `head_sha` from `get_pull_request`. If the pull request has newer commits, nothing is approved and the tool says so
- `review_body` (string, optional) - Review summary text
- `review_comments` (object[], optional) - Inline review comments
- `add_reaction` / `remove_reaction` (string, optional) - Emoji reaction names. Bitbucket and Azure DevOps pull requests ignore them

On GitHub every approval names one commit, and the result says which. Without
`reviewed_commit`, a flow run started by a pull request event uses the commit of
that event. Any other caller approves the newest commit.

**When to preloop:**

- ✅ **Always for `review_action: approve`**: an agent approving PRs is a merge gate bypass. See [Hold the verdict for a person](../flows/pull-request-review.md#hold-the-verdict-for-a-person)

**Recommended policy:**

```yaml
tools:
  - name: update_pull_request
    source: builtin
    approval_route: "pr-review-gate"
    conditions:
      - expression: 'has(args.review_action) && args.review_action == "approve"'
        action: require_approval
        condition_type: cel
        description: "Agent PR approvals need a human sign-off"
```

---

## Issue Intelligence Tools

### `estimate_compliance`

Check whether issues meet a compliance metric such as "Definition of Ready".

**Arguments:**

- `issues` (string[], required) - Issues to check, as URLs or issue keys
- `compliance_metric` (string, optional, default `"DoR"`) - Metric to evaluate against

**Example:**

```python
compliance = estimate_compliance(
    issues=["PROJ-123", "PROJ-124"],
    compliance_metric="DoR",
)
```

**When to preloop:**

- ⚪ Usually NOT needed (analysis only, no modifications)

**Use cases:**

- Automated issue quality checks
- Pre-sprint grooming
- Compliance reporting

---

### `improve_compliance`

Get AI-powered suggestions to improve issue compliance.

**Arguments:**

- `issues` (string[], required) - Issues to improve, as URLs or issue keys
- `compliance_metric` (string, optional, default `"DoR"`) - Metric to improve against

**Example:**

```python
improvements = improve_compliance(issues=["PROJ-123"])
```

**When to preloop:**

- ⚪ Returns suggestions only, it does not modify issues. Gate `update_issue` instead if agents apply the suggestions.

---

## Tool Availability Matrix

| Tool | Always Available | Requires Tracker | Read-Only | Should Preloop? |
|------|------------------|------------------|-----------|-----------------|
| `request_approval` | ✅ | ❌ | ❌ | ⚪ N/A |
| `ask_user` | ✅ | ❌ | ❌ | ⚪ N/A |
| `get_approval_status` | ✅ | ❌ | ✅ | ⚪ No |
| `get_issue` | ❌ | ✅ Any | ✅ | ⚪ Usually no |
| `create_issue` | ❌ | ✅ Any | ❌ | ✅ Yes |
| `update_issue` | ❌ | ✅ Any | ❌ | ✅ Conditionally |
| `search_issues` | ❌ | ✅ Any | ✅ | ⚪ Usually no |
| `estimate_compliance` | ❌ | ✅ Any | ✅ | ⚪ No |
| `improve_compliance` | ❌ | ✅ Any | ✅ | ⚪ No |
| `add_comment` | ❌ | ✅ Any | ❌ | ✅ Conditionally |
| `update_comment` | ❌ | ✅ GitHub/GitLab | ❌ | ✅ Conditionally |
| `get_pull_request` | ❌ | ✅ GitHub/GitLab | ✅ | ⚪ Usually no |
| `create_pull_request` | ❌ | ✅ GitHub/GitLab | ❌ | ✅ Yes |
| `update_pull_request` | ❌ | ✅ GitHub/GitLab | ❌ | ✅ Yes (reviews) |

---

## Prelooping Strategies

### Read-Only Tools (Low Risk)

**Tools:** `get_issue`, `search_issues`, `get_pull_request`, `estimate_compliance`, `improve_compliance`

**Strategy:** Usually don't preloop

- No side effects
- No data modification
- Fast and safe

**Exception:** Sensitive data

```yaml
tools:
  - name: get_issue
    source: builtin
    approval_route: "sensitive-reads"
    conditions:
      - expression: 'args.issue.startsWith("CONFIDENTIAL-")'
        action: require_approval
        condition_type: cel
        description: "Confidential issues need approval to read"
```

### Write Tools (Medium-High Risk)

**Tools:** `create_issue`, `update_issue`, `add_comment`, `update_comment`, `create_pull_request`, `update_pull_request`

**Strategy:** Preloop conditionally

```yaml
approval_routes:
  - name: "tracker-writes"
    approvals_required: 1
    approver_users: [team_lead]

tools:
  # Always require approval for issue creation
  - name: create_issue
    source: builtin
    approval_route: "tracker-writes"
    conditions:
      - expression: "true"
        action: require_approval
        condition_type: cel

  # Only for high-priority or status changes
  - name: update_issue
    source: builtin
    approval_route: "tracker-writes"
    conditions:
      - expression: 'args.priority == "critical" || args.priority == "high" || has(args.status)'
        action: require_approval
        condition_type: cel

  # Gate agent PR approvals
  - name: update_pull_request
    source: builtin
    approval_route: "tracker-writes"
    conditions:
      - expression: 'has(args.review_action) && args.review_action == "approve"'
        action: require_approval
        condition_type: cel
```

---

## Error Handling

### Common Errors

**Tool not available:**

```json
{
  "error": "Tool not found: create_issue",
  "code": -32601,
  "message": "No trackers connected. Connect GitHub, GitLab, or Jira to use this tool."
}
```

**Solution:** Connect a tracker under **Trackers > Add tracker**

**Invalid issue ID:**

```json
{
  "error": "Issue not found: INVALID-123",
  "code": -32000,
  "message": "Issue INVALID-123 does not exist in any connected tracker"
}
```

**Solution:** Verify issue ID format matches your tracker

**Permission denied:**

```json
{
  "error": "Permission denied",
  "code": -32002,
  "message": "User lacks permission to create issues in project PROJ"
}
```

**Solution:** Check tracker permissions or contact admin

---
