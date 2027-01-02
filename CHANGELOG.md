# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **A standing approval needs everyone.** On a route with several approvers,
  "for this session" and "always" apply only when each required approver chose
  them. Otherwise the call is approved once. Standing approvals that one person
  made on such a route ask again.
- **Approvals name a commit.** `update_pull_request` accepts `reviewed_commit`.
  On GitHub and GitLab an approval is refused when the pull request has newer
  commits. A flow run started by a GitHub pull request uses that commit.
- A rule that compares a number asks a person when the value cannot be read as
  one, and the request says why.
- A shared tool whose owner also asks for approval now keeps the approval route
  of the account that uses it.
- Result rules and sensitive data rules also cover the errors of a tool.
- Live updates follow **Members can view other people's sessions**.
- An agent that other people may start sessions on without asking can no longer
  use its owner's private servers.

### Fixed

- **The risk check no longer warns about Preloop's own hooks.** A hook whose
  whole command is one Preloop writes shows as **Preloop's own hook**. It uses
  no model and counts neither as a risk nor as not read. Old results for these
  hooks disappear after the update. Other results stay.
- **Only a whole command counts as Preloop's own.** A hook that added something
  to a Preloop command, such as `; curl …`, was reported as Preloop's own and
  approved without a decision. It now asks for a review like any other hook.
- An extension whose text a scan reads for the first time no longer asks for a
  review as changed. Updating the CLI could ask about every linked skill.
- **Your onboarded agents can use your private servers.** An agent you onboard
  while signed in now reaches servers set to **Only me** and private servers on
  your computer. For an agent onboarded earlier, open its page and choose **Only
  I use this agent**. The page says why when an agent cannot use them, and
  access previews give the same answer. See
  [Adding external MCP servers](docs/guide/tools/external-mcp.md).
- Extensions no longer shows a collector problem when only an unrelated app
  check was incomplete. It names each extension that could not be read, and
  explains a real collector failure.
- Tracker tools answer 400 for a comment, issue or pull request id that is not
  valid, before any request is sent.
- Deactivated members get no approval emails or push notifications.
- The model gateway answers 503 when it cannot read which tools are turned off.

## [1.1.0-rc.15] - 2027-01-01

### Added

- **Operators can keep the backend away from internal addresses.**
  `OUTBOUND_BLOCK_PRIVATE_TARGETS` (Helm `outbound.blockPrivateTargets`) covers
  every address that a member can choose: tool servers, model endpoints,
  trackers, identity providers, git remotes and webhooks. The check runs when
  the connection is made. `OUTBOUND_ALLOWED_CIDRS` names networks that stay
  reachable. Off by default; turn it on if people you do not know can sign up.
  See [Keep Preloop away from internal addresses](docs/operations/outbound-addresses.md).

- **Private MCP servers.** When you add a server URL or a REST API, choose
  **Only me** to keep it out of the team's list. Only you, and agents
  that sign in as you, can use it until you share it. Administrators see the name, host, owner and
  last use, and can remove it or turn private servers off for members. See
  [Adding external MCP servers](docs/guide/tools/external-mcp.md).
- **Risk check for the whole inventory.** Classic and the new console can check
  every installed skill, plugin and hook whose text was collected, also those
  that need no decision. The scanner now reads skills linked from
  `.agents/skills`. Update the CLI on each computer to collect them.
- **A webhook when an approval closes.** An agent that gives `wake_url` to
  `get_approval_status` gets one call with the request id and status after the decision, so
  it does not have to keep checking.
- `preloop runner mcp update NAME` changes a local MCP server in place, and
  `--ask-token` adds or replaces its token. A failed tool scan says why.
- **Linear tracker.** Connect Linear with a read-only key and choose teams and
  projects. Issues and their linked pull requests sync on a schedule. See
  [Linear tracker](docs/guide/linear-tracker.md).
- **Weekly velocity.** **Reports → Delivery → Velocity** compares issues, merges
  and CI of the last two complete weeks. Grouping by person is off until the
  account owner allows it. See
  [Weekly velocity](docs/guide/flows/delivery-report.md#weekly-velocity).
- **Exceptions in sensitive data rules.** Choose **All tools except** to cover
  every tool apart from chosen tools or servers. See
  [Sensitive data](docs/guide/sensitive-data.md).
- Common MCP servers show their logo in the server picker and in Tools. The
  images are bundled, so nothing loads from other sites.

### Changed

- After an MCP approval or decline, Preloop can prompt the idle Codex or
  Claude Code session that asked. A linked Slack or Mattermost button can
  also prompt or resume that session when the person has permission.
  Account and approval route settings can turn waking off.

- Classic and the new console show Markdown and multi-line prose in approval
  arguments. **Source** shows the original text. When the preview omits
  content, the source opens first with a warning. Links show their targets.
- Classic asks for a reason before denying. Enter sends it, and an optional
  reason can be empty. Inbox and Home keep one-click Deny beside **Reason…**.
- In the Inbox, Classic approvals list and request pages, use J, K, an arrow
  or a click to focus a request. A approves with Undo or opens Review. D opens
  the reason field. Automatic focus changes leave both letters inactive.
- OAuth clients that sign members in must use PKCE (`S256`). The server
  metadata says so. `preloop login` is unchanged.
- A console or mobile refresh token stops working once the one that replaced
  it is in use. Current sign-ins continue, also when two tabs refresh together
  or a reply is lost.
- Only a runner's owner or an account administrator can resume it or rotate its
  token. The audit log records when an administrator does. Without role checks
  every member counts as an administrator.
- A passkey-only account accepts single sign-on from itself or from a parent
  account, not from an unrelated one.
- A wrong OAuth client secret is refused. A client registered with a secret
  that sends none is logged for now and will be refused in a later release.
  Passkey challenges and MCP sign-in links work once.
- Approvals in direct messages show the message, body or code by default.
  Channels stay off. Change it in **Settings → Chat → Request text in chat
  approvals**. A saved choice is kept.
- An MCP call that needs approval waits up to 40 seconds for the answer before
  it tells the agent how to check later.

### Fixed

- Find, the delivery choices on Home, agent details and GitHub installation
  details no longer fail with a server error on a malformed id or a NUL
  character. They answer 404 or 422.
- The first scan of a computer no longer asks for a decision on everything it
  already had. Only new or changed items ask, unless a rule says otherwise.
  The Inbox, the inventory pages and device counts now agree.
- Record ids and timestamps are no longer read as phone or card numbers.
- A GitHub flow for opened pull requests starts only when one is opened.
- The CLI keeps backups of agent settings private when it restores them.
- A suspended account's keys, flows, runners and webhooks stop working.
- The classic Agents canvas now offers **Load more agents** beside the count.
  Loading another page keeps manually placed nodes in position (#3751).

## [1.1.0-rc.14] - 2026-12-31

### Added

- **Hosted flows check out git submodules.** After the clone, every submodule
  is checked out at the recorded commit, nested ones included, so a review can
  read a change that moves one. `.gitmodules` is not trusted: only repositories
  in the flow's list, or connected projects on the same tracker for a flow that
  clones what triggered it, are fetched, each with its own credential. A
  read-only review also requires that the base branch already uses the
  submodule. Others stay empty, and the run log says which, why and what to
  do. See [Submodules](docs/guide/flows/creating-flows.md#submodules).

- Sessions show who has control and which machine or runner the session uses.

- **An unanswered question can end with a default.** An agent can pass
  `default_option` to `ask_user`: the option it goes ahead with when nobody
  answers within `timeout_seconds`. The console, email, push and chat messages
  show it with the deadline, the history says "No answer, default applied", and
  a person can still give another answer for 7 days. It is off until a person
  allows it for the approval route or the account
  (`question_defaults_on_timeout`); a route that already approves on timeout
  allows it. Quorum, AI and external routes and answer forms still need a person.
  See [Questions with a default answer](docs/guide/approvals/timeout-decisions.md#questions-with-a-default-answer).

- **Choose which tools Code Mode can read.** Tool managers can select reads
  from Tools in either console. Account reads start off, including built-ins.
  Operator lists take precedence. Read scripts can make up to 80 calls in
  45 seconds, with up to four independent reads in flight. Saved read flows
  with old limits need a new review. See [Code Mode](docs/mcp-code-worker.md).

- **Tools > Note for agents** holds a short plain-text note that every MCP
  client gets when it connects to the account, for example which services hold
  meeting notes. It is sent as the MCP server `instructions` on the main, tool
  set and discovery endpoints. Discovery endpoints repeat it in the
  `search_tools` description for clients that ignore instructions. Editing needs
  permission to manage tools and is audited. Without a note nothing changes.
  Apply the `connection_note` migration.
  See [Write a note for agents](docs/guide/tools/external-mcp.md#write-a-note-for-agents).

- **Hide sensitive values in live calls from the console.** When a data type is
  redacted, the Sensitive data page and the data rule form of the new console
  now ask where: in records only, or in records and live calls. The second
  choice hides the value from the tool (inputs), the agent (results) and the
  model provider (prompts), and warns that a tool that needs the value will
  break. It writes `redact_upstream: true`, which used to need the policy file.
  Model replies are still hidden in records only. Hand-written rules are kept.
  See [Sensitive data](docs/guide/sensitive-data.md).

- **Correct a call, then approve it.** **Edit** beside Approve and Deny opens
  the arguments of a waiting call as fields. The changed call is checked against
  the tool's definition and against your rules again, then runs once in place of
  the original. A stricter approval route takes the request over, and with
  several approvers an edit starts the votes again. The agent is told which
  arguments a person changed. The request, the audit log and the
  `approval.decided` webhook keep both versions. It works for MCP calls and for
  the built-in tools of Claude Code, Codex CLI, Cursor, Devin CLI, OpenCode, Pi
  and Nanobot where their hooks can replace the input. Elsewhere the request
  says why it cannot be edited. Also in the API and as
  `preloop approvals approve --set name=value`. Apply the
  `approval_argument_edits` migration.
  See [Correct a call](docs/guide/approvals/correct-a-call.md).

- **Pinned dependency file checks** let account owners approve a separate
  paid comparison of a GitHub pull request patch with selected files at exact
  dependency commits. Dedicated hosted reviews retain their primary checkout
  and block publication when the comparison fails. Apply the
  `review_context_grant` migration before opting in with
  `PRELOOP_PINNED_REVIEW_CONTEXT=1`. The feature defaults off.
  See [configuration and limits](docs/architecture/shared-ci-review-flows.md#pinned-dependency-files-on-a-dedicated-hosted-review).

- **Tools > Add MCP server > REST API** adds an API that has no MCP server.
  Preloop reads an OpenAPI 3.x document from an address or a file, or takes
  operations entered by hand, and shows the method, host and path of each one.
  Nothing is published until an administrator selects it. Selected operations
  are ordinary tools for rules, approvals, tool sets, audit and per-member
  credentials. A read-only switch, on by default, refuses every method except
  GET and HEAD when a tool is called. Bearer tokens, API keys in a header or a
  query parameter, and basic authentication are stored encrypted and are sent
  only to the host of the base URL. Refreshing the document marks new, changed
  and removed operations and changes nothing for agents until they are
  reviewed. Policy files carry the operations, and the CLI has
  `preloop mcp-servers add-rest`, `operations` and `select-operations`.
  Private addresses are refused unless the operator lists their ranges in
  `REST_API_ALLOWED_CIDRS`.
- Inbox: a model can read new and changed skills, plugins, hooks, commands and
  subagents before you decide. It says which of them send data out, read
  secrets, run downloaded code, change agent settings, hide instructions or
  delete things, and quotes the line. These come first. What it read in full
  without finding a risk can be approved together with **Approve all**. The
  check only advises and says what it could not read. Nothing is sent until
  you start it: the first press names the model, the number of items and the
  estimated cost. **Settings > Account > Risk check of extensions** chooses the
  model and turns on checks of new changes. Apply the `ext_risk_check`
  migration.
- Preloop agent: publish an issue or a pull request to Preloop under your own
  GitHub name. When something you need is missing, the agent drafts a public
  issue in the conversation. You review the exact title and text, enter a short
  code on GitHub, and the issue is opened as you. A pull request takes two
  approvals: the first starts a run with a quoted cost ceiling, the second
  shows every changed file before anything is public. A missing fork or app
  installation is shown as a step with a link. Publishing is off until the
  operator sets `PRELOOP_AGENT_PUBLISH=true` and an account administrator
  turns on **Publish to Preloop as me**; until then an issue opens GitHub's
  own form as before. A pull request also needs a runner installed by the
  host. `PRELOOP_CONTRIBUTIONS_REPOSITORY` chooses the destination. The review
  asks for the GitHub name you publish under, and nothing is published unless
  GitHub confirms that account. Publishing under another account than last
  time is confirmed in the review. The code to enter is shown only in the tab
  that approved. Every changed file has to be opened before the second
  approval, and a change in line endings or the final line break is said in
  words. If GitHub opens something that cannot be confirmed as what you
  approved, the console links it with a warning. An operator can set
  `PRELOOP_CONTRIBUTIONS_READ_TOKEN`, a read-only token for public data, for
  the reads that follow a publication.
- A gateway model can be renamed without breaking what uses it. List its old
  names in `meta_data.gateway.previous_aliases`: requests, budgets, model
  access rules, price overrides and agent configurations that hold an old name
  keep working, usage before and after the rename is shown as one model, and
  only the current name is displayed. `preloop agents refresh` moves a
  configuration to the new name. See
  [renaming a model](docs/guide/providers/local-models.md#rename-a-gateway-model).
- **Spend > Built-in allowance** shows what is used of the allowance for
  built-in models, where it went by source, kind, flow, person, model and day,
  and how to continue with credit or your own model. Home, Spend, Models and the
  Inbox say when 50, 75, 90 and 100 percent is used. Servers without plan limits
  for built-in models show none of this.
- A flow run refused because the allowance is used says so on its run page, with
  the renewal date and how to continue, and is no longer reported as a problem
  of the model provider. Its flow sends one notice about it per month.
- The Preloop agent can read the public source of the version the server runs. It
  searches it when its catalogue and the documentation do not settle whether
  something exists, what a setting is called or why something behaves as it does,
  and names the file its answer rests on. The workspace downloads that exact
  commit from GitHub when the agent first looks, with the documentation and the
  Helm chart. Without a route to GitHub the agent says that it cannot read the
  source. It cannot change it and still takes what is switched on or set up from
  the server and the account.
- Move flow execution between Kubernetes clusters without a pause. A second
  kubeconfig (`agentExecution.next.kubeconfigKey`) and a list of account ids
  select which new runs start on the second cluster. The list is read at every
  launch. Runs in flight finish on the cluster where they started.
- A Codex subscription login that ended is restored in one step. The next Codex
  session or prompt says so and opens the sign-in once, or shows a code on a host
  without a browser. Plain `codex login` is enough: the next prompt sends the new
  login to Preloop, also in a session that was already open. **Settings >
  Subscriptions** and the Inbox item have **Sign in again**, which works from any
  device.
- One Inbox item and one notice say "Codex sign-in expired" with the number of
  waiting flows. Failures the expired login caused are counted there. A runner
  reports Codex as signed out meanwhile, so routed runs wait and then start.
- API: `POST /api/v1/account/subscriptions/logins/{id}/sign-in` and `/check`
  renew a Codex login with OpenAI's device code. Subscriptions carry `sign_in`
  and the credential marker carries `login_id` and `sign_in_required_since`.
- Describe executor rules in English and review sample decisions for JavaScript,
  SQL, PostHog discovery and Composio Slack batches before saving.

- Administrators can test saved rules for an upstream MCP executor as a
  specific caller and review detected requests before sending a script.

- Inbox: an approval can be taken back for five seconds, which count down beside
  Undo. It is sent only then, so nothing has run. Denials are sent at once, and approvals from phones,
  notifications, Slack, the command line, rules and timeouts are not held.
- MCP: a tool call that waits for approval says so in
  `_meta["preloop.dev/approval-outcomes"]` with `status: "pending"`, the request
  id and how to poll. The text of the result has not changed.
- Refused attempts are counted once a key or an agent is stopped. A paused
  agent's page says how many and when the last one was, API keys names deleted
  keys that something still tries, and the audit log gets one entry per stopped
  key. `GET /api/v1/auth/api-keys/deleted-in-use` lists those keys.
- `GET /api/v1/runtime-sessions/{id}/end-effect` says whether the agent has a
  key that keeps working after its session ends.
- Inbox: a decision continues the work (#3597). An open approval, question or
  worker question says what your decision will do: the session that asked reads
  it, the session that started a worker takes it as a prompt, the session that
  asked is resumed, a new session starts in the same directory, or the decision
  is kept and the item says for whom and until when. Approve and decline both
  continue, with or without a comment. Only Dismiss does not. A resume that
  fails is replaced once by a new session, and then the decision is kept.
- API: Inbox items and `GET /api/v1/approval-requests/{id}` carry the plan as
  `if_decided`. The approve, decline and decide routes and
  `POST /api/v1/console/inbox/workers/{spawn_id}/answer` take an optional
  `continue_with: {action, session_id}` and return a `continuation` receipt
  with the action, the session, the state (`sent`, `queued`, `started` or
  `failed`), the reason and what was tried first. `{"action": "hold"}` records
  the decision only. A choice the item does not list is refused with 422.
- A late approval of a native tool call allows that exact call once: the same
  tool and arguments, agent and session, within one hour. Changed arguments
  ask again. An emergency stop, a rule that now denies the call and a revoked
  agent win over it.
- A worker that an answer resumes or starts again gets a new record under the
  same parent and task and is told how to report on it. The parent session is
  told that the worker runs again.
- New console: Start ends with a box for the Preloop agent. Describe what you
  need in your own words and press Send; the answer opens in the panel. When
  every outcome is already chosen, the box comes first.
- The Preloop agent shows what it is doing from Send to the answer: starting the
  workspace, connecting tools, thinking, the tool it uses or writing, with the
  seconds it has taken. The answer appears while it is written.
- A reply of the Preloop agent can be stopped without ending the conversation. A
  message sent while it works waits in view and is sent when the reply finishes,
  and **New conversation** no longer needs **End** first. A question that was not
  answered says so and offers to ask again.
- The Preloop agent's workspace starts when you open its panel or select the box
  on Start, not on Send. An unused one stops after two minutes, makes no model
  request and is not a conversation. Operators can limit how many may wait with
  `AGENT_WARM_WORKSPACES_MAX` (default 2, 0 turns this off).
- MCP Code Mode accepts JavaScript expressions, statements and invoked
  functions. Both Code Mode and discovery suggest visible server names when
  a search uses an unknown server filter.
- MCP Code Mode runs scripts in a fresh sandbox in the standard Linux image.
  Operators can turn the runtime off or configure access to external tools
  and reviewed writes. Native MCP remains the default presentation.
  Owners can [save reviewed scripts](docs/mcp-code-worker.md) as versioned
  manual or scheduled flows when flow promotion is enabled.
- New console, Preloop agent: the agent can now read what your role lets you
  read, and ask for any change you are allowed to make. Text written by other
  people or outside systems is labelled as outside content, secrets are masked
  by value as well as by field name, and other people's session transcripts,
  raw logs, exports and credentials are never sent to it. A change waits for a
  review card that says whether you asked for it or the agent proposed it, and
  what the agent had read. A change that needs an address, a person, an amount
  or a credential you did not type opens as a form for you to fill in. Changes
  reserved for a person are listed with their form and stay refused. Deleting
  anything, deactivating a person and editing a flow beyond its name,
  description, schedule and on/off state are made in the console. What another
  person typed to an agent, a session or a run is not sent to it, nor are
  session titles, aliases, search matches and other people's notes.
- Preloop agent: a turn stops at 30 tool calls, 16 model requests and 3 review
  cards, and a person at 200 changes a day. The panel shows money spent apart
  from money reserved by requests in progress, labels amounts on your own
  model as an estimate, and says when a request was refused because of a
  reservation. A card can still be approved after the daily amount is used up.
- Preloop agent: each person starts with $1.00 a day on a built-in model
  until an account admin sets an amount. The account's own model gets no
  starting amount. `PRELOOP_AGENT_DIRECT_WRITES=true` lets a pause or resume the
  person named run without a card (off by default).
  `PRELOOP_AGENT_REQUEST_READING=off` turns off the model reading of the
  request.
- Preloop agent: it can take you to a page or form of the New console and fill
  in part of it. Filled values are marked "Filled by Preloop agent" until you
  change them. Secrets and server addresses stay empty, an invited address or a
  budget amount is filled only when you typed it, and nothing is saved until you
  save the form. Steps are shown one at a time and marked done from the server's
  own records. The conversation is still there after you connect GitHub and
  come back.
- Preloop agent: ask whether Preloop can do something and it answers with a card
  that says fully, partly or not found, what is missing in your setup and where
  to go next. The server writes the card after checking the shipped capability
  list, documentation and API operations.
- Preloop agent: when Preloop does not do what you need, it can draft a public
  issue. You review the exact title and text, secrets and private addresses are
  blocked, and names from your account stay out unless you allow each one. You
  then post it on GitHub yourself: Preloop opens GitHub's form and sends nothing.
  Open issue titles are read every six hours to find duplicates.
  `PRELOOP_AGENT_PUBLIC_ISSUES=false` turns that off, and with it the offer to
  draft an issue.
- Preloop agent: it opens with next steps for your account, such as the first
  rule for agents that have none or a limit for spend that has none, each with
  the page where you do it. A vague request such as "Pause a flow" gets the
  flows you can pause and a question, not a refusal. Proposing a missing feature
  is now something the conversation leads to after a check, not a button.
- Preloop agent: a form it sends you to opens with the choice already made. New
  flow opens on the preset, tracker and repository it names, Set up review on the
  repository, and a budget opens for editing with the limit and warning you typed.
  In a wide window the form opens beside the answer. You still press the final
  button.
- Every iOS alert says `mutable-content: 1`, so the app can hide the text of
  alerts for accounts the phone is not signed in to. Behind a push proxy, the
  proxy's own server has to run this version.
- The [Claude organization guide](https://docs.preloop.ai/guide/clients/claude-organization/)
  explains what Team and Enterprise owners can deliver in one block, which
  extensions Preloop checks and how to remove the setup from a device.
- Push notifications have one switch per kind: worker questions, worker failures,
  flow failures, budgets and delivery reports, next to the existing ones for
  approvals and replies. One more switch hides worker names and questions from
  the push text. The API stores all of them; existing choices are kept. Budget
  and flow failure pushes respect theirs from now on.
- The flow failure push opens the newest failed run. Budget pushes carry the
  budget's name, spend, limit and reset time, and every push names its account.
- New console: **Dismiss** closes an Inbox item without deciding it, on each row
  of the Inbox and Home, with `E`, or for a selection of any kinds. It never
  starts, resumes or prompts a session or a run. A waiting agent is told that
  nobody decided, and a parked run ends as cancelled. The request records who
  dismissed it, and an old link or Slack message then says so. An agent
  credential cannot dismiss. API: `POST /api/v1/console/inbox/dismiss`.
- New console: worker questions and failures that need nobody any more move to a
  closed **Earlier** group with the reason on each row, and leave the badge and
  Home. Requests that hold up a live agent come first. When a session ends, its
  pending permission-hook calls expire with the reason "the session ended".
- New console: supervised workers that need you are in the Inbox and on Home. A
  worker's question can be answered in the row. The answer goes to the worker
  while it runs, and to the session that started it after that; the row says
  which. A failed worker, or one that ended without a report, is listed with its
  evidence and **Mark as handled**. Rows leave on their own when the worker is
  restarted, stopped on purpose or reports something newer. The Inbox and Worker
  results link to each other.
- API: a paired phone can read the Inbox, its counts and dismissed items, the
  rollout plan and the Home sections, with the permissions of the person who
  paired it. Other API keys are still refused, and nothing that writes is open.
  Its count has `web_only`: how many access requests, server requests and rule
  reviews wait in the web console, as numbers only.
- API: reading one supervised worker also returns `last_step`, the last tool call
  of a worker that failed or asked, with its input and output redacted and cut to
  500 characters. Worker result counts accept `since`, for the workers that
  finished after a time.
- Claude Code's own prompts can be answered without a person. The setting
  **Claude Code's own prompts**, on the agent and as account default, gets
  **Follow my rules** (an allow rule you wrote, or an AI review that approves)
  and **Approve automatically** (approved at once, recorded, no notification).
  Asking a person stays the default. Deny rules, rules that require approval and
  the emergency stop still apply. Needs an updated CLI on the agent's machine;
  with an older one these prompts stay in the terminal. The approval of such a
  prompt links to the setting.
- Invite developers to manage their own agents. Claude administrators can
  enable local approvals and Agent Control for verified, signed-in members.
  Onboarding recognizes organization routing and keeps a successful probe
  unverified while Preloop checks for a delayed usage receipt.
- New console: a run's page shows why it failed or stopped under the title and
  lists its sessions beside the calls. The run's last message is shown as text
  instead of event lines; the **Output** tab keeps the full record. Steps with
  no rule or approval on record are left out.
- Agent replies in sessions and reports are shown with their tables, lists and
  emphasis. The text is sanitised: HTML in it is not run, and images are links.
- Mattermost: approvals in the bot's direct message have **Approve** and **Deny**
  buttons that decide in place, with the request laid out in fields. The
  Mattermost server needs outbound HTTPS to your Preloop address.
- Claude Code: the prompts it still raises itself, also with
  `--dangerously-skip-permissions`, can now be answered in Preloop. Onboarding
  adds a `PermissionRequest` hook. On an existing setup, run
  `preloop agents approvals enable "Claude Code"` and restart sessions. It adds
  the hook only, and works with native approvals off. To leave the prompts in
  the terminal, use **Claude Code's own prompts** next to **Native tool
  approvals** on the agent, or the account default. The approval route's
  timeout decides how long it waits, and an unanswered prompt goes back to the
  terminal. `preloop agents status` shows whether it works. While the hook is installed
  Claude Code ignores
  `CLAUDE_CODE_EVEN_MORE_DANGEROUSLY_SKIP_PERMISSIONS`; `--no-claude-prompts`
  leaves the hook out.
- New console: a server's **Tools** tab says what happens when an agent calls
  each tool: Allowed, Needs approval, Blocked, or Depends with the rule's
  sentence. Tools are grouped by what the server says about them. Search and
  filter by outcome, and **Test a call** without running it.
- New console: allow, ask or block a tool in the list, with **Undo**, or a
  whole group after a review. Tools with a conditional rule keep it. People who
  cannot save rules can propose the change where proposals are allowed.
- New console: **My access** lists your servers, your sign-in to each one and
  the tools you can call, with the reason.
- New console: ask for a server. A member who may not connect one can ask for it
  with one line why. Admins connect or decline it from the Inbox, and the member
  sees the answer on Home and on **Tools**. Needs a small database migration.
- Connecting a server: each listed server shows who runs it, how to sign in, and
  its main tools marked as reads or changes. The list has 15 servers, search,
  categories and one sample server without sign-in, run by a third party.
- New console: **All runs** lists every run in order with sortable columns.
  Home shows what agents are working on now. The Agents list has a column
  chooser with usage, cost and last activity.
- New console: end a session, or stop its runner, from the **Live** page.
- Inbox: decided requests can be listed for all time.
- New console, **What moved**: under **Help** at any time, with every page that
  has another name or place.
- Flow editors can inspect and edit publication checks and file patterns
  under **Publication policy** in the console or with `preloop flow verification`.
  Both editors detect changes made since the profile was opened.
- Block a model for an agent with `denied_models`, and turn automatic new
  releases off with `follow_new_releases`, per agent or as account default.
  Both are in the governance API. A block also holds back later releases until
  you list one. `GET /api/v1/agents/{id}/governance` returns `model_access`,
  which says why each model is allowed or blocked. The console does not show
  these settings yet.
- Codex: at session start Preloop moves the model it wrote to `config.toml` to
  a newer release of the same family, if the agent may use it. A model you
  edited stays. `preloop agents refresh` does the same for OpenCode, OpenClaw,
  Gemini CLI, Hermes, Pi and DeepSeek Harness, and leaves models the agent may
  not use out of their lists. Needs an updated CLI on the agent's machine.
- The audit log records the first use of a new release that an agent followed,
  and every change to its model rules.
- Delivery Report on Jira and Bitbucket: closed Jira tickets show the verdict of
  the completion audit, and a line with a setup link names the Jira projects
  where the audit is not enabled. Jira keys in pull request titles link the
  change to its ticket. File-based risk flags now work on Bitbucket Cloud.
- New console: a scheduled Delivery Report that fails raises one Inbox item,
  from the first failure until a scheduled run succeeds. It counts the failures
  in a row and says why the latest one failed.
- Choose the code repository of a Jira project in the flow editor or on the
  tracker's page. `PUT /api/v1/projects/{id}/repository-binding` changes only
  the binding and keeps the project's other settings.
- Creating a flow from an implementation preset asks for the repository's test
  or lint command, with a suggestion, or for **Docs only for now**. A run
  blocked because no checks are set links to the form.
- Budgets on estimated usage. A budget on a person or a team can count
  **Estimated usage**, all usage at API prices, so an alert can fire for
  subscription seats and Cursor. It only alerts and never refuses a request.
  The console, the email and the API name the amount as an estimate. Metered
  budgets are unchanged. Counting starts with the upgrade.
- Spend by pull request includes interactive sessions that pushed the pull
  request's branch, also when the pull request was opened in the web page of
  GitHub, GitLab or Bitbucket Cloud. Calls to Bitbucket and Atlassian MCP tools
  count too. Needs an updated CLI on the agent's machine and a small database
  migration.
- The account milestone table gets a `first_call_failed` row when the very first
  model call of an account through the gateway fails. It holds the status code
  and the error class, no content, so an operator can count accounts that never
  got a first answer.
- Session summaries are an account setting. Turn them on or off and choose the
  model that writes them under **Settings → Account**. After 5 failed attempts
  in a row they turn themselves off, tell the people who manage the account's
  models once, and stay off until someone turns them back on. Summaries are now
  written in the background, so a slow summary model no longer delays an
  agent's response.
- Helm: `environment.hostedMeterObserveOnly`, `environment.hostedMeterRefusalsStart`
  and `environment.prepaidCreditsEnabled`, for the hosted service. With
  observe-only on, the hosted caps on built-in models refuse nothing; a billing
  plugin that publishes the `hosted_refusals` service decides per account.
- The hosted caps on built-in models count use from the day refusals began,
  when a billing plugin names that day through the `hosted_refusals_since`
  service. What an account used while nothing was refused is not held against
  it. Without the service, or before the day, the caps count as before.
- The Preloop agent does not read a message with a model when a metered
  allowance for built-in models cannot hold the reading and the request that
  would answer it, so a turn that would be refused costs nothing. This needs a
  metering plugin that answers `has_room`; without one nothing changes.

- **Fallback models for flows.** Choose up to three account models in order
  for provider outages, quota limits and rejected credentials. Execution detail
  shows which model answered and why the gateway skipped earlier choices.

### Changed

- The daily CLI check-in sends the origin of a configured self-hosted server
  (scheme, host and optional port) and a self-hosted flag. It excludes the
  path, query, credentials and token fingerprint for self-hosted servers.
  Set `PRELOOP_DISABLE_TELEMETRY=true` on the client to turn it off.

- The daily version check sends a fixed list of metadata fields. Other values
  stored on the instance record stay in the installation.
- Enterprise installations report their Enterprise release in the version check
  and compare updates with it, so a new Enterprise release is announced even
  when the core version did not change. A final release is not offered a release
  candidate. Nothing changes for open-source installations.

- **An incomplete pull request review is posted, marked as incomplete.** When
  the reviewer finishes but answers verdict `error`, Preloop posts what it
  wrote and found as a plain comment that first says it does not count as a
  review. Before, only the red commit status appeared. The status, the run's
  outcome and required checks are unchanged. It applies to flows where Preloop
  posts the review and needs no setting. The posting record reads
  `review: "incomplete"`, and the console and CLI say "posted as incomplete".
  See [Incomplete reviews](docs/guide/flows/restricted-ci.md#incomplete-reviews).

- **The classic Agents page loads more agents as you scroll.** The list and
  cards fetch the next 50 agents near the end of the page, in place of the
  **Load more agents** button, and say so if you get there first. If that
  fails, **Try again** asks once more. The canvas is unchanged.

- Signing in the CLI shows a short page: who it will act as, in which account,
  and to continue only if you started the sign-in. Sample tool verdicts, scope
  and callback are gone there, and no longer hold the button back. Other apps
  get the same kind of page, with the address they return to and what they ask
  for.

- Inbox: new and changed skills, plugins, hooks, commands, subagents and MCP
  servers can be approved or denied in their row, with the difference from the
  approved version readable in place. Alike items are grouped with one action for
  the group, and a selection can mix them with approvals. Only the exact versions
  shown are approved, and each item that changed meanwhile is reported. Rows say
  what changed and when, newest first. No row opens by itself, and closing a row
  no longer empties the list. Migration `20270314_ext_changed_at` adds one
  nullable column.

- Preloop agent: a contribution is always published by the person. The shared
  publishing account, its credit line and its monthly allowance are gone. The
  limits are per person: one open pull request, two runs a day and three
  published issues a week. The state of a published issue or pull request is
  read from GitHub's public data. Hosts that embed the API supply a runner
  through the contribution host contract in `TESTING.md`; the earlier publisher
  interface is removed.

- New console: what you type into a rule, agent, approval route, budget, server
  connection or the account settings is kept in this browser tab. Escape, a
  click outside, the menu, Back and a refresh keep it, and the form says "Your
  draft is back." with Start over beside it. Cancel discards it. Only you see
  it: signing out or another person signing in removes it. Keys, passwords and
  webhook addresses are never kept.
- When a session ends while you type, the sign-in page says why, and the same
  person returns to the same form with the draft.
- When somebody else saves the same rule or approval route first, the form shows
  the saved values beside your draft. Continue with yours or take theirs.
- Write a rule: the tool search lists its results under the field and says how
  many tools match. Arrow keys and Enter choose one.
- A call whose caller disconnected no longer loses its approval. The request
  says that the caller disconnected, the approved call runs when the agent asks
  again, and an identical call joins the open request instead of creating a
  second one, so it runs once. A new key of the same agent can poll it.
- Inbox: "Select all" leaves out requests that only offer Review, groups alike
  requests and lists the ones that differ first.
- End session says when the agent's own key keeps working, offers Pause agent,
  and tells you when the agent calls again.
- Write a rule: a rule that an earlier one always answers first is named before
  it is saved, with Put mine first and Edit the existing rule. It is never
  called verified, and the rules list marks it "No effect".
- A question to the Preloop agent no longer waits behind idle conversations. When
  the account is at its limit of running work, the conversation that has been
  idle for the longest time closes its workspace. It stays readable and goes on
  with the next message. Running flows, open turns and open reviews are never
  stopped for this, and flows queue as before.
- A question that has to wait says what holds the workspaces, from what the
  person may see, and offers to end their oldest conversation.
- The Preloop agent panel shows the day's total beside the amount spent. The
  reset is shown in local time with its zone. Conversations under Sessions are
  named by the first words of the question.

- Preloop agent: it answers questions about your repositories, trackers, agents,
  rules, budgets and flows from your account's facts instead of looking them up
  first, and says what it is looking up when it has to. A plain question no longer
  waits for a second model to read it.
- Preloop agent: a need Preloop covers in part gets the part that works, a plain
  sentence on what is missing and an offer to propose it. A need outside Preloop
  gets a short no and the nearest thing Preloop does.
- A decision is continued exactly once (#3597). A repeated decision on an
  approval request still returns 400, now with the first `continuation`
  receipt. A repeated answer to a worker's question returns 200 with the first
  receipt instead of 409, and sends nothing.
- A decision resumes or starts a session only for a signed-in person who may
  already start sessions of that agent, on the machine the session ran on.
  Chat buttons, one-time links and batch decisions never resume or start one.
  Flow runs keep their own rules.
- A decision that nobody took (an approval by timeout or bypass, an AI
  reviewer) continues nothing, also when a person presses a button just after
  it. A decision made
  with an agent's own key or a chat command never resumes or starts a session.
  Sending a decision to an open session needs the permission to send prompts to
  agents.
- An item whose agent asked only for a record of the answer
  (`continuation.mode: record`) carries no `if_decided`, and its answer
  resumes or starts nothing.
- The session that continues is told which words the person typed, which ones
  Preloop recorded for them, and when the approval route hides the comment.
- A continued Codex worker runs in the sandbox of the Agent Control plugin
  (`codex_sandbox_mode`). Under the default it cannot reach Preloop to report;
  see "Answer a worker's question" in the spawning guide.
- A worker that `preloop spawn` started in its own process can be resumed after
  it ended. A subagent that ran inside its parent's process still cannot.
- An answer to a worker's question is always taken. Where it used to be refused
  because no session could read it, it is now kept as a note and the row says
  so. `evidence.can_answer` and `evidence.answer_delivery` follow the plan.
- An `ask_user` question outside a flow run outlives the wait of the call. When
  the wait ends, the tool returns `question_open` with the request id. The
  question stays answerable for 7 days. The same question from the same agent
  while one is open updates the open one and counts the repeat. The tool's
  arguments are unchanged.
- When a session ends, a native call it left waiting stays open while a
  decision could still resume the session or start a new one in its place.
- Preloop agent: its reads of session, approval, usage and audit rows carry a
  member's text only for that member's own sessions. A session row keeps its
  ids, state, times and links on every read. The title, alias and terminal
  labels of a session, the question an agent asked and the answer it got are
  sent only for the person's own sessions, decided from the stored owner. A
  session's opening prompt and summary and the text a content rule matched are
  not sent. The agent can read the names of your own sessions again. It does
  not search or filter session lists by text, and a tool server's address is
  shown without its path. Tool arguments and audit details stay readable, with
  credentials masked.
- The Preloop agent suggests first questions about approvals for risky actions,
  pull request reviews, token spend and limits, and the agents an account runs.
- New hosted OpenCode conversations use OpenCode 1.18.32 from a pinned image. A
  flow that sets `opencode_cli_version` to 1.18.29 keeps it.
- Models on the New console marks the account default with a chip, offers
  **Remove default** with a review of what follows it and Undo, and has a
  checkbox on each of the account's own rows instead of a selection mode.
  Classic's row menu can remove the default too.
- `PUT /api/v1/ai-models/{id}` takes an optional `expected_default_model_id`
  with `is_default`. It answers 409 and changes nothing when the account's
  default is another one, so Undo never replaces a default chosen meanwhile.
- `GET /api/v1/auth/api-usage` now excludes new session GETs for approval
  lists, account gateway summaries, runner notices, approval bypass status
  and kill switch status. Traffic totals and historical counts are unchanged.
- **Use Classic** and **New console** build the page again, so no page of one
  console stays inside the other. Unsaved edits, also an unsaved flow draft, are
  asked about first; **Stay** keeps the page and the console.
- New console: a decision the server refuses never looks like a success. A line
  above every page says who decided and that yours did not count, until you put
  it away. A decision that lost a race answers 409 instead of 200.
- New console: a lower role takes effect on the next page.
- New console, **Audit log**: the list shows the arguments, the key and who
  decided, with the same access checks and masking as the event.
- New console, **Inbox**: a request names the API key when no agent stands
  behind it. A plan step handed to you is listed under **Requests** with its own
  kind, `steps`, and new discoveries are named instead of "Nothing needs your
  decision".
- New console, **Home**: a refused call counts once. While an update is held
  back, the strip says how many requests wait.
- New console, **Spend**: the daily bars are back. The Agents list remembers
  **Cards** in both consoles.
- New console, **Tools**: **Ask** uses the only approval route when none is the
  default, and lets you choose when there are several.
- New console: budgets say when they reset, and why one cannot be edited here.
  Report and extension dialogs bring a refusal or a missing field into view.
- App consent: an app that asks for no scope is judged by your rules, as its
  calls are, instead of "Cannot tell yet" on every line.
- An invited person is signed in after choosing a password. An account that asks
  for a second factor or single sign-on still sends them to sign in.
- **Notifications**: email is shown as unavailable when the server cannot send.
- New console: agent, run and session pages and Home open faster. Their parts
  are read side by side, and nothing is read twice. The Inbox badge shows its
  last known number until the page has loaded, two seconds at most.
  Home reads the Inbox rows and count in one request.
  On a busy agent, recent cases show at once and no longer wait for the
  counts. Those, and the cost, are counted several times faster. A Spend
  breakdown reads its rows beside the totals.
- New console: one wording for what use cost, on Agents, Sessions, Spend and
  Home. Use that a subscription covers says **Covered by subscription** with its
  value at list price where there is one, instead of $0.00. **Spend** also shows
  requests and tokens on its first page.
- New console: names in the agent, session, flow and device lists use the free
  width and wrap. A very long name loses its middle, not its end.
- New console, **Rules**: your own rules come first, by server. Tools that only
  have an approval route are one counted line that opens. Each row says what a
  call really gets: a route alone does not hold a native tool, and a tool that
  is off is refused.
- **Approval routes**: routes that Preloop makes to ask an owner one question are
  one counted line, and no longer appear where you choose a route. One that a
  tool, a rule, another route or an agent uses stays an ordinary route.
  `GET /approval-routes` still returns all of them, marks these with `generated`,
  and leaves them out with `include_generated=false`.
- **Find** also finds runs and pull requests: by number, title, link or run id.
  It shows only runs you can open in **Runs**.
- **Models**: use that a subscription covered no longer reads "$0.00".
- Home says what its flow and model counts leave out. The cost per output is
  known again when one call failed before it used a token, and Classic no longer
  says "No budget set" when it could not read the budgets.
- `preloop update`: adding missing approval hooks or Claude Code's own prompts
  no longer runs a complete onboarding. The agent keeps its key, model and MCP
  servers. OpenCode, Pi and DeepSeek still go through onboarding.
- New console, **Inbox** and **Home**: a held call says who wants to do what,
  then the main arguments, the rule and the deadline, each once. Approve and
  Deny are on the row. Calls that look destructive open first, and Deny always
  asks.
- New console, **Inbox**: `J`, `K` and `X` work as soon as the list is
  open. Decision keys require a deliberate move. They stay quiet while you
  type or while a dialog or menu is open. **Letter keys** next to the list turns
  them off in this browser.
- New console, approval page: an approved call says that it ran, and when, as
  soon as the audit log has it. Agent and rule have the same names as in the
  Inbox.
- Late approvals: when the agent already has the answer `pending_approval`, the
  approval page, Inbox, Home, Slack and the first-hour plan say that the call
  runs when the agent asks again. Until then an approved call reads **Approved,
  not run yet**, and the console changes by itself when it has run. This covers
  Preloop's own tools too.
- New console, **Rules**: the same rule on many tools is one row that opens to
  its tools. Edit, turn on or off, or delete it for one tool or for all.
- New console, **Tools**: a server whose tools were never scanned says **Rules
  unknown** instead of "No rule · 0". With no server yet, the page offers to
  connect one, try the sample server or ask for one.
- New console: Models, Spend, Flows and Home count the same things the same way,
  and each figure names its period. A limit says how much of it was counted.
  A price is offered only where setting it works.
- New console, first run: the start page shows the rollout steps after you
  choose them. Home shows no empty plan. The Audit log shows a sign-in once and
  keeps both records in reach.
- New console, session page: a session without turns says so once, and offers
  **Play** only when there is something to play.
- `GET /console/rules/index` takes `grouped` and `copies_of`, and a rule change
  takes `copies` and `keep_enabled`. Without them nothing changes.
- New console: every page opens with the same frame. The title, the sentence
  under it, the tabs and the first control stand in one place on every list, and
  in one place on every detail page. Detail pages start with a breadcrumb.
- New console: a button at the start of the top bar hides and shows the
  navigation from 768 px up. The page stays centred. The choice is kept in this
  browser. While it is hidden, the button carries the Inbox count.
- New console: a person's page and **Delivery** no longer jump while they load.
- New console: an agent, a run, a person, **Gateway traffic** and **Imports**
  show their last answer at once when you return, then update. A kept answer
  belongs to one person in one account and is dropped at sign-out, on an account
  switch or when access is refused. The menu is drawn the same way after a
  reload, so it no longer waits on grey bars.
- New console: Runners, Webhooks, Cost breakdowns, Extensions, the weekly review,
  Imports, Pricing and the agent page move less, or not at all, while they load.
- Permission checks read a role in one database statement instead of one for each
  permission. A runner policy provider can answer for a whole roster at once.
- New console: people who may not read the audit log no longer see **Audit log**
  in the menu. The entry is named **Records** or **Artifacts**, the page they can
  open.
- New console: buttons, filters and search boxes have one height and one text
  size. Buttons to related pages moved into **More**.
- New console on a phone: search and one **Filters** button, with the sort order
  inside, replace the stacked filters. Rows start on the first screen.
- New console, **Spend**: **Breakdowns**, **Budgets**, **Pricing**, **Gateway
  traffic** and **Imports** are tabs of one row. A breakdown is chosen in one
  list instead of a second row of tabs.
- New console, **Models**: one filter for models without a price. An incomplete
  cost says why on the amount itself.
- New console: notices for you, such as one about your runner, are listed on the
  **Inbox** page and counted beside **Inbox** in the menu. They stay apart from
  the number of decisions waiting. Reading one updates the count at once.
- New console, **Audit log**: **Group by call** shows one line per call with its
  rule, decision and result, and opens its events. The address keeps the choice.
- New console map: a person opens their own page and a server opens in the tools
  list, instead of a wrong or missing page. The plan's **Reports** step opens the
  delivery reports.
- Account settings are respected in more places in the new console.

- New console, first run: each step of the plan opens the matching form with what
  is known filled in, leads on to the next step, and is ticked when you return.
  A one-person account sees the six-step team plan only if it asks for a team.
- New console: **Add** has one entry for agents, then asks which agent you mean.
- New console, **Add an agent**: tools that do not say whether they change
  anything can be chosen. Every call to them waits for approval.
- New console: rows, groups, filters, banners, menus and tabs open, close and
  switch with one short motion. A page change fades once. Nothing moves on a
  first load, on a live update or with reduced motion.
- New console: the account menu shows accounts as a tree, with a search box
  when there are more than eight.
- Live logs and transcripts stay on the newest line until you scroll away, and
  then say how many lines arrived since. Growing output or a resized window no
  longer stops them from following.
- New console, **Inbox**: every item says what happened, names the likely cause
  and has one button that fixes it there. Failed requests are grouped by error
  and caller. Each model recorded at $0 is asked about on its own. A dismissed
  or fixed item leaves one line with **Undo**.
- New console, **Inbox**: requests that need a decision and problems are separate
  tabs with their own counts. The Inbox opens on **Requests**. Old links and
  pinned views still work. Decided rows say what was asked, who or what decided
  and whether an approved call ran, and the totals above them count the same
  rows. New decisions no longer move the list while you read it, and the rows in
  it show in their place what others decided since.
- New console, **Inbox**: people who may see other people's approvals are told
  how many wait for others, and can open that list to read it. Who may decide
  does not change.
- New console: **Deny** offers an optional reason that the agent reads, also with
  `Shift+D`. Denying without a reason is still one action.
- New console, **Home**: the first held call that arrives while Home is open
  becomes its decision card by itself once the page is still. It waits while you
  type or use the page.
- New console, **Home**: a closed row says whether it is fine and carries the
  fix. "Needs you" uses the same items, words and buttons as the Inbox. Activity
  shows exceptions first and folds routine events into one line.
- New console, **Spend**: **Pricing** has its own tab with models without a
  price, models at $0, price overrides and **Apply to past usage**. **Breakdowns**
  and **Imports and reconciliation** are pages under Spend instead of a second
  page below the chart. Old links open the matching page.
- Renamed approval workflows to approval routes. The intentional observable
  change is human-readable text in errors, hook reasons, diagnostics, CLI
  output and MCP results (`Route used:`). Match `error_code`, `reason_code`,
  `issue_codes` or the structured MCP `route` instead of matching prose.
  The old API routes, field names, policy keys, permission and CLI spellings
  remain deprecated aliases. REST and CLI machine output include both names.
  Policy exports use the new names. Untouched seeded defaults become
  `Default Approval Route`. The old name resolves only to the account default.

- New console: an approval page shows the whole held call next to the decision,
  and an agent's question opens as its form. **Deny** asks for confirmation.
- New console: after an emergency stop, areas can be resumed while the example
  comparison is slow or down. The page says what was not checked, and
  **Resume all** covers every stopped area.
- New console: Inbox puts requests before grouped notices. Spend links keep
  their dates and scope. The Audit log says when its range leaves events out.

- New console: pages open faster. A page you return to shows its last answer at
  once, Home and Inbox included, and refreshes behind it. Resting on a menu
  link reads that page ahead. Models and Flows show names first and fill in
  usage and cost in place. The header no longer shifts after it loads.
- An active approval bypass stays on screen when one background check fails.

- Slack approvals now show the requester in eligible direct messages and
  offer full review of long arguments. For existing users with Quiet duplicate
  alerts enabled, a queued private chat approval now delays email by 60 seconds
  even without push. Email is skipped if the request closes first.

- **Retry run** can retry the latest failed PR repair once after a runtime
  failure or an exhausted turn budget. Preloop checks the current branch,
  commit and feedback first. Automatic turns and spending limits stay in place.

- Permission hooks now block on dial, TLS and response timeouts even with
  `--fail-open`. A stalled TLS handshake gets one retry before submission
  within the original deadline. Adjust `--tls-handshake-timeout` if needed.
  Hooks using `--credential-file` always fail closed.

- The flow form loads its tool picker one page at a time instead of downloading
  every tool with its schema. Search runs on the server, and a failed load says
  so and can be retried. `GET /tools/summary` accepts `limit`, `offset`, `q` and
  `source`.
- Hosted Codex reviews on a self-managed install now default to the reviewer
  image that includes the PDF tools (`pdfinfo`, `pdftotext`, `pdftoppm`), the
  same image Preloop Cloud has used since 16 December. Expect one image pull of
  about 11 GB on upgrade unless `CODEX_IMAGE` is set. The pull request review
  guide gains a section on changed PDFs, and both guides name the current image.
- An OpenAI, Codex or Gemini entry in an agent's allowed models now also allows
  newer releases of that family, as Claude entries already did. An agent
  allowed `openai/gpt-6.1-sol` can use `gpt-6.2-sol` without a change to its
  list. Previews and other families stay refused. To keep one exact model,
  enter its AI model ID, or set `follow_new_releases` to `false`.
- A refused model request now says why, and lists the models that work instead.
  Before: `Model 'x' is not in this agent's allowed models (y).` Now: `Model
  'x' is not in this agent's allowed models. Allowed now: y.` plus the reason
  and what to do. Update integrations that match the old sentence; the error
  code `model_not_allowed` is unchanged.
- The open-source installer waits until Preloop answers, with progress, before it
  prints the link. After 10 minutes (`PRELOOP_START_TIMEOUT`) it stops, says what
  to check and exits with an error. The `api` service has a health check.
- `preloop agents onboard` with several agents no longer treats Enter as "none".
  It asks again until you type numbers, `all` or `none`.
- A failed runner service command shows what `systemctl` or `launchctl` said, and
  the CLI installer prints the exact command that fixes `PATH` for your shell.
- `preloop agents onboard` proves the route before it reports success. When the
  test request through the gateway fails for any reason, including a rate limit,
  a billing refusal, a provider outage or a timeout, it says why, names the one
  next step and restores the agent's previous configuration. At a terminal it
  asks whether to keep the Preloop configuration anyway; `--keep-on-failure`
  answers yes for scripts. Before, a rate limit, a billing refusal, an outage or
  a timeout left the agent on a route that had never answered. Codex CLI now
  retries like the other agents, and Claude Desktop is tested before its managed
  configuration is installed.
- Gateway errors an agent shows its user say what happened and what to do. An
  unknown model names the closest configured ones the agent may use, a rejected
  provider key says where to replace it, a billing refusal says whose billing to
  check, and the gateway library's own text (class names, the request's
  messages, retry counters, tracebacks) no longer leaks into the message.
- An expired Claude or Codex subscription login is announced like a rejected API
  key: the model reads as failing, and the owner gets the same single email,
  audit entry and `ai_model.credential_rejected` webhook event, with the sign-in
  command to run. A login that Claude Code renews on the enrolled machine is
  announced only when it is still refused after ten minutes.
- An approval hook whose key was revoked or whose agent was removed says so once
  per session, with the command that removes it (`preloop agents offboard`).
  Every call was refused with "could not reach Preloop" and advice to repair the
  hook. The calls are still refused. A paused or removed agent whose gate is
  released shows its notice once per session instead of on every call, and the
  console's Remove dialog shows the command that restores the machine.
- An approval for an agent's own tool that nobody answers in time goes back to
  the agent's own permission prompt, so the person at the keyboard can decide.
  It used to deny the call. This covers Claude Code, Codex, and Cursor's shell
  and MCP calls, while nobody on the account has chosen a timeout decision. Any
  saved choice keeps its effect for the whole account, and flows, headless runs,
  runner sessions and protected tools still deny. To keep the denial, save an
  approval route with **If nobody answers in time** set to **Deny**. The audit
  log says which of the two happened. Needs an updated CLI.

- Model gateway calls take less database space. Text a call only resends is no
  longer indexed again: session search finds text at the call that introduced it,
  with up to 4,000 characters indexed per call. The provider's per-item usage
  attribution, encrypted reasoning and reasoning signatures are no longer
  stored. Existing rows are unchanged.
- The scheduler logs database and table sizes with their growth every hour, and
  exports them as metrics when OTLP export is on.
- Helm: `environment.hosted` now reaches every workload that runs the backend
  (gateway, workers, scheduler, monitor, chat worker and jobs). It used to be
  set on the API alone, so the processes that make model calls ran as
  self-hosted. A deployment that sets it applies its hosted rules there from
  the next upgrade. Rendering is unchanged while it is unset.

### Fixed

- **The classic Flows page lists every flow (#3761).** It stopped at the 100
  oldest and counted them as all, so newer flows were missing and search,
  filters and sorting never saw them. It now loads 50 flows at a time as you
  scroll, while search, filters, sorting and the count cover the whole account.
  "Select all" selects every matching flow, also those not loaded yet. The
  browser's own find only sees flows near the screen.
- Deleting a flow with many runs is much faster. The database removes the runs
  together instead of one at a time, and the server no longer loads them first.
  Usage records and their costs are still kept. A run that starts while its flow
  is being deleted can no longer be deleted while it is running, and a second
  delete of the same flow answers 404.

- GitLab feedback repairs keep unpublished commits on the original merge request
  branch when work resumes after approval, including after a retry.
- **The agent page and session list work after a model is renamed.** In an
  account that sees a renamed model, the page of an agent with a session
  answered 500. The session list added every usage row of the deployment to
  each session, so its request, token and cost totals were too high and the
  list could exceed the statement timeout.

- Preparing a job for a private runner no longer stops the API process while it
  waits for the account lock. A run that ended before its runner started it now
  frees the runner's slot, and gets no new credentials on every heartbeat.

- **Opening one session no longer checks every session of the account.** On an
  account with a built-in agent, the session page decided which sessions are
  private for the whole account, and could exceed the statement timeout. It now
  checks only the sessions of that family and their ancestors.

- Failed runs offer Run again directly, and guided fixes can find the repository for earlier CI runs.

- **A review of your own GitHub pull request is now posted.** GitHub refuses
  approve and request changes from the pull request's author, so
  `update_pull_request` failed. The review and its inline comments are now
  submitted as a comment, and the response says the verdict neither approves nor
  blocks the pull request.

- **The classic Agents page stays fast with hundreds of agents (#3749).** Each
  **Load more agents** click froze the list and cards for longer than the last,
  about 6 seconds at 1,000 agents. The list and cards now draw only the agents
  near the screen, and a row builds its actions menu when someone reaches for
  it, in every list that has one. The page looks and scrolls as before. The
  browser's own find only sees agents near the screen; the search on the page
  covers every agent.

- **A live update no longer cuts the classic Agents page back to 100 agents
  (#3750).** It now reads every loaded agent again, so the list keeps its
  length and the reader their place.

- **A very large held call still shows up live.** An approval update larger
  than the message broker accepts was dropped. It is now sent without the call's
  details and marked `details_omitted`; the web console reads them from the API.

- **A question reaches a person once.** With a tool set bound to the key, a
  route or a rule that requires approval on `ask_user` or `request_approval`
  first asked whether the agent may ask, then asked. The person now gets only
  the question. Deny rules still refuse it.

- **A pull or merge request the tracker cannot find is answered as not found.**
  Reading or updating one returned a server error and reported a product error.
  The tools now return 404 with the repository and number, and say that it may
  not exist or the connected account may not have access to it.

- **Flow lifecycle stream: no silent gaps after a burst.** When a burst of large
  updates fills the buffer of `/api/v1/ws/flows/{flow_id}/lifecycle`, the viewer
  is told to read the run again (`resync_required`). Output of other flows no
  longer waits in that buffer. A recovered overflow is logged as a warning.

- **A run no longer fails because a package is being published.** An image
  without the agent's CLI installs it when the run starts. A 404, a missing
  version, a network error or a 5xx from the registry is now tried again for up
  to six minutes. This covers Pi, DeepSeek Harness, Codex and OpenCode.

- **MCP tool refusals no longer open incidents.** A tool that answers its caller
  with a 4xx status is logged as a warning. The caller gets the same text, and a
  5xx or an unexpected exception is still reported as an error.

- **Review follow-up works for flows without a tracker trigger.** A flow started
  by a webhook, a schedule or a person accepted `agent_config.feedback`, but
  reviews and failing checks on its pull request never started a run. They now do
  when the flow opens the pull request in its one configured repository. When
  follow-up cannot work, the flow's configuration warnings say why.

- **A follow-up run starts from the published branch.** When the flow's only
  repository entry named a branch, a run without a restored workspace started
  from that branch instead, and its push was refused.

- **Session list on accounts with many receipts.** On an account that has a
  built-in agent, every read of `GET /api/v1/runtime-sessions` went through all
  the account's receipts four times to leave out that agent's own sessions, and
  could reach the statement timeout. It now starts from the agent's few runs.
  The same sessions are listed. Apply the `run_principal_idx` migration.

- Connecting an app shows example calls and Test a call only when a tool set applies.

- Sensitive data in percent-encoded text is found. An address in a link, such as
  `jane.doe%40example.com`, used to reach the agent when the same address in
  plain text was redacted. The match is replaced and the rest of the link is
  kept. A redacted card number no longer takes the following space with it.
- A policy file with an unquoted `on:` in a `sensitive_data` rule is accepted.
  YAML reads that key as `true`, so files copied from the docs were refused
  with "Field required". Comparing a file that uses `approval_routes` in the
  console works too.
- MCP clients that sign in through the browser can use the built-in issue,
  comment, pull request and compliance tools. The tools were listed, but every
  call answered "401: Not authenticated" unless the client used an API key. A
  sign-in that was revoked or has expired is refused as before.
  ([#3727](https://github.com/preloop/preloop/issues/3727))
- A run stopped because it ran out of memory says so in plain words, with the
  limit that applied and what to change. It used to read "Runner error", or
  "exit status 137" on a private runner. The execution page, runs list, inbox,
  run log, commit status, Delivery Report and `preloop flow trigger --wait` now
  give the same reason, and the API's `failure_cause` is `out_of_memory`.
- OpenCode flows no longer run an npm audit of OpenCode's own plugin package in
  the background. The audit could keep the agent busy for two minutes and use
  gigabytes of memory, which stopped some runs. An `npm audit` that a flow runs
  itself works as before.
- Preloop agent: a greeting is answered at once with the best next step for
  the account, while a workspace starts for the question after it. An opening
  request comes with what Preloop already has for it, so the agent needs fewer
  lookups before it answers.
- Preloop agent: a question sent while a workspace is closing or changing is
  answered by the next workspace. A question that cannot be answered says why
  and what to do.
- Preloop agent: a rule draft carries the tool and the condition the request
  names. The card and the answer list every required field that is still empty,
  taken from the draft itself, and an answer no longer promises a form that is
  not there. A form that comes back with its own draft after a reload is no
  longer called closed.
- Preloop agent: when Preloop covers only part of a request, the agent always
  offers to propose the missing part, and buttons for unrelated features are
  left out.
- `owner_username` and the other `*_username` fields of the API, exports and
  webhooks carry the username again. For a short time they carried the name a
  person can edit, so an owner filter on Agents found nothing and an access rule
  could match a name another person chose. A `*_display_name` field beside each
  one holds the name to show, and `owner=` on `GET /api/v1/agents` finds an
  owner by username, email or shown name. The Users tab in Spend no longer adds
  up two members who have the same name.
- A question that an agent asks again and then stops waiting for at once is
  delivered when it is answered. Its answer could stay undelivered before.
- REST APIs as tools have tighter limits. An OpenAPI document that is nested too
  deeply or repeats itself too often is refused early, and one unusable
  parameter no longer makes the whole document unreadable. Arguments cannot add
  query parameters nobody reviewed or replace the HTTP method. API keys in a
  query parameter stay out of logs and error reports. Metadata services of cloud
  providers are refused even inside `REST_API_ALLOWED_CIDRS`, and `::1` can be
  listed there. International host names reach the host that was entered.
- Preloop agent: it no longer calls a feature missing when Preloop has it. Before
  it says "partly" or "not found" it has to search the capability list, the
  documentation and the API operations, and use or rule out what they return. A
  turn gives one card, and the card names the missing part.
- Preloop agent: it knows which features the operator switched off on this server.
  It says that such a feature is part of Preloop and switched off here, and names
  the setting that turns it on. On Preloop Cloud it says that the feature is not
  available on this server.
- Preloop agent: it knows the classifier detector, which lets your own model judge
  requests before they go to a public model, and takes you to the form that adds a
  classifier and to the rule that uses it. The shipped capability list describes
  many more features by what people ask for.
- Preloop agent: without a copy of the public issue list the card links to the
  issue tracker, and the server log says once why the copy is missing.
- Creating, changing and deleting a rule for model requests is recorded in the
  audit log.
- Adding a REST API: choosing another OpenAPI document replaces the base URL,
  authentication and name of the previous one, and clears the credential and the
  selected operations. When the document does not name the host that receives the
  requests, the form shows both hosts and asks for a confirmation, also on edit
  and refresh. The API and policy files report it as a warning.
- **Test as a caller** now shows the saved policy decision even when shared
  sign-in is unverified. Open it above the executor’s rules in **Tools** and
  follow **Review connection in Tools** to check the affected server.
- Preloop agent: a rule draft carries the tool and the condition you asked for,
  such as "state is closed". What the rule editor cannot express is named beside
  **When** and in the answer, so a draft for every call is never silent.
- Preloop agent: a form that is already open takes the values of the next step.
  If a different form is open, the panel says so at once and lets you keep it or
  replace it. After a reload the proposed values are in the form again, or the
  panel says that the form closed. The card also says when you closed a form.
- Preloop agent: answers and cards name the buttons a form really has. A request
  to pause a flow without a name gets the list of running flows, lookup notes
  are at most one line, and the number of requests waiting for you is the one
  Home shows. Reports, rule conditions, approvals and review setup are described
  the same way every time.
- Preloop agent: the first suggestions follow what you chose on Start or at
  sign-up. On a day whose amount is used up, "Open Budgets" typed in the panel
  opens the page.
- Codex subscription logins survive sleep and lost connections. Preloop renews
  its copy at half the token's lifetime, also without traffic. A renewal that
  times out or is refused no longer ends a login whose access token still works.
  A newer login on the enrolled machine repairs an ended one, and the Codex
  sidecar and the runner check for that every minute.
- A model request on a Codex login that ended is answered with 403, not 401. Codex
  answered each 401 by renewing the login on its machine, which spent a single-use
  token every time.
- A new local Codex login reaches Preloop also when Preloop answers slowly or an
  earlier attempt failed within the last minute. When it did not arrive in time,
  Codex says so and the upload finishes in the background.
- The screen with an agent's one-time key no longer closes on Escape or an
  outside click before the key is copied. Done still closes it.
- "Finish setup" for a tools-only agent shows its tool endpoint and MCP snippet
  instead of a model script, and waits for the first tool call.
  `GET /api/v1/agents/{id}` returns them as `tool_setup` to people who may
  manage the agent; the key is never part of it.
- A save that gets no answer keeps you on the same step and says so in plain
  words instead of "Failed to fetch".
- A schedule that can never fire, such as 31 February, is refused when a flow is
  created or its schedule changes, and a flow that has one says so.
- Dialog steps move the focus to their heading, and closing a dialog returns it
  to the button that opened it.
- A tool server's page lists its recorded calls again, also calls recorded
  before this version, and names held, expired and cancelled calls as such.
- The Cost tab of a pull request reviewer counts reviews started from CI. An
  attempt whose review Preloop cannot match says "Cannot count", never "posted
  no review".
- A review run shows its verdict and findings under "What it reported" instead
  of the model's closing notes, which stay under Output and Transcript. The
  Report tab reads findings kept in the result, and says so when a run stored
  none instead of drawing an empty table.
- Retire on several selected flows no longer fails with an error.
- A request link in Spend > Breakdowns opens Gateway traffic with the same
  range, agent or flow. `GET /api/v1/account/gateway-usage/requests` and its
  `/count` take `agent_id` and `flow_id`.
- A person's page lists calls made through a signed-in app or a personal key. An
  agent added with a key is no longer shown as waiting for its first call after
  a call worked.
- Home: a request or notice that is decided or dismissed no longer leaves an
  empty box of its height behind. The space closes as soon as nobody is using
  the page, and at once when you put the item away on Home.
- Inbox and Classic approvals ignore decision shortcuts while typing and
  after a field disappears mid-word. Tab to a button and press Enter to use it.
- Inbox: a held Enter key or a double click no longer decides the next request.
  Review next moves to its title.
- Inbox: a request that somebody else decides stays on screen with the outcome
  and the reason you were typing. A typed reason survives opening another one.
- After Stop during the start of a conversation, the Preloop agent has its tools
  again in the next turn.
- A tool call that the model wrote out as text is no longer shown as an answer.
  What it said before the call is kept; otherwise the turn fails and can be
  asked again.
- Start: Send stays off until it is known that the day has room for a question.
- The Preloop agent counts agents and flows the way Home does, and says when a
  number leaves out decommissioned agents or presets.
- The Preloop agent no longer says that a form is open. The console opens it and
  the card shows it.
- A message to the Preloop agent no longer waits up to 30 seconds when the
  workspace's own request for it gets lost. It asks again after five.
- Preloop agent: an answer counts toward the day's amount at what it cost. Some
  answers on the built-in model were counted at the most they could have cost,
  so the day was used up after a few questions.
- Preloop agent: a question that fails or is refused no longer ends the
  conversation. The answers stay, and "Ask again" works in place. A message the
  day's amount cannot cover is refused at once instead of after waiting in line.
- Preloop agent: when the day's amount is used up, the conversation, pages and
  forms stay in reach. The panel, Find and Start say when it resets in your time
  and how to continue with your own model. The amounts shown are read again after
  each answer.
- Preloop agent: a setup question no longer stops at the limit of model requests.
  At the limit the agent says what it found and what to do next.
- An answer to a waiting question is no longer lost when the caller
  disconnects (#3597). The question stays open and its answer is delivered to
  the session that asked or to the one that continues its work.
- Hosted conversations no longer wait about 30 seconds on every start. OpenCode
  never answers a request it receives while it boots, and the runtime waited for
  that answer. Starts also no longer download OpenCode or its plugin package.
- The Preloop agent's panel no longer goes blank while the agent works.
- New console, findings of a full walk through every page:
  - A tab that was open during a deploy opens the page you asked for with the new
    version, instead of "This page could not load". When something is typed and not
    sent, it leaves the reload to you. The Helm chart can also keep the previous
    version's files available (`console.previousImage`).
  - Inbox: an expired call offers a blank rule for its tool. A vote is shown apart
    from the outcome, and says when it came after the deadline. A worker's question
    names who reads the answer, above the answer. **Mark as handled for everyone**
    says whom it affects. Requests, problems and discoveries are counted apart.
  - A run that hit a limit names the same limit in Inbox, Runs, the flow and the
    run. CI failure runs name the project, branch and job. A run's effort, short
    reference and model routing receipt are above its timeline.
  - Spend and sessions: refused requests no longer count as missing a price, a reply
    covered by a subscription says so, and tables keep their place while amounts
    load. A budget whose agent or model is gone says so instead of linking to an
    error.
  - Models, extensions, devices and delivery reports say what each count covers:
    failing or acknowledged, on devices or only reported, known or reporting, and
    how many repositories a failed week was for.
  - Delivery on Home names and links each output. An agent's recent cases read as in
    the Inbox, with **Auto-approved** where nobody looked.
  - Approval routes that share a name show who is asked, where and for how long.
  - Tables show whole triggers, devices and owners. Audit filters have room for
    their values. **More** opens beside its button. Setup and rule forms use one
    kind of dropdown, and **Connection setup** is on the Tools page.
  - Phone: agents show when they were seen and their cost, sessions open on the
    conversation, and Home shows the whole name of the live task.
- The Preloop agent answers again on the built-in model. A model request that
  fails or loses its client no longer holds the person's daily amount for the
  rest of the day. A request holds what it can cost itself instead of the
  model's largest possible request, and its answer is limited to 8,192 tokens.
- When the model refuses or cannot be reached, the agent's turn ends within
  seconds and says why and what to do next. The panel reports a used-up day
  before Send, with the time it resets.
- Activity on Home answers quickly for an account with a very large audit log,
  for every period, filter, agent and further page. Each of these used to read
  every event of the period first. The upgrade builds two indexes on the audit
  log without blocking writes.
- Console: state pills on **Agents**, **Connections**, **Rules** and a session's
  held calls are tints like the pills on every other page, not solid colour. A
  pill needs no class for that. Only a pill that asks by name stays solid.
- New console: the dropdowns of the **Usage** and **Activity** sections on Home,
  of the **Spend** chart and of settings toolbars have the console's border and
  arrow, not the browser's, beside the styled dropdowns of the same page.
- The console writes out characters that hide text or turn it around, such as
  `\u{202E}`, in every text of a call: tool, arguments, summary, question,
  options, agent and its reasoning. Pushes did so already. The Inbox, the
  approval pages, the session, the audit log and the rule editor all show the
  same. Answers, copies and rules keep the text as it came.
- An agent can no longer hide part of a call from the person who approves it. A
  call with an argument name that Preloop reserves (`_preloop_*` and a few
  others) is refused with a message that names the argument. An `is_question`
  argument no longer turns a call into a question. The console shows every
  argument that is not Preloop's own, also below a file diff, and an argument
  named `target` no longer changes what a held call looks like.
- A call with two argument names that are the same name in another encoding (`é`
  as one character or as two) is refused with a message that writes both out. The
  iOS app would show only one of the two values.
- An approval notification that shows a summary or a shortened call starts with
  "Summary only. Open for the full call." and keeps Approve and Decline. Its data
  has `shows_whole_call`. A call that Preloop masked or kept back still only
  opens the request.
- Push notifications write out characters that hide or reverse text, for example
  `\u{202E}`.
- Session summaries that Preloop writes itself no longer count as failed requests
  of the agent, the flow or the model, also for older rows. If a budget, the plan
  or a missing model prevents a summary, the session says so.
- The audit log says **Model not allowed** when a model list refuses a call.
  **Budget denied** is for budgets only. Older events are read the same way.
- New console: when model requests fail because a subscription sign-in ended or is
  being renewed, the Inbox and Home say so and what to do.
- New console, approvals: **Approve** and **Deny** stay in view however long the
  call is. Long arguments fold with their length and **Show everything**. The
  title starts with the agent's own words, marked as such, and the command
  stays beside the buttons. Characters that hide or reverse text are written
  out there too.
- New console: a model is **Failing** only while its own latest requests fail. A
  flow has one cost for a period on Flows, Runs and Spend. The counts on Home
  equal those of the pages they open.
- New console: the flow page names projects and runner pools and warns only when
  they really could not be read. Budgets say what they cover instead of
  **Unavailable scope**. Records say how many years they are kept.
- New console on a phone: agent cards show owner and device, there is one
  **Menu**, **Emergency stop** needs no scrolling, and a session's replay stays
  within the page.
- The reason for a denial stands next to **Denied** on the case page and in the
  Decided list. The agent page, a session, the audit log and Classic also say
  **Approved, not run yet** or **Approved, did not run** when the call has not run.
- New console, Home: requests are no longer cut in the middle of a line; **Show N
  more** opens the rest. With notices only, the heading is **Problems**, without
  the warning colour, and a failure title names its cause.
- New console, Home: "Rule reviews updated." no longer shows when there was no
  rule review.
- New console: **Deny** comes before **Approve** on every page. After a denial of
  their own call, people who can edit rules get the rule instead of **Ask for
  access**.
- A run without model use says so, instead of an error with **Retry**. The counts
  of subagents add up.
- New console: a held command has the agent's own words as its title on Home and
  in the Inbox too, and prints a short command once. A call that
  goes back to the agent when nobody answers says so on the case page. On a phone,
  **Add a reason** opens where it can be seen.
- Who can decide a request: only the people on its approval route are named, at
  most four, and the wait is in hours.
- The agent's **Recent cases** give the reason for a denial, and a flow's give the
  cause of a failed run. The rules an account starts with are listed after your own.
- **Emergency stop** has the same words, times and one set of **Resume** buttons in
  the banner and on its page. **Models** counts the models that had requests without
  a price, as **Spend** does. Home says why a limit counted less than the estimate.
- A session's page and the list of sessions show the same cost. The cost of the
  summary that Preloop writes stands apart on the page.
- Inviting a person without email keeps the tools, agents and models chosen in
  the invitation, and the last step says how the person signs in.
- Creating an account for an invited person is refused when the invitation was
  cancelled, accepted or expired in the meantime, or when one has appeared. Before,
  the person could get the account's default access. `POST /api/v1/users` takes an
  optional `invitation_id` for this.
- A model call refused by a spending limit is recorded, so the refusal shows in
  the session and the audit log.
- A short database fault no longer signs people out. The server answers that it
  is temporarily unavailable and the console tries the renewal again.
- When two people edit the same agent or budget, the second save no longer
  removes the first one's change. The console says that it changed and keeps
  what you typed.
- New console: a server that cannot be reached says **Unreachable** with the
  reason and **Check again**, and a failed tool call says why it failed.
- Audit log: opening a page no longer adds permission entries. A key shows its
  real prefix.
- New console, adding an agent: **Treat as read** lists the tools a server does
  not mark, so you can let the ones you know run without approval. If a
  server marks a chosen tool differently meanwhile, the choice is dropped by name.
- New console: going back to **Classic** asks only when you have work that would
  stop, and says what ends. Classic pages load their list after the switch.
- New console: **Map** opens from **Agents**, and the name of a discovered agent
  opens its details.
- Approving an extension names the version and the devices behind each content.
- New console: review flows are named by repository, and a review that could not
  be posted says why.
- The built-in agent tells members that it is for owners and admins.
- Inbox: a flow's failures leave once a later run of the same schedule, manual
  flow or retry succeeds.
- New console on a phone: a session's header shrinks while you read or write,
  with **Details** to open it. A running run has one **Stop**.
- A request a person denied is called **Denied** wherever its state shows, in
  both consoles. Before, the agent page, the activity feed, the session page and
  the bell said "Declined". When a call went back to the agent's own prompt, the
  agent page and the session say **Not answered in Preloop**.
- Self-hosted servers that push through the hosted push proxy: iPhone and iPad
  notifications now carry their action buttons and are grouped by subject, and
  an Android phone that Google reports as gone is removed. The last part needs a
  proxy that returns the verdict; without it the phone stays registered.
- A second iPhone, iPad or Android phone no longer takes the push notifications
  away from the first. Each device keeps its own registration, a changed push
  token replaces only that device's old one, and logging out also revokes the key
  of a device whose token had changed. Every kind of push now removes tokens that
  Apple or Google report as dead; before, only approval pushes did.
- Notification preferences: **notify when needed** and **notify when a Talk turn
  finishes** are now saved. The update API accepted both and dropped them, so
  the switches in the mobile apps had no effect.
- The link in a worker alert shows the worker's result in both consoles. It said
  "Worker result not found in this session" for every worker that had registered
  a session, and the New console did not show the result at all.
- Landing page: the Inter typeface it was designed in now reaches every
  visitor. The page named Inter but no font file was served, so most people
  saw their system font (Arial on Windows, with no light weight for the
  headline). Inter is self-hosted as woff2, with no font CDN.
- Landing page: a feature screenshot opens enlarged again. The dialog behind
  it was never loaded, so the full-size picture was added under the footer
  where nobody saw it. The enlarged picture can now be zoomed and moved
  around, which makes a console page readable on a phone, and each screenshot
  shows an **Enlarge** label on hover, on keyboard focus and on touch screens.
- Public footer: links are in named, left-aligned groups (Product, Company,
  Account, Regulations, Compare) instead of one unlabelled right-aligned list.
- The `Signup` analytics goal also fires after a signup with an OAuth provider. It
  only fired on the email form.
- Signing in to an MCP server no longer ends in a silent "Sign-in in progress".
  The console says before you leave that you need your own account at the
  provider. If the provider never sends you back, it says so, what to check and
  whom to ask. Administrators see who got stuck twice in a row.
- MCP servers: Preloop recovers from a provider that no longer recognises the
  registered client. If the provider says so when a token is refreshed, the next
  sign-in registers again. If it only shows an error page, an administrator can
  choose **Register again** on the server. A client ID you entered yourself is
  never replaced.
- MCP servers: signing in again keeps the working connection until the new one
  completes. Before, an abandoned sign-in disconnected it.
- The audit log records MCP sign-ins that started, returned, failed or expired.
- Pages no longer slow down every few seconds on busy accounts. Summing up agent
  activity failed when there was a lot of it, and the same heavy work was repeated
  each time. The same limit could stop a large import of provider costs.
- Settings, **Security**: when passkeys, the passkey requirement, CLI logins,
  the authenticator app or the account sign-in policy cannot be loaded, the page
  says so and offers **Try again**. Before, one failed request hid the card until
  the page was opened again.
- Claude Code and Codex: the result of an approval now reaches only the agent
  or subagent that asked, and names the tool and the call. Before, the next
  agent of the same session to make a call could get it.
- Approval pushes are sent for immediate delivery. Ordinary requests used the
  power-saving priority, so a sleeping phone could hold them back. On Android the
  app now builds the notification, which lets it offer Approve and Decline.
  Pushes stop at the request's deadline.
- Emails, pushes, chat posts and escalations read the request again right before
  sending, and are skipped once it is decided or expired.
- Claude Code's own prompts: `preloop agents status` and
  `preloop agents approvals enable` no longer say "Asked in Preloop" when the
  account has no approval route. They say what is missing and link to it.
- Claude Code's own prompts: an approval nobody answered in Preloop no longer
  says "Timed out" and "The call did not run". It says "Not answered in
  Preloop", or "Allowed in the terminal" once Claude Code reports that the call
  ran. Inbox, case page and audit log agree. The second needs an updated CLI.
- Agent hooks: a permission check that the server answers with "busy, ask again"
  (503 with `Retry-After`) is asked again, up to twice, inside the hook's own
  time limit. Before, one busy answer denied the tool call. A check that stays
  unanswered still denies, and no other error is repeated. Needs the new CLI.
- Access rules: reading an account's subjects and resources no longer loads every
  session of the account or the whole context of every API key, so it stays quick
  for accounts with a long history. Rule outcomes are unchanged.
- New console: an open page catches up after the live connection was away, for
  example during an update of the server. Requests raised in that time now appear
  in the Inbox and on Home by themselves. Runs, Sessions, the audit log, Agents,
  an agent, Flows, a flow, Models, Runners and an approval case do the same, or
  offer a refresh where the list would move. The reads of many open pages are
  spread over a few seconds, typed text and the place on the page stay, and a tab
  that was in the background for a while reads again when it is opened. The top
  bar says when live updates have been away for more than a few seconds.
- Home offers a request that arrives while others already wait. Before, only the
  count changed.
- New console, a live session: the message box no longer covers the newest turn.
  The conversation ends above it at every window size, also while the box grows or
  a phone keyboard is open. **Approve** on a held request stays in view above it.
  The end of the **Requests** view stays above it too.
- New console: after a gap in live updates, grouped Runners and Flows, the Home
  requests card, an approval and older pages of a case are read again, also when a
  load was under way.
- Budgets: when the account settings refuse a change, the entries stay in the
  form with the reason. Before, the whole page was replaced and they were lost.
- Models > Providers: the **Filters** button on a phone counts **Without a price**.
- A run that stopped at a limit names the limit: turns, tokens, time, the run's
  own spending limit, a budget, or the provider's rate limit. Home, Inbox and
  the run page link to the setting that stopped it, and **Fix and run again**
  offers that same limit. When the limit was not recorded, the text says so. A
  model an agent may not use is no longer called a budget block. The flow form
  and API also take a token limit per run (`max_total_tokens`).
- **Spend** grouped by agent counts agents only. Flow runs are one row with a link to
  spend by flow, and the rows still add up to the total.
- Inbox and Home show failures and limits that still happen before old, quiet
  ones, with one age on each item.
- **Onboard**, **Open failed runs** and the other links on Home open the same
  rows and period the number counted, with the runs already on show.
  **Spend > Gateway** can show **1 year** for this.
- Home activity says how each held call ended (approved, denied or still
  waiting) instead of calling all of them blocked. A call approved after its
  caller gave up is no longer counted as an error.
- The account menu no longer goes missing after Home loads.
- **Your plan** counts the steps an account has already done, also when it has
  several servers or flows and none was chosen for the plan.
- Built-in Preloop agent: a default model on the account's own key needs no
  price and has no daily cap, and the agent can be turned on without one. The
  daily limit counts only what the server pays: the built-in model, and an own
  model that uses the server's cloud credentials. Budgets the
  account sets itself still apply. A call without a price shows an unknown cost,
  not zero.
- Built-in Preloop agent: when the account's own default model cannot be used,
  for example because it has no key, the agent uses the built-in model where the
  server offers one. The panel says before the first Send that the account
  allowance pays and why the account's default was passed over. A default that
  works is still used first.
- Built-in Preloop agent: its model and tool calls work again. They were refused
  with 401 because the check of the agent's own key could not see the private
  conversation the key belongs to. Other people still cannot read it.
- Servers that run agents on plain Docker: agent images that do not run as root,
  such as the default OpenCode and Gemini images, can write `/workspace`. Runs
  failed there with "Permission denied". No custom image is needed. Kubernetes
  and private runners were not affected.
- Built-in Preloop agent: when it repeats a request the person denied, it is
  told "denied" instead of "held".
- An approval request says when the agent stopped waiting, before you decide. An
  approval that came too late now reads **Approved, did not run** in the message,
  the Decided list and the case. In the setup plan a decision counts only if it
  reached the call: an approved call ran, or a denied one was refused. This
  also covers Preloop's own tools; before, only calls to connected servers were
  noticed when the agent hung up.
- **Ask agents why** in a rule draft no longer changes the whole account at once.
  It asks for a confirmation first.
- A request nobody answered in time is called **Not answered** in the Inbox, the
  case page and the audit log, in both consoles. Before, it was "Expired" or
  "Timed out".
- Hosted OpenCode conversations without a repository, such as the built-in
  Preloop agent, no longer mark a finished answer as failed. The answer, or its
  error, is now read from the OpenCode server.
- Built-in Preloop agent: approving a held change no longer ends in an error
  after the change was made. Approving the same request again returns the same
  receipt and changes nothing. A flow can be named in any letter case, and when
  two flows have the same name the agent changes neither.
- Saving the first rule on a tool from the rule editor no longer fails with
  "Field required".
- New console: reloading an agent on its **Cost** tab stays on **Cost**.
- Creating an account no longer records a failed sign-in when the email address
  still has to be verified. Each mistake shows under its own field.
- Connecting a listed server that needs no sign-in no longer waits about six
  seconds for a sign-in check.
- An agent that connects with its own key is no longer listed as "Not started on
  its machine yet".
- New console, connecting a server on a private network: the form says that the
  address was not checked and offers **Connect without checking**, then shows
  what the first scan found or why it failed. The check itself still refuses
  private addresses.
- New console, inviting a person: tool selections that belong to one agent are no
  longer offered, and an invitation whose access would be refused cannot be sent.
- The first-hour plan counts a call held by an agent's own tool selection.
- New console: **Invite people** opens the form, and a member who follows an
  invite link without permission is told why there is no form.

- New console, Audit log: a call made with an agent's own credential names that
  agent instead of "System". Searching for an agent finds its allowed, held,
  denied, failed and refused calls, and the export holds the same events.

- New console, Home and Inbox: a decision stays as one line that says what was
  recorded, and answering a question needs one press. Home also names failing
  flows, their cause and the budgets past a warning, with links to each. The
  Inbox shows new discoveries as one row.

- New console: failed runs count as errors on Home. A flow's failure rate
  covers the last 30 days, says so, and shows its last runs beside it.

- Audit log: a free-text search over a long range answers about twice as fast,
  and its count stops at "more than 10,000" without reading further.

- Home and the Agents page: a request whose stored cost is not in US dollars,
  or is marked as unpriced, counts as missing a price. It is no longer dropped
  from Home without a word or added to an agent's spend.

- Previews of what a person or an agent may do show a rule that depends on the
  call's arguments with its condition ("Held when amount > 100"), never as
  allowed. A rule review names the people who can approve.

- New console: an agent limited by a tool set shows the tools that set leaves
  it, and its refused calls are counted. A refused call names the tool set.

- New console, a session's **Live** tab: prompts typed in the terminal show, a
  reply that repeats an earlier one shows on its own turn, and a turn without
  recorded text says so. History limits and masking are those of Replay.

- The log of a running flow keeps the line a person is reading in place. Lines
  no longer come back at the top with the run's start time, each one shows when
  the agent wrote it, and the count is right. Two identical lines are both kept.
  Stopping a run no longer stores its log a second time.

- New console, a session's **Live** tab: a tool call shows its command, file or
  other arguments to people who may view the audit log, masked as they are
  there, with a link to the audit event. Everyone else reads why they are not
  shown. A native call is linked from now on; older ones say that the audit log
  has no values for them.

- New console, **Audit log**: calls, rule decisions and model requests of an
  enrolled agent name the agent instead of "System", with its owner and key.
  Model requests show tokens, and the cost to people who may see it. Rule
  decisions from an agent's own hook record the agent from now on.
  The Classic audit list names the agent too.

- New console: a session's subagents are listed under it, at any depth, in
  **Sessions**, on an agent's page and in **Working now** on Home. Each is named
  by its task, the parent shows how many run and finished, and a subagent links
  back to its parent. Counts say when subagents are inside.

- New console: a session's header and **In this case** keep up with the turns,
  the cost and the time while the page is open.

- A session is no longer titled by, or found through, a first prompt whose text
  is withheld.

- New console: a session names the arguments of its tool calls and says that
  their values are not kept. A new
  account lands on its first steps even though it already has built-in rules.
  In the rollout plan, **Onboard** and **Choose presets** open the right dialog
  and page. An invitation on a server without email points to creating the user
  directly. A failed run shows its cause under the title on a phone, and an
  answered question shows its answer.

- The audit log records an approval email as sent, failed or not configured,
  as the mail sender reported. Earlier records are not changed.

- Connecting a server at a private address says that private addresses are not
  allowed and names the setting. The check itself is unchanged.

- The API keeps answering when its database connections run out. Permission
  checks read access rules off the event loop on their reserved connections,
  and signed-in dashboard reads beyond what the pool can finish get a quick
  `503` with `Retry-After` instead of blocking every request. The console asks
  again for such a read a few times before it shows a failure. Runner
  connections, MCP sign-in, and issue lookup and search no longer block other
  requests while they query the database.
  `DASHBOARD_READ_CONCURRENCY` and `DASHBOARD_READ_WAIT_SECONDS` tune the limit.

- The new console shows what the classic one did, without opening anything: a
  run's full error and published pull requests, spend by model and the starting
  run on a session, model counts and spend with one note about unpriced
  requests, how full each subscription seat is, and chat workspaces that do not
  deliver. Compliance names agent types, decision history and its CSV. Help
  states the server version, and works on phones.

- In the new console you can resume work from the emergency banner, review all
  waiting extensions together, and read Home for **Today** or **This month**.
  The audit log announces new events instead of moving the list. The browser
  asks about alerts only after you press **Turn on**.

- A session that worked on several pull requests no longer shows a fraction of a
  request ("1.5 requests had no price"). Only its cost is divided between them.

- Console pages finish loading on busy accounts. A live update no longer
  restarts a list that is still loading, and totals and statistics are read
  again at most every 30 seconds. Your own changes still refresh at once.

- The new console no longer opens as Classic when the API is slow. This
  browser remembers a confirmed choice for the signed-in person and account.
  If the choice cannot be read, you can open either console for the visit.

- Console pages start their own reads sooner and no longer repeat counts. A
  tab left open across a release now offers a reload, and never reloads by
  itself.

- A failing weekly report shows as needing attention in Start, and a flow whose
  schedule was cleared no longer counts as scheduled.
- Home shows the same state and priced cost for an agent as the Agents page.

- Listing or searching tools no longer stalls the API process on accounts with
  many external MCP tools. Tool definitions are reused until the inventory or a
  tool setting changes, and call wrappers are built when a tool is called.
- Calling a tool contacts only the server that provides it. Before, clients on
  the current MCP protocol made Preloop list every server with member sign-ins
  first. Listings and searches wait at most 5 seconds for such a server.

- Full garbage collections no longer pause the API for over 100 ms. They skip
  what startup loaded, and a tool call resolves settings for that tool only.
- An upstream OAuth refresh is stored even if the request that started it is
  cancelled, so a rotated refresh token is no longer lost.
- External MCP tools whose parameter names use compatibility characters, such as
  fullwidth letters or ligatures, are called with every argument intact, and such
  a name can no longer stand in for one the call wrapper uses itself.

- Spend attribution, the subscription summary, the model directory and the
  Flows list read far less data on accounts with many gateway requests or runs.

- GitHub reviewers with custom review criteria keep Preloop-managed reactions
  and the limited PR update fields when the preset reaction steps are intact.
  Standalone review placeholders no longer count as reviews or repair requests.

- The GitHub Pull Request Reviewer skips title and description edits after a
  successful review of the same head. Preloop handles the 👀 reaction and
  keeps placeholder writes out of the reviewer’s PR updates.
- Reviewer flows skip standalone review-start notices and placeholder titles.
  Unchanged GitHub updates now explain how to submit the final review.
- Cancelled requests (HTTP 499) no longer raise a $0 pricing alert. Their
  tokens, costs and failure counts remain in the usage totals.

- Issue implementation follow-ups reuse the published pull request branch.
  A failed repair runtime without a saved session stops with the review
  pending. Reviewer progress notices and failed Preloop statuses on GitHub
  and Bitbucket no longer request code repairs. Trusted findings still do.
- Custom MCP servers with read-only hints now offer **Reads run, writes need
  approval** after discovery and under **Write rules for multiple tools**.
  Review both lists before applying. Tools without a hint require approval.
- Streamed replies from runner-routed local models no longer pay a full
  runner round trip per SSE line. The runner keeps up to 32 frames in flight,
  the server batches them to the gateway and blank separators are dropped:
  with a 36 ms link to the runner, a 40-chunk reply went from 3.6 s to 0.12 s
  (#2760). Older runners and servers keep the one-frame protocol.
- A refused first use of a Claude or Codex model no longer adds that model to
  the account. Codex first use now also runs the account's model access rule.
- `preloop agents refresh`: `[1m]` no longer counts as part of a Claude
  version, and previews are never picked as the newest release.
- Session summaries work for agents with a list of allowed models. Preloop's own
  summary call was judged against that list, so it was refused when the account's
  default model was not on it. The agent's own requests stay limited.
- Registration and sign-in say "Preloop is still starting, retrying" and retry by
  themselves while the server starts, instead of showing an HTTP error.
- A session shows the decision a person made on a call to Preloop's own MCP
  server. With native approvals off, it showed "Auto-approved without review" for
  that call, and the person's decision had no session. A session grant ("Allow for
  this session") now applies to these calls too.
- A request whose agent has gone says **Agent no longer waiting** in Approvals,
  Attention, the bell and the session, comes after live requests, and no longer
  makes the session look as if it waits for approval.
- `~/.preloop-oss/.env` is readable by its owner only. Running the installer again
  restricts an existing file.
- Plain `docker compose` commands in the install directory keep the sign-in and
  TLS settings: the installer saves its Compose files as `COMPOSE_FILE` (#2812).
- A flow that this server cannot start because it has no access to Docker says so
  and points to a private runner. It failed without a message before.
- Classic console: the empty **Resume conversations** page links to all sessions.
- Delivery Report runs over several repositories start on execution clusters
  whose identity may not create Secrets. Every such run failed with "Could not
  deliver repository setup". Setup now falls back to the transport private
  runners use; grant `secrets` create to keep it out of the Job. If delivery
  still fails, the error names the repositories, the file and the cluster's
  answer.
- A flow run on a private runner that is stopped by a turn, token or cost
  ceiling, the tool loop detector or its time limit keeps the last result the
  agent wrote. Before, the run ended with no result at all.
  `GET /flows/executions/{id}/result` marks it with `partial: true`. Agents are
  told their turn and token ceiling at the start. Private runners need an
  updated CLI.
- A flow's page catches up on live updates that were missed while the page was
  still loading.
- New console: opening a group in the sidebar could freeze the page on a slow or
  busy computer.

- **Set up review** accepts **Enable reviews** with a natively priced DeepSeek
  model. The confirmation covered the moment the price was read, so it never
  matched. A changed price, model, sign-in or scope is still refused.

- Approving a held call no longer ends a hosted run on Kubernetes that paused
  within its first minutes. The run saves its workspace before it pauses. If no
  saved workspace can be restored, it continues from a fresh checkout and is
  told so.

- A run that hit its time limit is no longer blamed on a model call it had
  recovered from.

- New console: **Schedule** in the rollout plan opens the delivery reports page.

- Inviting or creating a member beyond the plan's limit names the limit and a
  plan that lifts it.

- The flow editor saves on the first press after the page was open for a while.
  If your access changed meanwhile, it says so and sends nothing.

- Disconnecting a tracker removes its webhooks at the provider. The audit log
  names each one that could not be removed.

- A run that published a pull request says so and links it. The audit log
  records it once, and finds it by the ticket's key.
- Models an agent names in its own way reach their provider instead of failing
  with "LLM Provider NOT provided": Kimi for Coding uses its public address when
  none is stored, `litellm/openrouter/vendor/model` routes to OpenRouter, and a
  LiteLLM proxy gets the whole name. Hermes models on OpenRouter keep their
  vendor prefix.
- A model address on localhost or a private network is refused with the commands
  that work, `preloop runner setup` and `preloop runner models --register`, and
  `preloop agents onboard` shows that sentence instead of a raw API error.
- A subscription refresh that got no answer, was throttled or waits for Claude
  Code to renew its own login answers 503 with `Retry-After`. It answered 401 on
  some routes, so an agent asked its user to sign in again.
- Codex on a model that uses a Claude subscription is told that only Claude Code
  can use it and what to choose instead.
- Home activity, the Inventory tools tab and the gateway section no longer
  answer 500 at random. A query part without a name could take the name of
  another part of the same query, which then failed to compile.
- A run that needed several approvals no longer leaves its earlier parts
  `RESUMING` for good. When the last part ends, every parked part ends with
  it. The recovery pass closes rows an older version left behind, and the run
  filters stop counting them as running.
- Cost per issue and per pull request, and the Delivery Report, count every
  part of a run that was parked and resumed, once each. If the cost of a part
  is not recorded, coverage says `partial` instead of `complete`.
- A run that continues after an approval without its agent session no longer
  asks for the approved call again. The call runs once with the approved
  arguments, a verdict or comment that is already posted is not posted twice,
  and the run is told what was done before the pause.
- The Pull Request Reviewer no longer calls `update_pull_request` for a
  reaction on Bitbucket and Azure DevOps, which have none, so a rule that holds
  the tool does not ask a person to approve one. The verdict is always a call
  of its own, and the review guide documents the rule that holds only an
  approval: `args.review_action == "approve"`.
- Codex, Gemini and OpenCode runs wait for a held tool call as long as the
  approval route allows. The lookup failed on every run, so the wait was always
  600 seconds. It is now never shorter than that.
- CLI: `preloop agents onboard` says why an agent cannot be set up. Claude Code
  uses a Claude model of any provider when the account has no Anthropic one, for
  example Claude on Amazon Bedrock. `--yes` is enough without a terminal, and
  the login steps name the button as each console labels it.
- The console of a self-hosted install says runs without a private runner stay
  on this installation. It said they ran on Preloop's hosted servers and used
  hosted minutes.
- The cost estimate in review setup no longer assumes that 96% of the input is
  cached. It uses the share your account's recent requests on that model read
  from cache, and shows the cost without caching when there are too few to tell.
- A run whose changes fail the flow's required checks leaves one comment on the
  ticket that started it, with the check that stopped the pull request and what
  to do. It said nothing there before.
- Workspace volumes of finished agent runs are removed on Docker Compose after
  `WORKSPACE_SNAPSHOT_TTL_HOURS`. The cleanup ran in a service without the
  Docker socket, so they were kept for good.
- An install without the billing plugin no longer requests
  `/api/v1/billing/nudges`, which answered 404 on every console page.
- Repositories in the project Bitbucket creates by default are grouped under the
  workspace's name instead of "Untitled project".
- A worker that connects late after an upgrade no longer logs "Plugin status
  reporting unavailable" as an error. It retries after five seconds, and logs
  one error with the kind of failure when the outage lasts.
- An operator note sent through the model gateway now stays in the agent's
  conversation. The gateway added it to one request only, so the agent saw it for
  a single model call, or never when a title, search, compaction or subagent
  request took it. It is now repeated at the same place in every later request of
  the main conversation. The receipt says `delivered` only after a model answered
  a request that carried the note; a failed request makes it `pending` again. The
  new receipt field `delivery_request_kind` names the conversation that got it.
- A model call that the hosted meter refuses is answered in the error format
  of the route it came in on. `/anthropic/v1/messages` and the Gemini routes
  returned an OpenAI error object for it. Status, message and the
  `x-preloop-error-class` header are the same on every route.

### Added

- Webhook-triggered flows can require signed deliveries (#1415). Setting
  `webhook_config.signing_secret` turns on HMAC-SHA256/512 verification of the
  raw body, in a `timestamp` scheme compatible with Preloop's outbound event
  webhooks or a raw `body` scheme. Failures return `401` and write a
  `flow_webhook_rejected` audit row; a replayed delivery returns the first
  execution with `"replayed": true`. `webhook_config.inputs` maps payload
  paths to `{{inputs.<name>}}` prompt placeholders with defaults, and the
  unmapped body is passed as untrusted data. Flows without these keys are
  unchanged. See [Trigger a flow from a webhook](docs/webhook-triggers.md).
- GitLab tracker flows can filter events by stable numeric project IDs
  with `trigger_config.gitlab_project_id`, even after a repository rename.

- Public password registration can require a locally verified ALTCHA
  proof of work. Enable it with `api.registrationAltcha.enabled` in Helm
  or `REGISTRATION_ALTCHA_ENABLED=true` on the API.

- Account owners can preview and permanently remove stored content from
  one finished flow execution with `preloop flow executions cleanup`.
  Confirmation preserves published reviews and returns an audit receipt.
- Codex CLI discovery shows readable managed policy, managed hooks and MCP
  servers, blocked extensions, and the required provider. Device detail shows
  these observations after a report and explains the cloud policy limit (#2858).
- Flows can be triggered by another flow's result (#1417): a "Flow result"
  trigger starts a flow when a chosen upstream flow of the same account
  succeeds or fails, optionally only when one field of its schema-validated
  result matches a condition. The chained run receives the result as its
  payload and is a child of the upstream run, under the same depth, cycle and
  tree budget rules as `run_flow`.
- Account flow governor (#2542): one rule set per account that holds every
  flow whose pre-check says `governor: obey` while the default branch is
  red, too many pull requests by the listed authors are open, or CI is
  backed up. A held tick is a `SKIPPED` execution with reason `held` naming
  the rule, the measured value and the threshold; consecutive holds fold
  into one row and `max_skip_hours` never forces a run during a hold. Flows
  stay `exempt` by default, and with no policy nothing changes. Manage it
  at `GET`/`PUT /api/v1/flow-governor` (`edit_flows`, audited, `If-Match`)
  or in Settings, try it with `POST /api/v1/flow-governor/evaluate`. The
  flow summary reports `held_since` and `held_by`, a hold longer than
  `escalate_after_hours` (default 6) raises one attention item, and
  `preloop flow precheck` and `preloop flow trigger` print the hold.
- Pre-check `ci_queue` check: match when at least `max_queued` workflow runs
  are queued or the oldest has waited `max_oldest_minutes` (GitHub).
- Usage rows for runner models record per-hop latency in
  `meta_data.runner_timings` (gateway dispatch, relay authorization, upstream
  headers, first byte and end, round trips).
- `preloop runner models --register` takes `--model <id>` (repeatable) to
  register only the named discovered models and `--alias <name>` to choose the
  gateway alias of a single model.
- `preloop runner setup --name <name>` sets the runner's display name, and
  `preloop runner rename <name>` changes it, restarting an installed service.
  `runner fg` without `--name` now keeps the saved name instead of resetting
  it to the hostname.
- Helm: `gateway.databaseUrlSecret` lets the gateway Deployment read
  `DATABASE_URL` from its own Secret. Migration and init jobs keep
  `database.urlFromSecret`.
- Storage and console settings for a Google Workspace directory sync on a
  single sign-on connection: schedule, preview, member states and the
  `directory` grant source. The sync itself runs in Preloop Enterprise; the
  settings stay hidden on a server without it. The single sign-on tab also
  sets the session length (`session_max_age_seconds`).

### Security

- Runtime plugin and frontend lockfiles resolve `ws` 8.23.4, or 7.5.16
  where `@web/dev-server-core` still requires the 7.x line. 8.23.2 and
  7.5.15 fix GHSA-rx28-c24h-x234 and GHSA-w7p6-25gg-jppr (Dependabot
  #676-#678 and #680-#685). The DeepSeek harness install resolves
  `js-yaml` 4.3.3 instead of 4.3.2, which fixes GHSA-2xrw-5p2q-h55j
  (Dependabot #679).

- The Pi harness install resolves `minimatch` 11.0.31 instead of 11.0.10.
  11.0.25 fixes GHSA-p9q2-3w37-w9wr (Dependabot #674): compiling a glob
  could take superlinear CPU in `mergeRows`. The override also pins
  `brace-expansion` 5.1.6, which 11.0.31 requires.

- **Approval route credentials are write-only.** Webhook URLs, tokens and other
  credentials in `channel_configs` and `approval_config` are shown as
  `••••••••` in the API, the console, policy exports and the CLI. An update that
  omits a value or sends the placeholder back keeps it, and `null` removes it.

- Error reports no longer contain sign-ins. Session tokens, API keys, gateway and
  flow tokens, and the values of `Authorization`, `Cookie` and `X-*` credential
  headers are removed from every part of a report, whatever name they are stored
  under. Local variables and all other fields are still reported.
- A tool of an agent or an MCP server that is itself named `ask_user` is an
  approval, not a question, in the API, the console, chat and push. The API
  sends it as `agent/ask_user` or `mcp/ask_user`, with the real name in
  `called_name`. Webhooks keep the real name in `tool_name` and add
  `called_name`.
- An `input_schema` argument is an answer form only when Preloop's own `ask_user`
  or `request_approval` sends it. On any other call it is shown as an argument,
  and the call can be approved from a row, from an alert and at timeout.
- `preloop answer` refuses a request that is not a question. Any text used to
  approve the call.
- Helm nginx returns 404 for common scanner paths such as `/.env`, `/.git`,
  and `/wp-admin` instead of the console single-page app.

### Changed

- The content of a model call is stored once, in the new `gateway_call_body`
  table, instead of on its session activity or flow log row. Tool definitions
  and system prompts are stored once per account in `gateway_request_context`.
  Calls stored before the upgrade stay where they are and read the same.
  Lists shorten a message to 2,000 characters; the console loads the full
  text when you open it.
- `GET /api/v1/flows/executions/{id}/logs` leaves model calls out by default.
  Pass `exclude_model_calls=false` to include them.
- `GATEWAY_ACTIVITY_BODY_RETENTION_ENABLED` now also removes the content of
  model calls made by flow executions, after the evidence retention period.
  Content is removed a month at a time.

## [1.1.0-rc.13] - 2026-12-09

### Security

- The Pi harness install resolves `standardwebhooks` 1.4.2 instead of
  1.4.1 and no longer installs `@stablelib/ed25519` 1.0.3. Releases
  through 2.0.2 are
  [GHSA-x3ff-w252-2g7j](https://osv.dev/GHSA-x3ff-w252-2g7j): `verify()`
  accepts a second signature for the same message when S is not less
  than the group order. 1.4.2 keeps symmetric webhook verification on
  HMAC, which is the call the Anthropic SDK makes.
- The backend planner saves the previous attempt's JSON and lets Python
  read that file. Piping curl into Python is the unpinned
  download-then-run Scorecard reported in `.github/workflows/ci.yml`.

### Added

- `scripts/fetch-cli-manifest.sh VERSION OUT` renders a published release's
  CLI manifest for an image built outside the release workflow, which
  otherwise ships none and leaves organization devices at
  `failed: no_manifest`.
- `GET /api/v1/runners/{runner_id}/extension-enforcement/device-overlay`: a
  runner reads its device's managed overlay with its own credential.

### Changed

- Full agent onboarding now installs supported native approval hooks, routes
  supported models for spend tracking, and sets up a Preloop runner by default.
  Use `--no-approvals` or `--no-runner` to opt out. New accounts auto-approve
  and record escalated native calls until an admin changes the approval setting
  or adds a matching rule.
- The CLI and documentation call the host service the Preloop runner.
- The server accepts any CLI at or above 1.0.0 and publishes no upper bound:
  an empty `max_client_version` means a newer CLI is accepted. Installers
  install the latest published CLI and do not consult the server version. An
  explicit `PRELOOP_VERSION` still wins, and a release asset stays pinned to
  that release. A server that still publishes an upper bound refuses a newer
  CLI; the compatibility error prints the install command with
  `PRELOOP_VERSION` set to that bound, instead of the unpinned installer that
  would install the same CLI again.

### Fixed

- `preloop update` preserves the CLI login, profile and account selection, and
  agent enrollment. Run `preloop agents onboard` separately to change agent
  setup or replace its gateway key.

- Claude organization route:
  - A seat registers in the session where Claude Code installs the plugin:
    when the organization block's session start finds no plugin yet, it
    leaves a background waiter that runs the plugin's inventory (claim,
    report, bootstrap) as soon as the plugin lands, instead of waiting for a
    later session. Paste the block again to pick this up.
  - The one-time organization notice is no longer used up by a headless run
    (`claude -p`, the Agent SDK), and when the policy arrives after session
    start it is shown on the next prompt (plugin 0.2.3).
  - A seat whose claimed email matches an active account member is credited
    to that member: the device's runner, its Claude Code agent and its
    reports, in Device fleet, Compliance, the device, extension and agent
    pages and the Compliance export, with a "claimed" badge until the seat is
    verified. The connecting admin is credited only when no member matches.
    Once a machine enrolls through the organization, the owner of an earlier
    attended enrollment on it is no longer listed. Existing runners are
    re-credited by a migration.
  - Connecting a Claude organization that another Preloop account has
    connected now asks for confirmation. To move seats, apply the new
    managed settings in Claude. An admin of the previous account can
    then disable its connection and offboard its devices.
  - `preloop agents onboard --dry-run` no longer says local Claude Code
    credentials "could not be resolved" right after resolving them; it says
    the credential already stored in the account is kept instead.
  - The plugin (0.2.2) and the CLI keep applying the organization's
    extension decisions on a device that an earlier `preloop agents onboard`
    left with only its lifecycle hooks (`agents permission-hook session`,
    `session-end`, `stop` and `activity`, kept when built-in approval hooks
    are off). Those hooks
    decide nothing, but the plugin took them for an attended approval hook
    and stood down, so Block let an unapproved skill run.
  - The plugin finds `claude` outside PATH, at its usual install locations.
    When it cannot read the seat, it sends no claim (the server would refuse
    it), logs the reason and tells the person once at the next session start.
  - A bootstrapped machine counts as one device, and Claude Code is listed
    once: after the exchange, the plugin's observations are dropped and its
    Claude Code candidate merges into the runner's. The merged candidate
    keeps the seat's managed agent and owner.
  - The bootstrap starter reads an existing CLI with `preloop version` (the
    CLI has no `--version`), so a new enough binary is kept.
  - The organization runner service no longer runs the interactive update
    check. More generally, stdin on `/dev/null` is no longer taken for a
    terminal, so services no longer print `Update now? [y/N]`.
  - Organization-bootstrapped runners receive the extension overlay; they
    were refused with 401.
  - `agents bootstrap --remove` also deletes the CLI's `client_id`, usage
    counters and version-check stamp when they appeared after the bootstrap.
  - The plugin's local bootstrap state reads `enrolled` after the handoff.

- CLI: `preloop agents onboard` routes a Claude Code claude.ai subscription
  login instead of a stale `CLAUDE_CODE_USE_BEDROCK` flag, and the review says
  so. When live validation fails and routing is reverted, the message names
  the provider's cause and the fix, and the troubleshooting link prints once.

## [1.1.0-rc.12] - 2026-12-07

### Added

- Developer role and member visibility. A new system role, **Developer**,
  onboards and manages the agents and devices the member owns, reports
  discovery, reads extension decisions and requests approvals. It cannot act
  on other people's agents, decide extensions account-wide or change account
  configuration. Ownership is enforced server-side by a new permission,
  `manage_own_agents`, which now gates the per-agent endpoints (agents,
  credentials, enrollments, rekey, merge, onboarding rollback, model
  bindings, governance, discovery candidates and device labels).
  `manage_agents` keeps its meaning: every agent in the account. The
  migration grants `manage_own_agents` to every role, custom roles included,
  that already holds `manage_agents`, so nobody loses access. Only members
  who manage all agents can change an agent's owner.
- Account setting **Members can view other people's sessions and flow
  executions** (`GET/PUT /api/v1/account/member-visibility`, on by default).
  When an owner turns it off, a member sees only the sessions of agents they
  own and the runs of flows they created, in lists, detail pages, logs,
  session search, similar sessions and the sessions-first home; anything
  else answers 404. Owners, admins and roles holding the new
  `view_others_work` permission (Analyst) always see everything. Without the
  RBAC plugin every member still sees everything.

- Device fleet list: an **Extensions** column and filter. Each device shows
  its reported extensions, how many need a decision, how many are not
  allowed and how many changed since approval, and each number links to the
  device's Extensions card with that filter applied. The counts come from one
  grouped query, `GET /api/v1/agents/discovery-extensions/device-counts`
  (requires `view_agents`), and the inventory list gains
  `verdict=needs_decision|not_allowed|approved`.
- Flow pre-check in the console (#2541): a **Pre-check** section on schedule
  flows edits `applies_to`, `run_if`, `on_error`, `max_skip_hours`,
  `skip_unchanged` and up to eight checks, and **Evaluate now** shows the
  decision and matched items of the unsaved draft. `SKIPPED` executions render
  neutral with their fold count and summary, the executions list hides them
  behind a default-on, remembered **Hide skipped** switch and offers
  **Skipped** as a status, and the execution page shows a **Pre-check** panel
  (decision, reason, deciding rule, matched items) for runs that had one.
  `GET /api/v1/flows/executions` gains `exclude_status` and the
  `precheck_*` fold fields on each row.
- Flow pre-check, part 2 (#2541): `applies_to: [event]` evaluates the
  pre-check on tracker and webhook events (continuations of an earlier run
  never do), and `skip_unchanged: true` skips with reason `unchanged` when the
  matched work equals that of the last successful run. The CLI gains
  `preloop flow precheck <flow>` (exit 0 run, 3 skip, 1 error) and
  `preloop flow trigger --no-precheck`; `flow trigger` and `--wait` treat a
  `SKIPPED` execution as finished successfully and print the reason.
- Flow pre-checks (#2541) can read merge requests, branch CI, failed
  pipelines and issues on GitLab.com and self-managed GitLab.
- New daily CI and QA preset clones (#2544) check GitHub and GitLab hourly,
  skip quiet hours and force a review after 24 hours without a run. The
  prompt reads failing checks and failed runs from the pre-check and gives
  a red default branch first priority. Existing clones keep their schedule
  and pre-check settings.
- Daily CI and QA (#2544) skips a red-branch repair while its own fix request
  is open, labels new repairs `ci-fix` by default, and reports time spent red
  with explicit coverage. Flow pre-checks accept the `governor: obey | exempt`
  setting for #2542 and default to `exempt`.

- Flows can inspect their own run history and propose evidence-backed changes
  to flows in an operator-selected scope. Review diffs and apply or reject
  them under **Flows → Review proposals**. A disabled weekly preset follows
  up on decisions, and the daily CI and QA preset reads its own history.
- Classifier detector, Phase C (#2763): classifier rules are enforced on
  `tool.args` (before the call) and `tool.result` (before the agent sees it);
  a tool result shares its verdict with the next `model.request`. Segment
  redaction: `action: redact` with `redact_upstream: true` replaces each
  flagged segment with `[REDACTED:<category>]`, keeping message structure and
  tool-call pairing; an unavailable classifier on a redact rule follows
  `on_detector_timeout`. A request denied or held on a classifier verdict is
  no longer written to the gateway and session search indexes. Console:
  Classifiers section and classifier test box on the Sensitive data page,
  Classifier toggle on model I/O rules, and an Attention card per unavailable
  classifier, fed by the new `GET /api/v1/policies/classifiers/status`.
- Classifier detector, Phase B (#2762): classifier verdicts are enforced on
  `model.request`. Each request is split into segments and only segments no
  cache knows are classified; verdicts are cached in memory and in a new
  `classifier_verdict` table (keys and verdicts, no text, 7-day TTL refreshed
  on use, swept daily). Concurrent requests share one in-flight call, tool
  results passing through the MCP proxy are classified on arrival, assistant
  messages are never classified, and the prompt's system message is a stable
  prefix sent with `cache_prompt`. `classifier.*` and `model.local` bind into
  conditions. Every failure is "classifier unavailable" and follows
  `on_detector_timeout`. Approvals are remembered per flagged segment and
  runtime session; hits for classifier conditions carry a synthesised excerpt
  and are written once per segment, rule and session. Tool targets remain
  fail-closed until Phase C.
- Classifier detector, Phase A (#2761): declare classifiers under
  `sensitive_data.detectors.classifiers` and bind them from
  `sensitive_data` and `model_io` rules. Apply, validate and upload reject a
  classifier whose model is not local, naming the field. The prompt template
  keeps scanned text out of the system message behind per-call nonce markers,
  and replies are parsed strictly against a JSON schema. New
  `preloop policy classifier eval` runs a labelled dataset through a
  classifier and writes a JSON and Markdown report; a synthetic 300-item
  starter set ships with it. Calls need `PRELOOP_CLASSIFIER_DETECTOR=true`.
  Enforcement is not wired yet: rules that use a classifier treat it as
  unavailable and follow `on_detector_timeout` (deny by default).

### Changed

- The CLI installs from preloop.ai for every instance. On a self-hosted
  instance the console's install command is now
  `curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL='<instance>' sh`.
  Given a `PRELOOP_URL` (or an already configured CLI account) on another
  instance, `install-cli.sh` and `install-cli.ps1` ask that instance's
  `/api/v1/version` for `max_client_version` and install that version; an
  explicit `PRELOOP_VERSION` still wins, and an instance that does not answer
  keeps the default with a one-line note. The CLI's "outside this instance's
  supported range" error prints the same preloop.ai command. The instance
  routes `/install/cli` and `/install/cli.ps1` are unchanged.

### Fixed

- The invite dialog warned "These roles can't create or run flows, so the
  people you invite won't be able to onboard or add agents" for every role,
  Owner included: it compared permission objects with names. It now warns
  only when the selected roles can neither manage all agents nor their own,
  says that, and points to the Developer role. Flow permissions play no part
  in onboarding.

## [1.1.0-rc.11] - 2026-12-04

### Fixed

- `preloop agents offboard "Claude Code"`: when the login restore cannot use
  its store, the error now names the store it checked (Keychain item or
  credentials file), why that store was chosen (recorded at enrollment, or
  assumed because none was recorded) and the cause, such as a Keychain that is
  locked or unreachable from an SSH session (`security` exit 36). It no longer
  suggests a `sync-credentials` file-selection option that does not exist.

- Runtime session summaries were blank for accounts whose default model is a
  reasoning model: the summary call allowed 80 output tokens, the hidden
  reasoning pass used all of them and the empty reply was dropped without a
  trace. The call now allows 1,024 output tokens, caps its input at 12,000
  characters (newest interactions kept), uses a prompt about the task rather
  than cost, and stores why an attempt produced nothing in the new
  `runtime_session.summary_failure_reason` column (`output_budget_exhausted`,
  `empty_output`, `no_default_model`, `provider_error:<class>`), returned as
  `summary_failure_reason` on runtime session responses. Gateway summaries are
  now written through the CRUD layer, which also masks execution credentials
  in them.

- Extensions no longer says enforcement is Off while runtime denial is on.
  Extensions and Compliance share one wording for extension blocking.
- A call refused because of an extension decision points to that extension's
  page in Console > Extensions instead of Approvals, where no request exists.
  The permission check returns the page as `review_url`.
- Preloop's own hooks appear in Extensions by event name (for example
  "Preloop SubagentStop hook") instead of a `hash:` identifier, are marked
  Preloop and count as approved by default, not as needing a decision.
- A native tool call held for a person prints what is waiting, the approval
  link and the timeout while it waits (Claude Code streams it as hook
  progress). Onboarding states in one line that approvals are on and where
  they go.
- A machine without a platform machine id (most containers) is one device.
  Onboarding, discovery reports and the runner use one identity: a
  `--device-ref` given to `agents discover --report` is remembered, and a
  report that takes over from the CLI's random fallback id carries that id so
  the server can verify and fold the earlier device into the current one. Agent types no longer count such a machine twice or
  list its onboarded agent as not onboarded.
- Onboarding and current-user reports create the fallback workstation id when
  `~/.preloop` is writable instead of printing "could not determine
  workstation identity without writing state; supply --device-ref".
- `agents extensions` treats the current directory as scanned when it is a
  saved project root reached through another path (a symlink, or `/tmp` and
  `/private/tmp`), and its coverage note names saved roots.

- `preloop update` waits for launchd to unload each replaced sidecar job before
  bootstrapping it again, so the restart no longer fails with
  "Bootstrap failed: 5: Input/output error".
- Refreshing an onboarded agent revokes the key it replaces instead of leaving
  it valid. `preloop agents prune-keys` lists the unused keys earlier refreshes
  left behind and revokes them with `--apply`.
- An agent recorded under its hook settings file (for example Devin's
  `config.json`) is refreshed once, as the installation it belongs to, rather
  than as a second agent with its own key.
- `preloop update` no longer offers to set up agents whose installation it
  cannot confirm; it says why each was skipped.
- A refresh keeps the routed model within the agent's allowed models and says
  which model it configured.
- After a refresh, model-routed agents get the gateway probe
  `preloop agents validate --live` sends, instead of being reported unverified.
- Deleting a subaccount whose agents had used the gateway no longer answers
  409 `fk_api_usage_api_key_id_api_key`. Usage, events and people outlive the
  account with their references cleared; those keys are now deferrable, so an
  account delete checks them at commit, after every reference is cleared.
- Resuming a manual setup after the container was recreated no longer stops at
  "Apply the managed MCP registration" when `~/.claude.json` was lost: resume
  writes the managed MCP server entry back when the file is writable, and
  prepares the complete file for the owner when it is not. Cancelling no longer
  asks the owner to remove Preloop hooks that hold no key; onboarding again
  reuses them. The sandboxed agents guide keeps `~/.claude.json` on a volume.
- A skill or command linked into `~/.claude/skills` from elsewhere in the home
  or project is inventoried with its origin instead of being dropped and
  marking the whole scan `extension_symlink`. A link that leads outside those
  roots is listed without content, and only that item is incomplete.
- `preloop agents discover` lists the Claude Code MCP servers in
  `~/.claude.json` and project `.mcp.json` files, the same sources as
  `agents extensions` and `agents status --check`, so it no longer reports
  "No MCP servers configured" and `managed=0` beside a working managed server.

## [1.1.0-rc.10] - 2026-12-03

### Added

- External agent runtimes can ask Preloop for a tool decision: allow and deny
  return at once, and a call that needs approval waits for a single-use grant
  that is spent when the approved call runs. Microsoft Copilot Studio agents
  are the first runtime using it, each recorded as its own agent.
- Extension inventory reports Claude Code custom subagents
  (`.claude/agents/*.md`, personal and project) and the commands and
  subagents a plugin provides (`plugin:name`), each with its purpose, scope
  and content hash, under the new `subagent` extension kind. An older server
  that does not know the kind keeps the rest of the report.
- With **Block** on for unapproved extensions, the Claude Code approval hook
  also denies a custom subagent that is not allowed, a typed slash command
  that is not allowed (through `UserPromptExpansion`, installed for Claude
  Code 2.1.116 or newer), and an approved skill, command or subagent whose
  files no longer match a pinned hash. The refusal names the definition and
  asks for a review; approved neighbours keep running.
- `preloop agents status --check`: hooks, MCP connection, the managed
  extension overlay and model routing for each onboarded agent, exiting 1
  when one is not in force, for use as a container healthcheck.
- `examples/claude-team-compose` and its guide: a Claude Team image for
  Docker Compose with the Preloop hook bundle and extension overlay baked
  into managed settings, the CLI at a fixed path and a writable `~/.preloop`
  volume. Tool governance needs no change to a read-only `settings.json`
  and keeps the subscription as the model credential.

### Changed

- Settings > Claude organization is set up in three steps: connect, paste one
  block into claude.ai, and check that it took effect. The check lists the
  seats that routed through the gateway, from the new
  `GET /api/v1/account/claude-org-connections/{connection_id}/seats`, and each
  connection reports `seat_count` and `last_seat_at`. The organization ID
  field accepts a pasted claude.ai URL or `/status` line.
- Onboarding an existing agent offers account admins the Claude Team or
  Enterprise path, which needs no install.
- Compliance shows how data gets there on an account where nothing has been
  reported, and keeps row decisions on screen at 1440 pixels.
- A runner reports discovery soon after a change instead of waiting for the
  next daily attempt: within about two minutes of an edit under a watched
  extension path, and at a session start when its last report is over ten
  minutes old. `preloop agents discover projects add <dir>` (or
  `runner.discovery.projects`, or `PRELOOP_DISCOVERY_PROJECTS`) includes a
  project root in every report from the device, so project skills in a sandbox
  are scanned without an operator.
- The runner row, the device page and `preloop runner status` show the last
  successful discovery, what started it, the next scheduled attempt and what it
  covered. Device findings show how long they have been open and how complete
  the latest report was.
- Linked skills are reviewable. Discovery follows a symlink when its target
  stays inside the extension directory it was found in (the skills or
  commands directory, or a plugin's own tree) and on the device the link is
  on, so a skill kit that keeps one checkout in `~/.claude/skills` and links
  each skill beside it reports its description and allowed tools, and its
  content hash covers the linked files. A link elsewhere in the home, across
  a device, dangling or looping is still not followed and is named in the
  content viewer with the reason. The content hash of a
  skill or plugin that contains followed links changes once after upgrading
  the CLI; an existing pin on such a skill reports drift until it is
  approved again. Hashes of trees without links are unchanged.
- The content viewer states what a pin covers before "Approve this exact
  content": how many files make up the hash, how many can be read, which
  were read through a link, and which links were not followed. Approving
  partly readable, withheld or missing content requires ticking an
  acknowledgement. The device row action is now "Review and approve" and the
  hash list's "Pin this content" is "Review and pin"; both open the content
  first.
- The manual step for a read-only agent configuration is one prepared file
  to copy and one command to finish (14 rows instead of up to 180 with
  native hooks). The block to merge, and the other ways to apply it, are in
  `--explain` and `INSTRUCTIONS.txt`; the agent key is no longer printed
  when the prepared files are saved. A file whose content would not change
  is no longer handed over.
- Claude Code onboarding leaves user settings alone when managed settings
  already register the Preloop approval hook, instead of adding a second
  hook that gated every tool call twice.
- Device findings name who and what they are about: the finding evidence and
  its audit row carry an `attribution` block with the device name, the
  enrolled agents of that kind (id, name and `role` tag) and the associated
  people, and the audit row adds the time the finding opened and a system
  actor. Extension and agent-type decision audit rows add `decided_by` (id and
  name). Both travel in the signed period export.
- The Compliance CSV adds `device_names`, `people_names` and
  `enrolled_agents` columns, so a row with one device and one person names
  them instead of showing `1`. Device agents in
  `GET /api/v1/agents/discovery-devices` list their `enrolled` agents.

### Fixed

- A partial discovery report no longer keeps every removed extension open.
  Reports say per extension kind whether that kind was fully listed, so an
  unreadable linked skill no longer keeps an uninstalled plugin's finding open.
- Claude Code subscription routing on macOS keeps working when Claude Code
  renews its login from a session that cannot write the Keychain, such as an
  SSH session. The renewed login saved to the credentials file is now synced.

## [1.1.0-rc.9] - 2026-12-03

### Changed

- `preloop update --yes` no longer refreshes existing agent integrations; run
  `preloop update` interactively to refresh them. On Linux the CLI replaces
  itself by rename, so self-update works from this release on.

### Added

- Compliance names devices and people instead of counting them: each
  extension row lists its devices and people by name with links (three
  inline, the rest behind "N more"), and the agent is a sortable column.
  New device and extension pages, and a devices, agents and extensions
  section on each person's page. An extension page shows what it does, its
  origin, where it is, its decision history with reasons, drift since
  approval with a text diff, and the stored text.
  Devices show their hostname, owner and OS, and an admin can set a label;
  extensions can be filtered by agent.
- Documentation has an Integrations section, and the Slack guide covers the
  app-manifest path, the managed app and both approval routes.

### Fixed

- MCP servers keep their delegated-introspection settings: saving a bearer
  token in the console starts from the stored `auth_config` instead of sending
  the token alone (which dropped `introspection`, `on_insufficient_scope` and
  `approval_workflow`), `PUT /api/v1/mcp-servers/{id}` accepts an
  `introspection` block without `auth_type`, and an `auth_type` change that
  would strand stored introspection is refused.
- Claude Code subscription routing stays live across long tool calls: the
  CLI syncs the renewed login after each tool finishes and model requests retry
  while the copied login is renewed. When the macOS Keychain cannot be read,
  the hook shows the command to recover instead of retrying silently. Run
  `preloop update` to install the new hooks.
- Permission checks keep their own database capacity, so a saturated
  connection pool no longer turns them into 503 denials. Transactions are
  released before approval delivery, embedding calls and chat transport waits,
  and pool saturation and permission-check errors are now metrics.
- Agent launches no longer leave copies of the startup script and prompt in the
  agent's environment.
- Slack setup: administrators can name the app and replace an existing
  connection (saved workflows move with it), used link codes are cleared, test
  messages are not sent twice, Slack messages show decline reasons and API key
  names, and a failed provider sign-in callback shows a recovery page.
- Centrally managed Slack app: uninstalling the app from a workspace now
  disables the Preloop connection that owned it. A later installation in that
  workspace for another account receives the workspace's events, and the old
  account receives none. A connection whose uninstall notice was missed is
  retired once Slack confirms its token is revoked. The managed manifest
  subscribes to `app_uninstalled` and `tokens_revoked`.

## [1.1.0-rc.8] - 2026-12-02

### Fixed

- The Agents filter on the compliance page lists every agent on the loaded
  rows, so it is no longer empty when agent types fail to load.
- A tool call that waited for approval now tells the agent what happened:
  approved, declined or expired, who decided, when, how long it waited, and
  any comment or decline reason. The upstream tool's own result is kept
  separately.
- Private chat approval messages (Slack, Mattermost, Discord, Teams) are sent
  as soon as a request is ready for review, no longer held behind a mobile
  push, and are updated after a vote or when the request closes. Cancelled
  chat deliveries record a reason.
- Approvals, notifications and audit events name the caller for tools reached
  through an MCP sign-in (the client and the signed-in member), and show
  catalog amounts the same way everywhere (for example "amount 80.00 (sent as
  8000 cents)").
- Workflow history shows a name for every vote and lists Slack channel posts
  and direct messages. A settled Slack card shows the decision time and no
  expiry line.
- After replacing the CLI, `preloop update` re-registers and verifies managed
  sidecar services that use that binary. It offers to refresh already-onboarded
  agent integrations at their saved setup levels, with a separate offer for
  newly discovered agents.
- The agent types section of the compliance page loads again when one agent
  type is seen both by a discovery report and by a runner; mixing their
  timestamps raised an error and left the section empty.
- Claude organization seats can route native Claude models through Preloop on
  their own subscription, even if the account's model inventory has only
  agent-bound Claude subscriptions. Routing refusals appear in the audit
  timeline and on the organization settings page.
- Claude organization managed settings can deliver the Preloop MCP server with
  per-member OAuth, with or without model routing.

- Claude Code subscription routing now syncs the workstation's renewed access
  token even when approval hooks are off. Earlier default enrollments kept
  an access-only copy in Preloop and never replaced it at expiry. CLI updates
  repair the hooks for existing enrollments. Requests can retry while the
  native login renews. Dedicated tokens show the sign-in link and warn before
  the recorded expiry.

### Added

- Discovery reports carry a `device` block by default: hostname, signed-in
  OS user, OS version, hardware model and serial number where the OS
  exposes them without elevation. The account's inventory switch still
  turns all collection off. Admins can label a device; the label overrides
  the hostname in the console.
- **Tools > Connect an agent** leads with a Preloop sign-in command for Claude
  Code, Codex CLI, Cursor, Gemini CLI, VS Code and the Claude Desktop and web
  connector, so MCP-only use needs no API key on the machine. Tool-scoped API
  keys remain for headless clients.
- **Settings > Notifications** shows each linked chat connection's last
  delivery and last failure, with a private test button.
- Approval workflows can opt into approving unanswered requests at the
  deadline. Pending notifications show when the call will run, and approvals
  at timeout are recorded as system decisions. Existing workflows keep
  declining unanswered requests.
- Tools includes a destructive shell command preset for Claude Code, Codex
  CLI, and Cursor. Choose an approval workflow and add the rules together.

- Settings > Compliance: admins decide which agent types are approved, and
  can set a minimum version and blocked versions (exact or `2.1.*`) per
  type. Discovered agents are evaluated against that policy and shown with
  the same words as extensions. Decisions are audited and kept in a history.
  They are recorded and shown, not enforced. Accounts with no policy see no
  change: every agent type stays "Needs a decision" until someone decides.

### Changed

- `preloop agents onboard`: pressing Enter at "Agents to set up" selects the
  one installation that can be set up. Several eligible installations still
  need an explicit choice, and live enrollments are never in the default. An
  archived enrollment reads "set up again".
- **Settings > Chat connections > Add connection** starts on "Choose a
  service" in place of a preselected provider.
- The Stripe catalog entry keeps sign-in as the default and explains Stripe's
  January 11, 2027 cutoff for secret keys under Advanced.
- Settings > Compliance is reorganised around one row per extension or agent
  type, with device and people counts, instead of one row per device listing
  every extension. Three tabs, **Needs a decision**, **Not allowed, still in
  use** and **Approved**, replace "Out of policy now". Extensions nobody has
  decided on are now listed. The page adds search, filters, sorting, paging,
  per-row drill-down to devices, bulk decisions, and CSV export of the
  inventory and of the decision history.

## [1.1.0-rc.7] - 2026-12-02

### Security

- The Pi harness install resolves `minimatch` 11.0.10 instead of 11.0.3.
  11.0.0 through 11.0.7 are GHSA-cf2h-pxjq-68xw (a long wildcard pattern
  compiles in quadratic time), GHSA-hqmv-qgp3-jx75 (the pattern cache
  keeps large expansions), and GHSA-c859-jr93-m5j4 (`minimatch.escape()`
  can match a different path than the literal text). The published Pi CLI
  still inlines its own copy of minimatch; that copy changes only when Pi
  ships a build on 11.0.10 or newer.
- The DeepSeek harness install resolves `ws` 8.23.1 instead of 8.21.3,
  and the frontend dev server resolves `ws` 7.5.14 instead of 7.5.13.
  Those releases are GHSA-37g9-w4hg-h9qr: a peer that sends pings and
  stops reading can exhaust memory with the automatic pong replies.
- The ClawHub publish CLI resolves `tar` 8.0.4 instead of 7.5.22.
  7.5.22 through 7.5.24 are GHSA-25mm-r35j-6hgm: after one failing
  entry, synchronous stream extraction never finishes. Plugin Inspector
  0.3.20 awaits the file-based extract API, which tar 8 still provides.
- Approving or declining a request now needs a credential other than the one
  that made the request, and an API key used to decide needs the approval
  scope. A signed-in user can still approve requests from their own agent.
- Subscription logins are handled more carefully across onboarding,
  offboarding and removal. The agent keeps the login it refreshes with, the
  gateway gets only what it needs to forward requests, and an agent or model
  that holds a subscription login cannot be removed until the login has been
  handed back.
- `cross-spawn` resolves to 7.1.2 anywhere a lockfile still had 7.0.6
  (frontend, Claude and harness plugins, the Pi and DeepSeek agent installs,
  and the DeepSeek interactive fixture). 7.0.x is GHSA-ghv9-86vm-4v8m: on
  Windows, an argument passed to a batch file can break out of its quotes.
- Tool-evidence tests no longer embed a Google API key shape for a URL query
  redaction case. The scrubber's own sample key is built at runtime so the
  test file is not a raw key.
- Enrollment configuration snapshots no longer store or return env-style
  secrets such as `ANTHROPIC_API_KEY`. They are redacted on write and on read.

### Changed

- `preloop agents onboard` offers full onboarding when you press Enter:
  MCP tools, eligible remote servers, model spend and console control, and the
  extension report. The other choices are tools with built-in approval hooks,
  or MCP tools only. Scripts use `--level full`, `--level native` or
  `--level tools`. New approval hooks start off, as in rc.5. The console can
  also connect an MCP client directly with a key scoped to tools.
- The instance installer (`/install/cli`, `/install/cli.ps1`, `/install/oss`)
  installs the CLI version the instance accepts by default, not GitHub's
  latest stable release. Setup commands in the console point at the current
  instance, and the CLI checks the instance's version range before login,
  discovery or onboarding and prints the matching install command when it is
  out of range.
- CLI update checks offer the newest published release that has binaries for
  every platform, release candidates included. Alpha and beta releases need
  `preloop update --pre` or an explicit `--version`. Older clients see the
  same offer.
- `preloop update` also repairs installed runtime plugins when the CLI is
  current, and restarts the Claude and Codex sidecars only after active turns
  finish, resuming their sessions.
- Onboarding respects Claude organization managed settings. It shows the
  administrator's route and asks separately before routing models locally,
  which would make Claude Code skip the organization policy. Unattended runs
  need `--accept-claude-policy-loss` for that. MCP-only onboarding keeps the
  organization route.
- The Tools page lists tools by server, with your own servers first, ranked
  search, filter chips, a sort control and filters kept in the URL. Enabled
  counts in the summary and on each server now agree.
- The policy assistant (**Policies > Describe a change**) only proposes rules
  on tools, servers and arguments that exist in the account, using each
  server's real tools and input schemas. It knows the Stripe operation ids
  for refunds, payouts, transfers and cancellations, and changes only the
  rules it was asked about.
- Settings > Compliance is a place to set policy: unapproved extensions
  (Record, Warn or Block), the rule that discovered agents must be onboarded,
  the runner requirement and budget limits, each from one row.
- The Overview shows Fleet activity (activity, delivered work, errors and
  denials), Delivery (outputs with links to the pull requests, issues and
  files) and Compliance next to Gateway, Inventory and Usage. The cards load
  sooner, and Delivery compares with the previous period.
- Next steps on the Overview is a ranked list based on what you chose to do
  first in the setup wizard, with skips kept on the server. A skipped fix
  comes back when its count changes.
- Onboarding Claude Desktop asks before it installs the device's model
  settings, which needs administrator rights.
- A pending approval no longer returns a denial just because no mobile or
  chat destination is set up. The Claude Code hook waits for the decision in
  Console > Approvals up to its deadline; a decline or expiry still blocks the
  call and says that the tool did not run.
- Pending and parked MCP calls return a normal result with polling
  instructions, and the approval page shows whether a decision can still lead
  to the call running. A late approval of a call the agent stopped waiting for
  is recorded and the call is not run.
- Request notifications show the question and its choices in the console
  bell, and form questions open the request page.
- Discovery reports which configuration changed and which route checks
  failed. Changes outside the Preloop route show as drift without asking you
  to onboard again.
- Console journey pass after a recorded first-run review. The approval page
  leads with a plain ask from the catalog ("Allow a refund on Stripe: amount
  90.00 (sent as 9000 cents), ..."), folds who can decide and the exact rule
  into disclosures (opened when readiness finds a problem), moves legal hold
  out of the title, and no longer offers "Always allow <tool>" when the rule
  that asked checks the call's arguments. Next steps and the onboarding
  wizard lead to **Connect a tool** (`/console/tools?add_server=1` opens Add
  MCP server). Describe a rule says where approvals go, with **Add Slack**,
  and lists the example calls a request is about first; Stripe gains payout,
  cancellation and $50.00 boundary examples. The audit timeline shows
  durations as `1m 42s` and who decided an approval and after how long.
  Rule pills read "1 rule: deny" or the rule's own description; the
  approvals summary says "1 of 1 decisions by a person approved".
- Adding an MCP server no longer opens a second "Starter Policy Suggestion"
  dialog with a raw YAML diff. The add dialog itself shows "Suggested rules
  for <server>": each rule as a plain-words sentence with a checkbox, what is
  not covered, and example calls with their outcome. Catalog servers offer
  their curated starter rules (now after the server is added, not as
  checkboxes before); other servers get model-proposed rules, unticked, only
  when every rule passes the reference, type and example-call checks within
  a few seconds. A text box revises the set in plain words, one action saves
  the ticked rules, and the exact rules and YAML are folded away. The same
  block opens later from a server's **Suggest rules** action. New endpoints:
  `POST /api/v1/mcp-servers/{id}/rule-suggestions` and
  `POST /api/v1/mcp-servers/{id}/rule-suggestions/save`.
- A rule on a numeric argument outside the catalog now reads "when amount is
  over 5000" instead of repeating the raw condition.

- The flow summary's windowed `runs` count no longer includes executions a
  pre-check skipped; they are counted in `skipped_count`.
- The Anthropic gateway router (`/anthropic/v1`) answers a model allowlist
  denial with `400 invalid_request_error` instead of `403 permission_error`.
  Claude Code read the 403 as a login failure and told the user to run
  `/login`; with a 400 it shows the allowlist message as is (#2590). Usage and
  audit rows still record the denial as 403 `model_not_allowed`; the OpenAI
  and Gemini routers are unchanged.
- The gateway also publishes the `gen_ai.client.inference.duration` histogram
  for model calls, next to `gen_ai.client.operation.duration`, which is kept
  for existing dashboards (#2596).

### Added

- Slack approvals and agent chat. Connect Slack under Settings > Chat
  connections, send a human approval workflow to a channel or a direct
  message, and approve or decline (with an optional reason) from the message.
  Self-hosted installations get a generated app manifest; see the Slack guide.
- Personal approval messages in Slack, Mattermost, Discord and Teams. Turn
  them on under Settings > Notifications; the message is updated when the
  request is decided or expires, including from the console.
- Unapproved extensions can be blocked, not only recorded. With **Deliver to
  devices** on, devices write a Claude Code managed-settings file that blocks
  unapproved extensions and MCP servers, and **Deny calls to unapproved
  extensions** denies those calls at runtime for every agent with the Preloop
  hook. The Extensions view shows on how many devices enforcement is in place.
  `preloop agents enforcement sync` applies it on demand.
- An account switch under Console > Agents > Extensions turns extension
  inventory collection off. Onboarding now previews the local inventory,
  including how many extensions would upload redacted text, before you
  confirm.
- Outcomes: an account can define its own units of delivered work (for
  example a published post or a closed ticket) from a tool call, a flow
  result or a reported event. The Overview Delivery card counts them next to
  pull requests and issues and shows an estimated cost per output where spend
  can be traced. **Count this as work** on an activity row starts one.
- Finished flow executions can run again: **Run again** on a successful run,
  **Retry run** on others, or `preloop flow retry`. The new run replays the
  stored trigger and links to the original. The `preloop-review` label or a
  manual workflow dispatch asks for a full review of a pull request's current
  head.
- `GET /api/v1/projects/{project_id}/reviewer-week` reports a week of
  reviewer coverage for one GitHub project: which heads were eligible, which
  got a review, and how long it took. The Delivery Report can offer it as a
  dated JSON download.
- Issue Triage Assistant runs on Jira Cloud, Jira labels can start the
  implementation flow, and the Bitbucket Cloud pull request tool is available
  over MCP. The quickstart sets up the repository verification profile before
  the first ticket.
- A Claude Team or Enterprise organization can route every seat through the
  Anthropic gateway by pasting one `env.ANTHROPIC_BASE_URL` block into its
  claude.ai managed settings, with no per-device onboarding. Account admins
  connect the organization under Settings > Claude organization
  (`/api/v1/account/claude-org-connections`). The gateway resolves each
  seat's own subscription token with Anthropic, attributes the request to the
  seat's email and forwards it with that token, and the organization's
  managed settings keep applying.

- Flows can declare a `precheck`: read-only tracker checks the server runs
  before an execution is dispatched (#2541). When nothing matches, the tick is
  recorded as a `SKIPPED` execution with no worker claim, runner lease, owner
  consent or model call; consecutive skips fold into one row with a count.
  When something matches, the run starts with the matched pull requests, CI
  runs or issues at `{{trigger_event.payload.precheck}}`. Built-in checks:
  `open_pull_requests`, `default_branch_ci`, `failed_ci_runs` and `issues`,
  for GitHub repositories. A tracker error fails the tick visibly
  (`failure_category: precheck_failed`) unless `on_error: run`.
  `POST /api/v1/flows/{id}/precheck/evaluate` is a dry run, `skip_precheck`
  bypasses the pre-check on a manual trigger, and the flow summary reports
  `skipped_count` and `last_skipped_at`. `PRELOOP_FLOW_PRECHECK_ENABLED=false`
  turns the stage off.
- `preloop agents onboard --no-model-routing` onboards MCP only: no model
  credential is read or imported and no AI model is created. It is the way to
  onboard Claude Code or Codex CLI without moving a subscription login.
  `--no-agent-control` leaves out the Agent Control file, plugin and sidecar;
  the enrollment still counts as applied.
- `preloop agents onboard --agents <id,id>` selects agents by id (for example
  `claude-code,codex-cli`), `--name` sets the display name for a run over one
  agent, and `--runner` installs the runner service as part of the run. The
  receipt ends with the command that repeats the run without questions.
- `preloop agents discover --brief` prints one line per agent.
- `preloop login`: while the browser wait runs, Enter opens the page again
  and a line says the command is still waiting after a minute. In the
  copy-and-paste flow an empty line prints the link again instead of failing,
  and a code the server does not accept can be replaced without starting over.
- Runner owners can always allow one flow on one runner until they revoke it.
  Tick "Always allow <flow> on <runner> until revoked" when approving a runner
  flow request; later runs of that flow on that runner start without a new
  owner request. Grants are listed and revocable on the Runners page and the
  Approvals list, and creating, using and revoking one is audited.
- Extension content for review. After `preloop agents discover --report` the
  CLI uploads the redacted text behind each reported extension hash (skill and
  command files, hook commands with their matcher, plugin manifests and the
  text of their skills, commands and hooks), and the console's Extensions tab
  shows it with a diff against the pinned hash. On by default. Turn it off for
  the account (Settings > Account > Collect extension content for review), for
  a device (`--no-extension-content`) or for one extension
  (`.preloop-no-content`). Credentials are redacted on the device with the
  gitleaks 8.30.1 rule set and additional rules; redaction reduces the chance
  that a secret is stored and is not a guarantee. This changes the discovery
  reporting privacy contract: see `docs/guide/agent-discovery-reporting.md`.
- `preloop agents onboard` tests whether it can write every file it needs
  before it changes anything in Preloop, so read-only bind mounts, files owned
  by another user, immutable files and a read-only root filesystem are
  detected. For Claude Code, and for the main configuration file of Codex CLI
  and Cursor, onboarding then continues in manual mode: it prints the exact
  merge to apply, names the host path a mounted file probably comes from, and
  saves the same instructions in a private directory. `--manual` forces this
  mode and `--manual-output` chooses the directory. Other agents stop before
  any change. See
  [Sandboxed and containerised agents](docs/guide/clients/sandboxed-agents.md).
- `preloop agents onboard --resume` finishes a manual setup. It reads the
  configuration back, lists exactly what is missing or the line and reason of
  a JSON syntax error, makes one real request through the gateway, and only
  then reports the agent as onboarded. `--from-env` checks the
  environment-variable form, `--settings-file` checks a `claude --settings`
  file, and `--resume-token` covers a read-only `~/.preloop`. Exit status 3
  means the command is waiting for a manual step.
- A manual setup waits as "Waiting for local configuration" in the CLI and on
  the agent's page in the console, which gains a "Set up manually" panel with
  the instructions, a key that can be issued and is shown once, and a cancel
  button. A pending setup expires after 72 hours
  (`PRELOOP_PENDING_ENROLLMENT_TTL_HOURS`); Preloop then removes the key, the
  models that onboarding created and, if onboarding created it, the agent.
  `preloop agents onboard --cancel` does the same immediately.
- `preloop agents offboard` handles a read-only configuration: it prints the
  exact removal without printing your own credentials, changes nothing in
  Preloop until the block is gone, and reports Preloop and the machine on
  separate lines. `--server-only` removes the Preloop side anyway and reports
  the machine as not offboarded. `--no-login-restore` skips writing the
  subscription login back to a read-only or shared credentials file.
- Onboarding honours `CLAUDE_CONFIG_DIR` and `CODEX_HOME` when it locates and
  checks agent files.

### Fixed

- A flow execution starts one agent even when the message broker delivers it
  twice during a slow image pull. Finished Docker containers are removed after
  their output is saved; failed ones are kept for 24 hours.
- A run whose `result.json` reports success with no change ends successful
  instead of failed with a stray log line, and a push the forge refused (for
  example a change to `.github/workflows/` without permission) is explained
  in the execution.
- Codex runs through a custom gateway alias get the model's real context
  window instead of the 272k fallback.
- Codex sessions no longer fail with HTTP 400 when a delayed command
  notification arrives after another tool call, including on resume.
- Claude Code subscription sync on macOS reads Keychain logins stored as
  hex-encoded JSON.
- Claude Code permission checks recognise server-wide MCP permissions and
  tool patterns, and governance-only onboarding no longer syncs model
  credentials.
- Talk delivers follow-ups to the right session, and the herdr runner uses the
  0.9.5 prompt syntax. Session search ranks matching session ids first.
- The MCP server catalog and the Slack test no longer return HTTP 500 with
  role-based access control on.
- Onboarding and offboarding inside containers no longer guess at ambiguous
  host paths, and an unattended install finishes without a sign-in prompt
  when no terminal is attached.
- Self-hosted setup grants instance administrator access on a valid setup
  claim, SMTP rejections are reported accurately, and unconfigured Atlassian
  sign-in is hidden.
- A flow execution's runtime token (model gateway and MCP) now stays valid for
  the flow's timeout budget plus a grace and the confirmation round that may
  follow, and never less than the two hours it had before. It used to expire after a fixed two hours, so a run
  with a longer budget (`timeout_seconds` or `FLOW_EXECUTION_MAX_WAIT_SECONDS`)
  lost gateway access mid-run with `401 Invalid authentication credentials`.
  The token is still revoked when the execution ends. Server-side only; no
  CLI or runner upgrade is needed.

- Tool evidence no longer records `credential_scrub` for a value a named rule
  already masked, or for URL userinfo and other known-token masks: the scrubber
  now names each mask (`url_userinfo`, `authorization_header`, ...), so such a
  record is `masking` and `platform_review.evidence: captured` accepts it, while
  `complete` still refuses it. Nothing is unmasked. Redaction ruleset
  `2026-11-29` (#2393).

- Account-wide approval statistics no longer fail on PostgreSQL with
  `function jsonb_path_exists(jsonb, character varying) does not exist`; the
  response filter is passed as a `jsonpath`.
- An MCP tool call from an onboarded agent's durable credential now exports
  its `execute_tool` span under the agent's current runtime session, so it
  shares `gen_ai.conversation.id` with that session's chat spans (#2593).
- A session-scoped runtime token that names a builtin tool enabled by default
  (for example `get_approval_status`) now gets that tool without an explicit
  tool configuration, matching what the account owner sees (#2594).
- Polling an approved request that an agent's permission hook recorded (for
  example Claude Code's native `ToolSearch`) with `get_approval_status` no
  longer fails with an unknown-tool error. It returns the decision with
  `execution: not_run_hook_recorded` and the call's `tool_origin`, and says
  that the harness does not resume the call, so the agent has to issue it
  again (#2595).
- A flow run that parks on an approval no longer ends `STOPPED` when its
  runner exits: the runner's stop report releases the lease and the run waits
  for the decision. On a private-runner host profile the decision starts a
  fresh run of the task that carries the answer, and the agent is told so when
  it parks instead of being promised its session back (#2598).
- A native command approval raised by the onboarded Claude Code hook inside a
  host-profile flow run is linked to that execution and parks it, so the run
  no longer carries on and publishes while the approval is pending (#2597).
- GitLab feedback binds to the flow's own merge request: the repository
  identity comes from the hook's `project` id instead of the id-less legacy
  `repository` object (#2599).
- A published merge request URL keeps a non-default port, so links to a
  self-hosted GitLab on a custom port open (#2600).

- `preloop policy apply` now records a policy version for every successful
  apply, prints its number, and `preloop policy list` and rollback can use it.
  Previously only an explicit `POST /api/v1/policies/versions` created one
  (#2557).
- `preloop policy diff` and `apply` list every approval workflow or condition
  a file would remove from a tool (`! REMOVES ...`), since a tool entry
  replaces the whole tool. `apply` asks for confirmation on a terminal and
  stops without a terminal unless `--yes` or `PRELOOP_CONFIRM=1` is given.
  `validate` warns about a missing workflow only when a `require_approval`
  condition needs one (#2558).
- `preloop agents onboard "Claude Code"` checks for Node.js before the first
  prompt and in `--dry-run`. When a supported Node.js is installed in a
  known location (Homebrew, common version managers) but is not on PATH, the
  message says so and prints only the PATH fix (#2562).

- Expanded execution log entries keep their state through streamed updates,
  refreshes, status changes and scrolling. Session history and raw transcript
  events also retain explicit expand/collapse choices.
- A manually resized flow prompt keeps its height while typing, leaving the
  field, and refreshing the editor's form state.
- Execution history shows the recorded harness and model instead of the flow's
  current harness. Runs without recorded selection remain unknown; runner leases
  retain the dispatched model after the lease is released.
- Mobile push for runner flow approvals failed with APNs `PayloadTooLarge`
  because the full runner flow snapshot was copied twice into the payload.
  Push now carries only the flow, runner, harness and model, and every
  approval push is trimmed to fit the APNs size limit.
- Runner-proxied local models can load and reason beyond the former 60-second
  silence and 600-second request limits. Server settings now default to 600
  seconds of model silence and 3600 seconds total, capped by the flow's remaining
  budget. Updated runners send liveness keepalives, honor server-provided limits,
  and cancel local work on expiry. Errors name the limit; OSS Helm proxy settings
  and hosted harness client waits accommodate long requests. Upgrade the CLI
  alongside the server for the full fix. See
  [long model requests](docs/guide/runner-local-models.md#long-model-requests).

- The "Allow this flow to run on your runner?" approval now says what it
  allows: the runner and its device (hostname, OS), the harness and model, the
  flow (linked), what triggered the run, the repositories and directory it
  uses, whether it can push or open a pull request, its time limit, and that
  approving covers this run only. The console page, the approvals list, push
  and email notifications and `preloop approvals pending` all show it; the
  runner and execution ids move to a collapsed "Request ids" section.

- A failed or cancelled onboarding removes the agent key, the models and the
  agent that it created in Preloop and restores the local files it changed,
  reporting server and local cleanup separately. Nothing half-made is left.
- Offboarding prints "Offboarded" only for a configuration that no longer
  points at Preloop. A file it could not change is reported as not offboarded.
- A Claude subscription token in `CLAUDE_CODE_OAUTH_TOKEN` (from
  `claude setup-token`) takes precedence over a stored login at import, as it
  does in Claude Code. Offboarding has nothing to write back for it.
- A rejected imported Claude subscription login is not reported as onboarded.
  The output names the store the login was read from, says that it looks
  stale, and gives the command that imports the live one. With
  `--skip-live-validate` and a subscription login, onboarding reports
  "Configured" with the login not verified instead of "Onboarded".

## [1.1.0-rc.3] - 2026-11-26

## [1.1.0-rc.2] - 2026-11-26

### Fixed

- MCP issue tools fetch missing GitHub, GitLab, Jira and Azure Boards issues
  from the tracker when their project is already synced in the caller's
  account, then store them through the scanner. Lookups distinguish missing
  issues from upstream failures and direct pull requests to `get_pull_request`.

## [1.1.0-rc.1] - 2026-11-25

This is a release candidate for testing before 1.1.0. The latest stable release
remains 1.0.2. Install this candidate explicitly with
`curl -fsSL https://preloop.ai/install/cli | PRELOOP_VERSION=1.1.0-rc.1 sh`
or `curl -fsSL 'https://preloop.ai/install/cli?version=1.1.0-rc.1' | sh`.

### Added

- Stronger sign-in with user-verifying passkeys, passkey-only sign-in,
  authenticator TOTP, recovery codes and step-up authentication.
  [#2287](https://github.com/preloop/preloop/pull/2287),
  [#2299](https://github.com/preloop/preloop/pull/2299),
  [#2389](https://github.com/preloop/preloop/pull/2389).
- Model credential lifecycle and status, consumer visibility, and clearer
  credential ownership and rejected-key guidance.
  [#2292](https://github.com/preloop/preloop/pull/2292),
  [#2297](https://github.com/preloop/preloop/pull/2297),
  [#2303](https://github.com/preloop/preloop/pull/2303).
- Shared restricted-CI review flows, platform-posted read-only reviews, manual
  and event-driven publication, evidence gates, and per-project posting scope.
  [#2295](https://github.com/preloop/preloop/pull/2295),
  [#2298](https://github.com/preloop/preloop/pull/2298),
  [#2403](https://github.com/preloop/preloop/pull/2403),
  [#2415](https://github.com/preloop/preloop/pull/2415).
- GitHub event reviews can include fork pull requests when a base-repository
  maintainer applies `preloop-review`. Forks remain excluded by default, and
  restricted CI continues to refuse them.
  [#2487](https://github.com/preloop/preloop/pull/2487).
- Unknown MCP tools can be denied or require approval by default, with an
  account-level approve-once path for newly observed tools.
  [#2340](https://github.com/preloop/preloop/pull/2340),
  [#2346](https://github.com/preloop/preloop/pull/2346).
- Device extension inventory, console approval decisions, content-hash pins,
  `content_changed` and `content_unverified` states, and local or offline
  `preloop agents extensions check` policy checks.
  [#2350](https://github.com/preloop/preloop/pull/2350),
  [#2354](https://github.com/preloop/preloop/pull/2354),
  [#2417](https://github.com/preloop/preloop/pull/2417),
  [#2418](https://github.com/preloop/preloop/pull/2418).
- Reviewable Claude Code extension enforcement bundles and a console
  Enforcement card. Installing the endpoint settings drop-in remains an
  explicit operator step. Inventory or bundle registration does not prove
  endpoint enforcement, and vendor-console delivery remains unverified.
  [#2479](https://github.com/preloop/preloop/pull/2479).
- Azure DevOps trackers and work items, Azure Repos review anchors,
  reviewer identity and vote controls, and first-setup guidance.
  [#2441](https://github.com/preloop/preloop/pull/2441),
  [#2443](https://github.com/preloop/preloop/pull/2443),
  [#2466](https://github.com/preloop/preloop/pull/2466),
  [#2470](https://github.com/preloop/preloop/pull/2470).
- Opted-in hosted OpenCode conversations in Talk, with resume and lifecycle
  controls and DeepSeek Harness support. Linked chat identities can start
  opted-in flows; Microsoft Teams personal chat and Workflows approval
  notices are supported.
  [#2440](https://github.com/preloop/preloop/pull/2440),
  [#2446](https://github.com/preloop/preloop/pull/2446),
  [#2467](https://github.com/preloop/preloop/pull/2467),
  [#2468](https://github.com/preloop/preloop/pull/2468).
- macOS and Windows runner sleep reporting and wake reconnect, optional Mac
  keep-awake while busy, safer offline routing, and native Codex/OpenCode flow destinations on
  personal runners. These destinations do not add remote-session adapters.
  [#2276](https://github.com/preloop/preloop/pull/2276),
  [#2416](https://github.com/preloop/preloop/pull/2416),
  [#2486](https://github.com/preloop/preloop/pull/2486).
- Flow reasoning-effort controls, OpenRouter serving-provider visibility,
  structured-result route warnings, weekly-report links, and a daily CI/QA
  review preset.
  [#2326](https://github.com/preloop/preloop/pull/2326),
  [#2392](https://github.com/preloop/preloop/pull/2392),
  [#2411](https://github.com/preloop/preloop/pull/2411),
  [#2414](https://github.com/preloop/preloop/pull/2414),
  [#2485](https://github.com/preloop/preloop/pull/2485).

### Fixed

- Hosted reviews bind results to the admitted diff and retain inspection and
  completion evidence. Result repair is bounded, stopped runs recover more
  reliably, and Codex tool output has larger limits.
  [#2302](https://github.com/preloop/preloop/pull/2302),
  [#2315](https://github.com/preloop/preloop/pull/2315),
  [#2362](https://github.com/preloop/preloop/pull/2362),
  [#2377](https://github.com/preloop/preloop/pull/2377),
  [#2449](https://github.com/preloop/preloop/pull/2449).
- Review publication preserves finding content and line ranges, reads back
  posted results consistently, waits for evidence to settle, and does not
  retroactively post excluded runs.
  [#2404](https://github.com/preloop/preloop/pull/2404),
  [#2406](https://github.com/preloop/preloop/pull/2406),
  [#2420](https://github.com/preloop/preloop/pull/2420),
  [#2465](https://github.com/preloop/preloop/pull/2465).
- Extension discovery recognizes installed Claude and Codex plugin layouts
  and reports incomplete scopes. Offboarding restores a shared Claude
  subscription credential once across its model-family bindings. Onboarding,
  reconnect and sync preserve the chosen credential store and retain recovery
  information on failure.
  [#2475](https://github.com/preloop/preloop/pull/2475),
  [#2477](https://github.com/preloop/preloop/pull/2477).
- Session scrolling and content search, first-run guidance, operator and
  maintainer navigation, and GitLab merge-request authentication errors are
  clearer. Same-day audit filters and incident exports include the full day.
  [#2421](https://github.com/preloop/preloop/pull/2421),
  [#2432](https://github.com/preloop/preloop/pull/2432),
  [#2476](https://github.com/preloop/preloop/pull/2476),
  [#2478](https://github.com/preloop/preloop/pull/2478),
  [#2480](https://github.com/preloop/preloop/pull/2480),
  [#2481](https://github.com/preloop/preloop/pull/2481),
  [#2482](https://github.com/preloop/preloop/pull/2482),
  [#2483](https://github.com/preloop/preloop/pull/2483).
- Interactive Talk resumes on the correct branch and reports lifecycle states
  consistently. Disabled workspace cloning stays disabled; unspecified
  branches use the repository default.
  [#2451](https://github.com/preloop/preloop/pull/2451),
  [#2458](https://github.com/preloop/preloop/pull/2458),
  [#2460](https://github.com/preloop/preloop/pull/2460).
- Python package normalization no longer exposes non-SemVer client bounds.
  Update checks order release candidates before the corresponding stable
  release. Published installer scripts default to their own release, so a
  version-query download does not silently install latest stable.

- **Changed default: onboarding reports installed extensions.** After
  `preloop agents onboard` sets up at least one agent, it sends the same
  report as `preloop agents discover --report`, once per run. Until now nothing
  about installed extensions left the machine unless `--report` or
  `PRELOOP_DISCOVERY_REPORT=1` asked for it. The review states what is sent
  before you confirm: the names, versions, content hashes, descriptions and
  authors of installed plugins, skills, hooks and commands (with the salted
  machine fingerprint, agent kinds and MCP server counts every report carries),
  followed by their redacted text for review unless the account or the device
  has turned that off. Not sent: paths in clear, MCP server names, URLs or
  arguments, hook arguments, environment values, credential files. Turn it off
  with `--no-report-extensions` or `PRELOOP_DISCOVERY_REPORT=0`; keep the report
  and skip the text with `--no-extension-content`. The default also applies
  under `--yes` and `PRELOOP_CONFIRM=1`. `--unattended` enrollment does not
  send it. A report that fails (for example because the signed-in role lacks
  `report_discovery`) is one line and never fails onboarding. `agents discover`
  itself is unchanged: it reports only with `--report`. See
  `docs/guide/agent-discovery-reporting.md`.
  [#2569](https://github.com/preloop/preloop/issues/2569).
- **CLI output:** the manual step for read-only configuration is one block.
  When `preloop agents onboard` cannot write a file, the review says "manual
  step" for that agent before anything is created, and the hand-over is a step
  line (`>>  <agent>   your turn: 1 file to change`) followed by the file, its
  probable path on the host, the prepared complete file, and the merge block.
  The agent key is printed once, in that block. The environment-variable form,
  the `claude --settings` form and the list of what each does not enable are
  printed by `--explain` and are always in `INSTRUCTIONS.txt` in the saved
  directory. The writability report (container, mount, owner) is reduced to the
  `File:` and `Host:` lines. With several agents the others are set up first
  and the manual steps follow together, numbered, with one wait; such a run now
  exits 3 when a step is still waiting and nothing failed, the status a single
  agent in that state always had (it used to exit 0). The manual removal block
  of `preloop agents offboard` has the same shape. `--resume`, `--cancel`,
  `--manual`, `--manual-output`, `--from-env`, `--settings-file` and the
  pending setup's expiry are unchanged, and the line
  `Waiting for local configuration: <agent> is NOT onboarded yet.` is kept.
  [#2566](https://github.com/preloop/preloop/issues/2566).
- **CLI prompts:** `preloop agents onboard` asks one question for the whole
  run instead of three or four per agent. It works out the plan for every agent
  first, shows it once, and asks `Apply to N agents? [Y/n/c/e]`: Enter applies,
  `n` cancels ("Nothing was changed."), `e` prints everything, `c` changes the
  agents, the options, and on request names and models. The name and model
  questions, the per-agent "Onboard ... now?" question and the questions that
  followed the confirmation are gone from the default path; each has a flag
  (`--agents`, `--name`, `--model`, `--no-model-routing`, `--no-agent-control`,
  `--approvals`, `--report-extensions`, `--runner`, `--explain`, `--plain`).
  The offer at the end of `agents discover` and of `preloop update` is the
  same review. A script that types answers into `agents onboard` on a
  pseudo-terminal needs updating: use `--yes` (or `PRELOOP_CONFIRM=1` without a
  terminal) and the flags. `--yes`, `PRELOOP_CONFIRM=1`, `--dry-run`,
  `--unattended`, the exit statuses and the summary's columns and status words
  are unchanged, a subscription login is still never moved without a person,
  and without a terminal the command now prints the plan before the same
  error. [#2565](https://github.com/preloop/preloop/issues/2565).
- **Installer:** `install-cli.sh` asks one question on a terminal: "Sign in to
  preloop.ai to set up these agents? [Y] sign in, [s] sign up, [u] use a
  self-hosted URL, [n] not now". The separate instance URL question and
  "Onboard discovered agents now?" are gone (the review that follows is that
  question), the agent listing is one line per agent, and sign-in no longer
  asks about the runner, which is a row in the review. Unattended installs
  (`PRELOOP_CONFIRM=1`, or no terminal) behave as before.
- **CLI output:** `preloop agents onboard` prints less by default. Before the
  confirmation each agent is one row (what will be switched on, the model and
  where its credential comes from) followed by the disclosures that need
  consent, at most two lines each: Preloop takes custody of a subscription
  login, and Claude Code stops fetching organisation-managed settings and
  claude.ai connectors while routed. After it, each finished step is one line
  and a short receipt names the status and undo commands. Text is wrapped to
  the terminal width (60 to 100 columns, 80 when unknown), and no colour is
  written when `NO_COLOR` is set, `TERM` is `dumb` or the output is not a
  terminal. The questions asked are unchanged. `--explain` prints the previous
  text in full: the credential custody block, the plan block with its notes,
  and the detailed result after each agent. `--dry-run` output, exit statuses,
  `--json` outputs and the summary table are unchanged, and the lines
  `✓ Onboarded <agent>` and
  `Waiting for local configuration: <agent> is NOT onboarded yet.` are kept.
  Scripts that match other onboarding text should pass `--explain` or use
  `preloop agents status <agent> --json`.
  [#2564](https://github.com/preloop/preloop/issues/2564).
- **API compatibility:** flow reads, writes and presets no longer return
  `webhook_config.webhook_secret`. Rotate a webhook secret to receive its
  value once, then retain it securely. Existing URLs remain valid until
  rotation; reads expose only presence, a hint and rotation time.
  [#2344](https://github.com/preloop/preloop/pull/2344).
- Policy variable references are resolved by the CLI before upload, including
  dry runs and diffs. Missing variables stop upload; `--no-resolve-env`
  preserves references. The API accepts but ignores `resolve_env`.
  [#2348](https://github.com/preloop/preloop/pull/2348).
- Connecting a tracker no longer creates a Delivery Report flow automatically.
  Add one from the preset or use the documented maintenance command. Report
  launch size is bounded, and failures are visible to recipients and operators.
  [#2335](https://github.com/preloop/preloop/pull/2335),
  [#2365](https://github.com/preloop/preloop/pull/2365).
- CI selects affected backend tests with an import graph and isolates serial
  tests; version tags and full runs retain the whole suite.
  [#2442](https://github.com/preloop/preloop/pull/2442),
  [#2484](https://github.com/preloop/preloop/pull/2484).

### Security and upgrade notes

- The console and installer TLS proxy use NGINX 1.30.7 to address HTTP/2
  vulnerabilities CVE-2026-123633 and CVE-2026-123007. Kubernetes ingress
  controllers need a separate patch.
- Console CSP, sensitive-log and tool-evidence masking, shared request
  limiting, and telemetry opt-out handling are hardened. Approval requests
  can hand off after an upstream scope refusal.
  [#2286](https://github.com/preloop/preloop/pull/2286),
  [#2351](https://github.com/preloop/preloop/pull/2351),
  [#2360](https://github.com/preloop/preloop/pull/2360),
  [approval hand-off](https://github.com/preloop/preloop/commit/50cdab45).
- Existing databases must complete their rolling upgrade before running
  `python -m preloop.models.credential_encryption --enable-execution-fingerprints`.
  Before downgrading, run the same module with
  `--restore-execution-fingerprints`. Fresh databases enable protection
  immediately. [#2398](https://github.com/preloop/preloop/pull/2398).
- Existing extension approvals are pinned to the content hashes available at
  upgrade time. Downgrading drops those pins and restores more permissive
  name-based approvals. Back up the database before upgrading.

### Known gaps

- Compose and Helm upgrade acceptance from 1.0.2 is in progress. The existing
  harness covers a 0.17.x baseline and restricts published RC selection to
  1.0.0; it does not establish acceptance for this release pair.
- Credential repair when re-onboarding with a fresh local login remains in
  [#2490](https://github.com/preloop/preloop/pull/2490), which is not included
  in this candidate yet.

## [1.0.2] - 2026-11-12

### Fixed

- console(security): the app shell (`/`, `/console/`, `/login` and every SPA
  route), static assets, `/admin` and `/api/` responses now carry the security
  headers. nginx dropped the server-level headers in every location that set
  its own cache or CORS headers, so only prerendered pages had them (#2278).
  The set is defined once per config (Docker snippet, Helm named template).
  `Referrer-Policy` is now `strict-origin-when-cross-origin`, a
  `Permissions-Policy` is added and the deprecated `X-XSS-Protection` is
  removed. The `Content-Security-Policy` value is unchanged.
- cli, gateway: Claude Code onboarded through Preloop now reaches newly
  released Fable models. On Claude Code 2.1.321 and later (the first build
  with a built-in fable default) with subscription OAuth, onboarding and
  `preloop agents refresh` no longer write the `ANTHROPIC_DEFAULT_FABLE_MODEL`
  pair or a Fable custom model option, so the picker follows Claude Code's own
  newest Fable. Older builds, API-key accounts and `--pin-model-families` keep
  the pair, and refresh now moves it to the newest admitted Fable release and
  warns when a newer one is not admitted. Refresh imports a newer family
  release from the live Anthropic list even when an older one is already in
  the catalog, and appends it to the agent's allowed models when those name an
  older release of the same family. The gateway's allowed-models 403 now names
  the allowed older release and `preloop agents refresh` as the fix.
- ci(release): the Windows Defender release gate no longer fails on detections
  unrelated to our artifacts, such as GitHub's hosted-runner provisioning
  daemon `provjobd.exe` flagged as Trojan:Win32/Gracing.I by signature
  1.463.201.0 ([actions/runner-images#15272](https://github.com/actions/runner-images/issues/15272)).
  Such detections are recorded under `unrelated_detections` and warned.
  Detections touching the release artifacts, their file names or processes
  started from them, and loss of real-time protection still fail. The runner
  setup adds a single exclusion for the runner agent's temp daemon.

### Added

- security: `Strict-Transport-Security` from the console nginx, API and
  gateway on requests that arrived over HTTPS (#2279). Configure with
  `HSTS_ENABLED`, `HSTS_MAX_AGE`, `HSTS_INCLUDE_SUBDOMAINS`, `HSTS_PRELOAD`
  (Helm: `securityHeaders.hsts`). See `docs/operations/tls.md`.

### Behavior changes

- **HSTS is on by default for HTTPS installs.** After upgrading, any install
  served over HTTPS sends `Strict-Transport-Security: max-age=31536000`, and
  browsers then refuse plain HTTP for that host for a year. Set
  `HSTS_ENABLED=false` (Helm `securityHeaders.hsts.enabled=false`) to opt out,
  or a short `HSTS_MAX_AGE` for a first rollout. Plain-HTTP installs are
  unaffected. The API refuses to start, and `helm template` fails, when
  `HSTS_PRELOAD=true` is set without `HSTS_INCLUDE_SUBDOMAINS=true` and a
  `HSTS_MAX_AGE` of at least 31536000.
- **Console referrer and permissions headers.** `Referrer-Policy` changes from
  `no-referrer-when-downgrade` to `strict-origin-when-cross-origin`, so
  cross-origin requests no longer see full console URLs. `Permissions-Policy`
  disables camera, geolocation, payment and USB, and limits the microphone to
  the console's own origin.

## [1.0.1] - 2026-11-09

### Fixed

- `GET /flows/executions/{id}/evidence-status` and the `evidence` block of
  `/result` no longer report `missing` for a run that was closed before its
  final evidence outcome was recorded while the download serves the stored
  pack. With no bound receipt, status now comes from the same evidence record
  the download serves, so status, download and period-export receipts agree
  and CRA CI gating no longer fails such runs. An evidence upload after the
  run has finished is still refused with 409 `artifact_execution_closed`.
  (#2189)
- Pairing a mobile device by QR code no longer fails with 422 when the app
  has no push token yet (a fresh iOS install before notification permission
  is granted). `register-via-token` now accepts a missing, null or blank
  `token`: pairing succeeds and the API key is issued, nothing is stored for
  push, and the response reports `push_registered: false` with a
  `push_error` explaining why. The authenticated `me/register-device`
  endpoint still requires a token. When a device paired without a token
  later registers one with its pairing key, the key is linked to that token
  so unregistering the device revokes it. (#2248)
- MCP OAuth discovery no longer fails with a 500 when an upstream serves
  gzip-compressed metadata or token responses (for example the Pipedrive MCP
  server). A body that cannot be decoded now returns the normal OAuth error
  instead of a 500. ([#2249](https://github.com/preloop/preloop/issues/2249))

- Default self-hosted installs (Docker Compose and Helm, without
  `FLOW_ARTIFACT_DIRECT_UPLOAD`) now sign flow evidence packs. A pack that
  arrives over the legacy Docker/Kubernetes transport is stored in the
  encrypted artifact store and signed with the account key at capture, with
  the same signature format as direct upload, so `preloop evidence verify`
  can check it. No networking change is needed (#2190).

### Upgrade notes

- Evidence packs captured on the legacy transport before this release stay
  unsigned. `GET /api/v1/flows/executions/{id}/evidence-status` now returns
  `signed` on every response, and `unsigned_reason: legacy_transport` on
  those packs; the console evidence view labels them **Unsigned**. Re-run the
  flow if you need a signed pack (#2190).
- Legacy-transport packs captured after the upgrade follow the evidence
  retention (`FLOW_EVIDENCE_RETENTION_HOURS`, 30 days by default) and the
  `FLOW_EVIDENCE_MAX_BYTES` cap, the same as direct upload. Place a legal hold
  on packs you must keep longer. A pack the artifact store refuses is still
  kept on the execution row, unsigned (#2190).

## [1.0.0] - 2026-11-08

### Highlights

Preloop 1.0.0 is the first release under the published
[compatibility policy](docs/compatibility.md): the `/api/v1` REST API, the MCP
endpoint, CLI commands and flags, webhooks and Helm values change only
additively within a minor line, and a removal is deprecated at least one minor
release ahead and ships no earlier than two minors later. The MCP server speaks protocol
`2026-07-28` on the existing URLs and keeps older clients working. Stored
credentials are encrypted at rest, API key scopes are enforced across REST and
MCP, and upgrade acceptance from 0.17 is reproducible on Docker Compose and
Helm. Open source
now includes users, invitations and teams. Your own laptop can be a runner,
with flows and remote sessions on your own agent seat, sleep and wake
reporting and owner-approved sharing. Pull request reviews must be delivered
to count as done, runs that keep failing stop early, and there are no built-in
run ceilings. Preloop Cloud and Enterprise add single sign-on with SCIM
provisioning. The console gains the Delivery Report, a terminal-like session
view, Talk with live streaming, cost per work item and a faster Spend page.

### Breaking changes

- Invitation create, list and detail responses no longer include `token`.
  Deliver acceptance links by email and use the resend endpoint; acceptance
  still takes the token from the emailed link (#2199).
- There are no built-in default run ceilings. A flow runs without a token,
  turn or cost ceiling unless it sets `agent_config.limits` or the operator
  sets `PRELOOP_DEFAULT_MAX_TOTAL_TOKENS`, `PRELOOP_DEFAULT_MAX_TURNS` or
  `PRELOOP_DEFAULT_MAX_USD`. The Pull Request Reviewer preset's own ceilings
  are 100,000,000 tokens and 1000 turns, USD stays at 50 (#2139, #2140).
- A flow's `runner_pool` no longer reaches another member's personal runner
  unless the flow author is its registrant, an account admin, or holds a
  `flows` grant, the same rule as pinning `agent_config.runner_id`. Without the
  RBAC plugin every member is an admin, so routing changes only when roles are
  enabled (#2182).
- `apply` rejects a `sensitive_data` scope that names an unknown server
  instead of silently matching nothing; `skip_missing_servers` turns it into a
  warning (#1994).
- Stored model gateway calls, on sessions and on flow execution logs, keep
  only the messages each call added plus the response, bounded by
  `MODEL_GATEWAY_ACTIVITY_MAX_STORED_BYTES` (default 8 MB). The console
  stitches the conversation back together. An hourly maintenance task compacts
  older rows; flow log compaction is opt-in with
  `FLOW_LOG_GATEWAY_COMPACTION_ENABLED` (#2013, #2041, #2132).
- Scoped API keys keep their scopes through MCP: discovery and reads need
  `mcp:read`, tool calls need `mcp:write` (#2004).

### Added

- **Protocol.** MCP protocol `2026-07-28` on `/mcp` and
  `/mcp/v1` with MCP SDK 2.3 and FastMCP 4, keeping `2024-11-05` through
  `2025-11-25` clients working (#2008). A server-version diagnostic header and
  centralized REST prefixes (#2002, #2053). MCP tool annotations and catalog
  listing metadata (#1969).
- **Users, invitations and teams in open source.** Every active member manages
  the account; roles, owner protection and seat policies come from the
  commercial plugins (#1874). Removing or deactivating a member revokes their
  sessions, tokens, CLI and MCP grants, team memberships, personal keys and
  runners in one transaction, recorded as `access.revoked` (#2150).
- **Single sign-on and SCIM (Cloud and Enterprise).** OIDC and SAML connections,
  verified domains, group to team mapping, tested enforcement and owner
  recovery in the console; SCIM tokens bound to one connection; Helm values
  `sso.enabled`, `sso.publicUrl` and `sso.allowPrivateIssuers`. The login page
  asks for an email first only when single sign-on is configured (#2058,
  #2121, #2122, #2123, #2124, #2125, #2149, #2152, #2161, #2175).
- **Personal runners.** Guide and FAQ for using your machine as a runner,
  linked from the `preloop login` prompt (#2181). Runners report sleep and
  wake and OS idle time (#2195). Runner sharing: grants, per-start owner
  approval and owner notices in the console, on top of new extension points
  and tables (#2171, #2222). Runner-served local models answer Codex Responses
  requests (#2212).
- **Private-runner runs through the gateway.** Codex and Claude Code host runs
  are metered per execution with a signed marker; a run with model output and
  no gateway request fails with `gateway_bypassed` (#2140). Read-only native
  reviews run on private runner Codex profiles (#2130) and on restricted CI
  with a read-only GitHub App clone (#2115, #2127, #2136).
- **Hosted Codex governance.** The Preloop policy hook runs in hosted Codex
  containers, Codex runs as an unprivileged user that cannot change it, and
  approval-required rules park the run on an approval instead of being
  refused (#2141, #2145, #2155, #2165).
- **Approvals pause unattended runs.** A native command that matches a
  `require_approval` rule parks the execution on an approval request and
  resumes with that command allowed once; refusal or expiry fails with
  `approval_denied` or `approval_timeout` (#2137, #2144).
- **Use from my flows.** A subscription owner can let flows they own use their
  Codex or Claude subscription from hosted runs (#2131).
- **Delivery Report.** A flow preset, console collection and report page,
  account policy with per-repository overrides, tracker actions, email
  distribution with recipient management, and reopen requests for measured
  misses (#2026, #2032, #2038, #2039, #2049, #2050, #2059, #2077, #2078, #2079,
  #2081, #2082, #2120, #2170). Agent decisions and a change brief are recorded
  from implementation and review runs (#2030). Copilot coding agent and
  external pull requests enter the pull request record (#2027, #2048).
- **Review delivery check.** A reviewer flow can require that the code host
  accepted its review (`git_clone_config.review_publication.required`); runs
  without a receipt fail with `review_publication_incomplete`. It is a
  per-flow opt-in, never inherited from the preset (#2186, #2207).
- **Repairs when main is red.** Review findings still get a repair turn when
  every failing check also fails on the base commit, and the pull request gets
  one comment saying why the thread stopped (#2187).
- **Sessions.** The Requests tab reads like the terminal, with search and
  Copy as text, and pages long histories 100 turns at a time (#1986, #2055,
  #2230). Session recordings follow the timeline (#1999). One agent state and
  status vocabulary everywhere (#1989).
- **Talk.** Lines go to the session they are typed in, the open turn streams
  live, and the input supports Esc, history, slash commands and Y/N on
  approvals (#1987, #1988, #2051, #2052, #2057). Codex live terminal driver
  over the shared app-server (#1990).
- **Desktops.** Taking control of a desktop view needs another admin's
  approval when one can decide; agents can enable a desktop from the console
  through Agent Control; sessions link to their desktop (#2196, #2197, #2198).
- **Cost.** Cost per work item: spend per issue and pull request, grouped and
  split so nothing is counted twice (#2234). Agent spend totals are stored
  instead of rescanned (#1993, #2043). Atomic prepaid credit purchases and
  allowance-then-credit spending for hosted billing, off by default (#2219,
  #2225). Audited global and per-account entitlement enforcement settings
  (#2220).
- **Sensitive data on stored rows.** `preloop policy apply-stored` and
  `POST /api/v1/policies/sensitive-data/apply-to-stored` apply current rules to
  audit rows, approvals, timelines and the search index without breaking the
  audit chain (#2164).
- **Security.** Stored credentials encrypted at rest, with a column audit in
  `docs/security/credentials-at-rest.md` (#1997, #2153). Operator rotation of
  AI model credentials (#2169). Shared rate limiting for login, token,
  registration, OAuth and public approval endpoints (#2188). Optional artifact
  label scopes across every read path (#2224). Audit intents are atomic with
  approval and policy writes (#1998), and final password and passkey outcomes
  are audited (#2119).
- **Operations.** Retention purge can sweep flow execution log lines and
  account events (#2201). Optional CNPG PgBouncer pooler in Helm (#2168).
  Reproducible Compose and Helm upgrade acceptance (#2007). Release images
  carry SBOMs and provenance attestations, with a release rehearsal run (#2005,
  #2160). `server.json` is published to the MCP registry on release (#2014).
- **Integrations.** Browser adapters discover their runtime session from a
  gateway header and a resolve endpoint (#2194). Upstream MCP requests identify
  Preloop with `User-Agent`, a correlation id and an opt-in instance id
  (#2151). Upstream MCP OAuth connection lifecycle (#2000). Issue text reaches
  issue-triggered flows as data (#2028). Execution snapshots and bounded
  lifecycle streams (#2128). Explicit grants for reusing a completed human
  review (#2129).
- **Weekly reports** run deterministic checks by default; model analysis is
  off by default with an audited per-account override (#2223). Storage and
  routes for the factual weekly exception digest (#2154).
- **Telemetry.** New `gen_ai.client.token.usage` and `preloop.usage.cost`
  metrics, a Gigapipe destination section, and Compose forwards `OTLP_*` to the
  `api` and `gateway` services (#2094).

### Changed

- The daily version check marks check-ins from CI jobs with `metadata.ci: true` so CI runs do not count as installs. Set `PRELOOP_DISABLE_TELEMETRY=true` to send nothing.
- The cost page renders each card as its data arrives, caches closed periods
  on the client and the server, shows work item and issue cost as tabs with a
  full-screen toggle, draws the budget health chart like the Overview spend
  chart, and lists imported usage as titled sessions linked to agents and
  sessions (#2237).
- The Overview Usage box moves the budget counting note into an info tooltip
  (#2171), distinguishes budget usage from spend estimates (#2101), and opens
  the Fleet Map as a full-screen surface (#2074). Fleet Map gains window
  evidence, users scope and pull request state (#1959, #1960, #1972, #1973,
  #2084, #2126).
- Spend, Plan and User detail pages paint progressively with one range control
  per page (#2062). Console times show relative ages (#2060). Agent, Talk,
  tool filter and execution pages work on phones (#2202, #2205).
- `ARCHITECTURE.md` is a short map again, with subsystem chapters under
  `docs/architecture/` (#2191).
- `preloop agents discover` and `status` note that Cursor headless print mode
  fires no `stop` hook, so late operator notes are marked undeliverable (#2192).
- `docker-compose.yml` passes SMTP settings from `.env` to the services that send email, and `.env.example` documents them (#2237).

### Fixed

- The review publication gate no longer switches on for existing reviewer
  flows when the preset catalog refreshes (#2207).
- A run whose model calls keep failing identically stops with
  `repeated_upstream_failure` instead of retrying until its timeout (#2184).
- A run stopped at a run limit keeps `default_limit_reached` or
  `budget_exceeded` even when a later call is refused (#2140).
- The Responses gateway accepts several outputs for one tool call, as Codex
  sends (#2174).
- Subscription logins stay in sync between Claude Code, Codex and the gateway,
  which refreshes 10 minutes before expiry (#2135).
- Stored gateway rows keep the call's own content when they hit the byte cap,
  and payload paging uses a stored size instead of detoasting rows (#2042,
  #2132).
- Generated policies only set `defaults` that `apply` accepts (#1994).
- The execution transcript is read a bounded page at a time (#2183), and the
  execution list, realtime views and detached views no longer race or restart
  (#2203, #2216, #2226).
- Faster agent, Overview and session reads (#1991, #1992, #2009, #2035, #2046,
  #2116, #2200, #2204) and fewer workspace archive reads (#2214, #2227, #2229,
  #2231).
- Migrations run data backfills after the deploy and keep legacy credential
  columns during a rolling upgrade (#2012, #2067). Redundant `api_usage`
  indexes are dropped (#2011).
- Gateway connection holds, pool exhaustion, liveness recovery and the NATS
  lease during maintenance (#2010, #2044, #2056, #2066).
- MCP: legacy JSON-RPC servers connect, failed scans are reported, sessions
  and configuration diagnostics align, and hosted Codex MCP routing works
  (#2097, #2210, #2213).
- Codex: completion outcomes, pinned metadata for custom models and native
  tool counts (#1984, #1985, #2102, #2109). OpenRouter reasoning and output
  caps are kept (#2093).
- Forge pull request state distinguishes merged from closed (#2045, #2080).
- Webhook target policy applies throughout delivery, and role lists are scoped
  to the account (#2003).
- Approval recovery, provider discovery and form feedback (#2215, #2228).
- OTLP model-call span timestamps are UTC-correct (#2094).
- Runner launch errors, duplicate runner logs and partial flow updates
  (#2138); attach teardown (#2233).
- The session-keys index test no longer depends on planner cost ties (#2237).

## [0.17.1] - 2026-10-21

### Added

- **Read-only production access example.** `docs/guide/examples/production-access/`
  gives an incident investigation flow read access to Kubernetes, PostgreSQL and
  Sentry MCP servers with no write path: a ServiceAccount bound to ClusterRole
  `view`, a `SELECT`-only database role, read-scoped Sentry token guidance,
  server settings, scripts that check the credentials, and a policy that denies
  every tool not on each server's read list, including tools a later upstream
  release adds. A test runs write and read calls through the policy simulator
  (#1426).
- **Upstream MCP OAuth connection lifecycle.** Preloop discovers an upstream MCP
  server's protected resource and authorization server, keeps single-use
  authorization state and grants in encrypted storage, and coordinates token
  refresh across workers without replaying a dispatched tool call. The tools
  setup shows each OAuth server's connection state with connect, reconnect,
  cancel and disconnect. Disabling an OAuth server drops its grant. Apply the
  additive `20261110_upstream_mcp_oauth` migration and drain old application
  workers before new OAuth setup or refresh requests; see
  [the lifecycle notes](docs/architecture/upstream-mcp-oauth.md) (#1237).

### Security

- Update aiohttp to 3.14.4 to fix
  [GHSA-2g87-pp6c-29x5](https://osv.dev/GHSA-2g87-pp6c-29x5),
  [GHSA-5wr8-gcqf-gqf3](https://osv.dev/GHSA-5wr8-gcqf-gqf3), and
  [GHSA-494j-54xm-rwp3](https://osv.dev/GHSA-494j-54xm-rwp3).

- Require explicit permissions for account details, MCP OAuth setup, and
  optimization actions in all editions
  ([#1926](https://github.com/preloop/preloop/pull/1926)).

- Scope preset clones, flow model bindings and tool configuration references
  to the caller's account
  ([#1927](https://github.com/preloop/preloop/pull/1927)).
- Model, cost and usage import controls consistently enforce their declared
  permissions on builds without the RBAC plugin
  ([#1928](https://github.com/preloop/preloop/pull/1928)).
- Tracker, organization and project changes enforce their declared permissions
  on builds without the RBAC plugin, including tracker sync, webhook setup and
  readiness policies ([#1929](https://github.com/preloop/preloop/pull/1929)).
- Account, agent, desktop and runner control routes enforce their declared
  permissions on builds without the RBAC plugin
  ([#1933](https://github.com/preloop/preloop/pull/1933)).
- Approval decisions, policy controls, tool configuration and MCP server
  management enforce consistent permissions on builds without the RBAC plugin
  ([#1930](https://github.com/preloop/preloop/pull/1930)).

- Flow and issue lifecycle writes consistently enforce their declared permissions
  on builds without the RBAC plugin, and dependency commits use scoped pairs
  ([#1931](https://github.com/preloop/preloop/pull/1931)).
- Require explicit permissions to share saved session searches and run session
  optimizations, while preserving personal saved searches for viewers
  ([#1932](https://github.com/preloop/preloop/pull/1932)).

- Opening an approval bypass requires `decide_approvals`, and the
  approval-bypass endpoints enforce their permissions on builds without the
  RBAC plugin, matching the other agent-control endpoints
  ([#1915](https://github.com/preloop/preloop/pull/1915)).

## [0.17.0] - 2026-10-19

**Fleet Map** adds a Table | Map view to Device fleet and the bounded,
permission-filtered `GET /api/v1/fleet/map` endpoint. Explore owners, devices,
runners, agents, models and provider credentials, inspect downstream impact,
and find governance gaps with links to existing management pages. The map
shows resources active in the last 30 days by default (5 minutes, 1 hour, 24 hours,
7, 30 or 90 days, or any time; `active_within_minutes` on the endpoint),
refreshes itself so resources join and leave a short window live, lights the connections live model
requests, tool calls and approvals travel, and gives instance administrators a
draggable spatial arrangement, also as a Map alternative to the Overview
inventory table. The spatial map is now a live canvas: people, machines and agents
gather in islands around the models they share, nodes fade in and out with the
window while the view follows the fleet's centre of gravity, live traffic lights
the line it travels and the agent, flow, model or person it starts from (with
optional Bubbles saying what happened), machines hold their agents, nodes carry
their product, model-family and provider logos, and pull and merge requests opened, reviewed and merged show as
counters and live events on each agent, flow and person
(`GET /api/v1/fleet/code-activity`, realtime topic `code_activity`).

Highlights: **Bitbucket Cloud on Copilot host flows** publishes a managed
branch and pull request from a native Copilot host profile and continues
review feedback on the originating runner, while **Bitbucket Data Center 10.2
LTS** arrives as an opt-in tracker with authenticated, replay-safe webhooks
(behind `PRELOOP_BITBUCKET_DC_ENABLED`). **Native restricted CI credentials**
bind a machine identity to one project and hosted flow, set up from the
console, the API or `preloop ci`. **Claude Desktop and Claude apps** can use
the gateway directly, and **budget denials return `429`** on every gateway
router. **Codex** keeps ChatGPT prompt-cache affinity, and an **upstream
Responses WebSocket** relay is available behind `CODEX_UPSTREAM_WEBSOCKET`,
which is off by default. The console **Cost** page gains a **Models tab** and
a daily spend strip, accounts can store **attribute-based access rules** (the
open-source half of ABAC; the evaluator ships in Enterprise), same-named
**MCP tools** resolve first-wins with shadow warnings and an optional
`tool_prefix`, and backend CI runs as **18 duration-balanced shards**.

**Personal runners** (wave 1) put your own machine and your own agent seats
behind Preloop. Sign in with `preloop login` on a terminal, accept the prompt,
and the CLI installs a runner as a background service on Linux, macOS or
Windows. The Runners page then lists the agent harnesses installed on that
machine (Copilot CLI, Cursor CLI, Claude Code, Codex CLI and others) with
their login state, models and governance. Copilot and Cursor flows can route
by harness to a runner whose user is signed in, so they run on that user's
seat and are labelled "Seat (not metered by gateway)" in cost exports. From the
console, **New session** starts a GitHub Copilot CLI session on your own
machine, in a directory you authorized or a fresh checkout of a GitHub or
Bitbucket Cloud repository, after you enabled sessions for Copilot on that
machine. The runner never reads, copies or forwards harness credentials. See
`docs/guide/runners/remote-sessions.md` and the threat model in
`docs/security/personal-runners.md`.

**Prepaid credit** has an append-only ledger, per-purchase lots, and balance
cache in the open-source models. Empty tables do not change allowance
behaviour. Stripe and the purchase UI are not in this tree.
**Browser access for flow agents** is documented in
`docs/guide/flows/browser-access.md`: the egress proxy is the network
boundary, and tool allowlists are not.
The console sidebar scrolls its own menu, so Settings stays reachable
after the page scroller moved to the content area.

### Breaking or behavior changes

- **Hosted Codex image.** The default is the digest-pinned universal image
  `ghcr.io/preloop/preloop-codex-universal@sha256:c6f75840defd44b6a6b187302acf165e245b378844098c8b57442bceee5f5b96`
  (Perl linters, shellcheck, and preloop-preflight included). Helm `agents.codexImage` sets
  `CODEX_IMAGE` on the API and worker pods; leave it empty to keep this
  default. A tag-valued `CODEX_IMAGE` logs one warning at startup.
  `environments/perl` remains for private runners (#1717).
- **Runner upgrade action:** `accept_untagged` defaults to `false` for both new
  and existing runners. To keep sending unpinned flows to existing private
  runners after upgrading, open **Runners** and enable **Untagged jobs** on
  each intended runner. Otherwise auto routing falls back to hosted compute
  (or fails where hosted compute is unavailable). Explicit pool tags, runner
  pins, and native harness/profile selections remain eligible. Upgrade older
  runner CLIs too: an omitted Docker capability is treated as unavailable.
  Native host profiles, including Git-based Copilot publication, do not need Docker.

- Model gateway budget denials return `429` with a provider-shaped body and
  `retry-after` on `/openai/v1`, `/anthropic/v1` and `/gemini/v1beta`,
  instead of `403`. Policy denials stay `403`. Integrations that match `403`
  for budgets must also handle `429`
  ([#1458](https://github.com/preloop/preloop/pull/1458)).
- OAuth `credential_payload` with the wrong keys is rejected with `422` at
  write time instead of being stored and failing later
  ([#1028](https://github.com/preloop/preloop/pull/1028)).
- `agent_config.workspace_snapshots` defaults to `when_dirty`: a clean
  checkout already on the code host stores metadata only. Set `always` for
  the previous behavior or `never` to skip upload
  ([#1464](https://github.com/preloop/preloop/pull/1464)).
- Same-named MCP tools across servers in one account now resolve first-wins
  (oldest active server); later duplicates are marked shadowed unless their
  server sets `tool_prefix`
  ([#1390](https://github.com/preloop/preloop/pull/1390)).

### Security

- The `mcp` SDK is at least 1.30.0 on the 1.x line. Older 1.x releases never
  reclaimed stateful Streamable HTTP sessions, so a client that could reach
  the endpoint could grow process memory without a bound
  ([GHSA-84m7-p3x7-pcfv](https://osv.dev/GHSA-84m7-p3x7-pcfv)).
- Gateway IdP rejection logs no longer include the issuer claim. That claim
  is a slice of the bearer, so the log line now carries the same short
  fingerprint already used for the token (CodeQL
  `py/clear-text-logging-sensitive-data`).
- The Claude sidecar no longer takes a session directory from a raw `cwd` in
  a `send_message`. Persistent flows name an authorized host directory
  instead, which the sidecar checks against `preloop runner dirs`.

- Personal runners have a threat model with numbered controls T1 to T12:
  per-harness opt-in on the host, who may start a session, the host notice,
  workspace containment, short-lived clone credentials, harness credentials
  never touched, mandatory approval hook, limits, kill switch, audit event
  names and revocation. It also states what leaves the machine and what wave 1
  does not stop (an uninstalled or unenrolled machine). See
  `docs/security/personal-runners.md`
  ([#1491](https://github.com/preloop/preloop/pull/1491)).
- WebSocket execution commands now require authentication, the
  `execute_flows` permission, and account ownership.
- Scorecard's Vulnerabilities check no longer reports the scanner image's
  known-vulnerable smoke fixture. Django 2.2.0 and requests 2.19.0 (and the
  urllib3 and idna those pins pull in) are written into the image at build
  time. A committed `requirements.txt` was the whole finding list, because
  Scorecard scans every requirements file in the tree. The offline Trivy
  smoke test still scans that file inside the image.
- Scorecard's vulnerable-dependency list is reduced by moving patched
  transitive locks forward: `undici` 7.29.1 in the ClawHub CI lock, `hono`
  4.13.13 and `fast-uri` 3.1.8 in the Claude plugin, `urllib3` 2.8.0 in the
  build lock, and `virtualenv` 21.14.5 in the lint lock. The Nanobot
  plugin now pins `nanobot-ai` 0.2.1 and calls `OpenAICompatProvider`.
- `brace-expansion` in the Pi harness lock is 5.0.12 (GHSA-6j4f-fj2g-mc7p,
  GHSA-qhr7-859c-m2p7, GHSA-q2hr-2g5m-vwhr). `braces` is a local 3.0.4 patch
  of 3.0.3 with a nesting cap (GHSA-vfj7-8cjw-p6xm); upstream has no later
  release. The CLI no longer requires `golang.org/x/crypto`: scrypt lives
  in-tree, so GO-2026-5932 (`x/crypto/openpgp`) is not in the module graph.
  Reference-only fingerprints for new rows are scrypt; older HMAC-SHA256
  rows still verify.
- The support period stated in SECURITY.md (security updates without charge
  until 31 December 2031, with the release-line table and the
  never-shortened extension rules) is signed off by the release manager as
  of 2026-09-27. The section previously carried a "proposed wording" notice;
  the commitment is no longer a draft.

### Added

- **`preloop agents pause` / `preloop agents resume`.** When the approval
  service is unavailable, pause the native approval hooks locally for a
  limited time (default 1h, maximum 24h; all agents or one) without editing
  agent config files. Paused hooks skip Preloop and defer to the agent's own
  permission prompts, and the pause expires on its own. Fail-closed deny
  messages now lead with this command, and `preloop agents status` shows an
  active pause.

- **Unattended app enrollment.** `preloop agents onboard --unattended` exchanges
  a short-lived single-use authority for per-app MCP credentials and writes
  them into the selected Claude Code, Codex CLI, or Cursor config. Linux
  requires `--target-user`. The authority cannot read account data, call MCP,
  or invoke inference. Application login and runtime validation stay unknown.
  See [Unattended enrollment](docs/guide/cli.md#unattended-enrollment).
- `preloop agents discover --json` includes `mcp_routes` (managed, direct
  remote, direct stdio, unknown, and completeness). Offline inventory apps
  include the same counts plus `controls` for model route, native actions,
  and managed MCP. Offline `verification` stays `unverified` because this
  collector has no stored verification. The fields contain no names,
  endpoints, secrets, or paths. See the [CLI reference](docs/guide/cli.md).
- Persistent flows on Claude Code can run in an authorized host directory
  (`agent_config.workspace`, dirty trees refused unless `allow_dirty`), use the
  flow's Claude model, and wait for the flow timeout instead of a fixed 5
  minute turn. `agent_config.approval_policy` auto-approves the tool calls a
  scheduled persistent run needs, for that execution's session only, and
  records each one as approved by the flow's policy.

- **Install a personal runner at login.** After an interactive
  `preloop login`, the CLI offers to install a runner as a background service
  (systemd user unit, launchd agent or Windows logon scheduled task). The
  default answer is no and a decline is remembered; `preloop login --force`
  asks again and `preloop runner setup` runs the step on demand. The prompt is
  skipped for `--token`, `PRELOOP_TOKEN`, headless login, `--no-runner`,
  `PRELOOP_NO_RUNNER=1`, a non-terminal and an already installed service. The
  runner registers as the hostname with labels `personal`, `os:<goos>` and
  `arch:<goarch>`, and login waits up to 30 seconds for it to come online and
  prints the harnesses it found. A failed install or a slow start never fails
  login and prints `preloop runner setup`.
  `GET /api/v1/users/me` returns `runner_policy` (`optional`, `required`,
  `forbidden`); open source always answers `optional`, and the Enterprise
  runner policy plugin can require or forbid a runner (#1479).
- **Harness inventory on runners.** A runner reports the agent harnesses on its
  host on register and, when the inventory changes, on heartbeat: Copilot CLI
  and Cursor CLI from the binary on `PATH`, Claude Code, Codex CLI, OpenCode,
  Gemini CLI, Claude Desktop and VS Code Copilot from `preloop agents
  discover`. Each entry has login state and source (presence of an env token
  or a stored login, never the value), account host, governance (from the
  Preloop hooks file), billing and models. No credential store is opened. The
  server stores the report in `flow_runners.harness_inventory`, audits
  `runner.harness_inventory_changed`, and shows version and account host only
  to the runner owner and account admins. The Runners page has a Harnesses
  column, and `preloop runner inventory [--refresh] [--json]` prints it.
  `harnesses.<id>.enabled` in `~/.preloop/runner.json` turns a harness off.
  The runner also generates conservative `copilot` and `cursor` host execution
  profiles; a hand-written profile for the same harness wins. The runner
  quickstarts lead with "Harnesses are detected automatically", and
  `docs/guide/agent-discovery-reporting.md` lists the fields
  ([#1492](https://github.com/preloop/preloop/pull/1492),
  [#1518](https://github.com/preloop/preloop/pull/1518)).
- **Route Copilot and Cursor flows by harness.** `agent_config.harness`
  (`copilot_cli` or `cursor_cli`) routes a flow to any eligible runner instead
  of a hand-named host profile: same account, harness enabled and signed in,
  model listed, runner online. `runner_id` pins one runner (only its
  registrant or an account admin may save that); an unpinned flow uses
  runners in its `runner_pool` or registered by an account admin, so a
  member's personal runner only takes flows that name it.
  `harness_fallback` is `queue` (default, fails with `queue_timeout` after
  `harness_queue_timeout_seconds`, default 1800), `fail`, or
  `fallback_server`, which reruns on the server pool with the hosted Codex
  harness and `fallback_model_identifier`. A flow pinned by
  `host_exec_profile` routes exactly as before. New execution columns
  `routing_reason` (`no_runner_with_harness`, `harness_signed_out`,
  `harness_disabled`, `model_not_available`, `runner_offline`,
  `owner_has_no_runner`, `queue_timeout`, `fell_back_to_server`) and
  `billing_mode` (`seat`, `metered`, `unknown`). Per-issue cost rollups and
  CSV/JSON exports gain `billing_mode`, `billing_label`, `seat_run_count` and
  `premium_requests` (new CSV columns are appended last). The flow editor has
  a "Route by harness" switch backed by `GET /api/v1/flows/harness-options`.
  See "Run flows on your team's Copilot seats" in `docs/guide/copilot-cli.md`
  ([#1522](https://github.com/preloop/preloop/pull/1522)).
- **GitHub Copilot CLI remote sessions on a personal runner.** The host user
  turns sessions on per harness with `preloop runner sessions enable
  copilot_cli` (consent text, default no); only the host can enable them, and
  `disable` ends live sessions. Each turn is one `copilot -p` process: turn 1
  uses a runner-minted `--session-id`, later turns `--resume`, always with
  `--no-remote` and `--no-ask-user`, the host profile's tool rules, the
  host-exec environment allowlist (`COPILOT_PROVIDER_*` and
  `COPILOT_ALLOW_ALL` removed) and the Preloop approval hook, which is
  required. The host sees a log line and a desktop notification naming who
  started the session. Limits come from `~/.preloop/runner.json`: 2
  concurrent sessions, 30 minutes idle, 8 hours maximum. Sessions survive a
  websocket reconnect and a runner restart within the idle timeout; an
  offline runner ends them with `runner_offline`. The account kill switch
  (`flows` or `tools`) ends live sessions and refuses new ones. Every step is
  audited as `runner_session.start_requested`, `.started`, `.rejected`,
  `.turn_sent` (length, never the text), `.stop_requested` and `.ended`. Live
  sessions appear in **Sessions**, and `preloop sessions attach` sends a typed
  line as the next turn. Migration `20261011_runner_remote_sessions`
  ([#1523](https://github.com/preloop/preloop/pull/1523)).
- **Workspaces for remote sessions.** The server never names a path on the
  machine. A session uses either an authorized directory, added on the host
  with `preloop runner dirs add|remove|list` and referenced by id, or a fresh
  checkout of a tracker repository. Directories are stored as their realpath
  and checked again on every use; roots, the home directory, credential
  directories (SSH, cloud CLI, harness logins, the Preloop config) and
  symlink or junction escapes are refused with `workspace_not_authorized`,
  and a git tree with uncommitted changes with `workspace_dirty` unless the
  runner owner allows it. A checkout clones into
  `~/.preloop/host-workspaces/sessions/<id>/` with a short-lived credential:
  a GitHub App installation token for that one repository with
  `contents: read`, or the Bitbucket Cloud managed OAuth token. Pasted
  tokens, app passwords and GitLab or Jira trackers are refused with a named
  code. The credential reaches git only through `GIT_ASKPASS` from runner
  memory (a pipe on Unix, a user-only named pipe on Windows), is never
  stored or written to `.git/config`, and its minting is audited as
  `runner_session.checkout_credential_minted` without the token. The
  checkout is deleted when the session ends
  ([#1521](https://github.com/preloop/preloop/pull/1521)).
- **Start a session from the console.** The Sessions page has a **New
  session** button, and so does each runner on the Runners page (not
  ephemeral CI runners; disabled while the runner is offline).
  The dialog picks runner, agent (harnesses that are not ready are shown with
  the reason), model, workspace and first message; on success the new
  session opens in the session view with its live view, notes and approvals.
  Only the runner's owner and account admins may start a session
  (`runner:session_start`; others get `not_runner_owner`). Refusals carry a
  code such as `runner_offline`, `harness_not_enabled_for_sessions`,
  `harness_signed_out`, `max_concurrent_reached` or `turn_in_progress`, shown
  as a sentence. API: `GET /api/v1/runners/{id}/session-options`,
  `POST|GET /api/v1/runners/{id}/sessions`,
  `POST /api/v1/runner-sessions/{id}/turns` and `.../stop`
  ([#1519](https://github.com/preloop/preloop/pull/1519)).
- **Consecutive-failure flow alerts.** A flow emails and pushes its account's
  owners after N failed runs in a row (per-flow
  `notifications.on_failure.alert_after_consecutive_failures`, default 3). The
  streak is the leading run of failures; a success resets it, an operator stop
  is neutral, and an exit-0 run with no output counts as a failure. The alert
  fires once per streak, deduped across replicas, and is best-effort so it
  never changes an execution's terminal status. The console has no control for
  the threshold but preserves a stored value on save (#1421).
- **Transcript evaluation preset.** A scheduled flow (hourly, disabled by
  default) reads the transcripts deposited since its last run with
  `search_artifacts` / `get_artifact`, batches suggestions into one
  `ask_user` question, gates every action behind `request_approval` with
  the transcript excerpt and artifact link, and deposits one labelled
  report artifact. Same-agent mode reads the flow's own runs; cross-agent
  mode needs the `artifact_search.account_scope` grant. The preset picker
  now lists schedule-triggered presets under **Scheduled** with a
  Scheduled chip, and shows a scope note on presets that read artifacts
  (#1106).
- **Native restricted CI setup.** An account administrator can bind a machine
  identity to one project and hosted flow, then issue, rotate and revoke its
  keys and create its completion subscription. Setup is ten authenticated
  `/api/v1/ci-identities` routes, the console Restricted CI page, and
  `preloop ci`. `preloop ci` rejects `--token` and writes a secret only to a
  new private file. Restricted keys stay outside generic REST, MCP, the model
  gateway, WebSockets and the legacy key list (#1316).
- **Managed Bitbucket Cloud connections are consumed end to end.** A tracker
  with `auth_type: managed_oauth` stores no token; the tracker factory,
  scanner, REST and MCP clients, connection and scope testing, feedback reads,
  flow clone credentials and the execution-bound publication credential
  endpoint resolve a fresh access token through the optional provider
  resolver (`managed_oauth_resolver:bitbucket`) before every call, pin the
  API origin, refuse redirects and never fall back to a stale key or an
  anonymous clone. Behind `bitbucket_cloud_oauth` the console offers
  **Connect Bitbucket**, completes the consent callback from an opaque handle,
  shows actor, workspace/repository, real token expiry, connection state and
  granted/missing/unknown capabilities, and offers reconnect/disconnect.
  Pasted tokens remain unmanaged and are never converted; a managed tracker
  rejects a pasted token with 409. Late push and PR creation reuse the
  publication refresh wrapper with the literal `x-token-auth` username
  (#1065).
- **Opt-in Perl toolchain image for Codex.** `environments/perl/Dockerfile`
  extends a digest-pinned Codex-compatible base with `perl`, `cpanm`,
  `perlver`, `perlcritic` and `prove`, and `run-smoke.sh` checks it offline as
  the agent user. Select it with `CODEX_IMAGE` (hosted) or
  `agent_config.image` (private runner). Defaults are unchanged. The project
  fixture image now runs the same shared smoke, which also names a missing
  tool, separates a 5.10 fixture from a newer one and proves `prove` fails on
  a failing test (#1058).
- **Scheduled runs know their time window.** A schedule-triggered run's
  `trigger_event.payload` now carries `previous_scheduled_at` (the previous
  fire time, computed from the schedule definition in its timezone),
  `window: {from, to}` and `last_successful_scheduled_at` (from execution
  history, `null` until a run succeeds). All three are prompt template
  variables, e.g. `{{trigger_event.payload.window.from}}` (#1105).
- **Per-user budgets count API-key traffic.** A call made with an API key a
  user owns now counts toward that user's `user` budget and is blocked by its
  hard limit. Agent traffic keeps counting against the agent's owner only, so
  one call never counts against two users (#1174).
- **Team budget subject reserved for plugins.** `team` joins `subaccount` and
  `subaccounts_total` as a reserved budget subject: the core budget endpoint
  refuses it and the teams plugin serves and enforces it through account hook
  H5, which may now add buckets in the request's own account. The Cost page
  gains a Teams tab and team names on budget rows, shown only when the server
  advertises `team_budgets` and `team_management` (#1174).
- Webhooks: new `agent.onboarded` event (#1161). It fires once per managed-agent
  enrollment, the first time the enrollment is validated, with `outcome`
  `created`, `relinked` or `merged`. The payload names the agent, its owner
  and whether MCP and the model gateway were rewritten; it carries no
  hostname, OS user name, config path or server URL.
- **Governed virtual employees and private chat.** Bounded Codex and Nanobot
  tasks accept durable tracker, signed incident and Discord events. Nanobot
  supports DeepSeek through the model gateway. Slack, Mattermost and Discord
  connections link human identities for scoped inventory/spend questions, approval
  votes, notes and active-session prompts. Private replies recheck access before
  delivery; replay protection and uncertain-effect states avoid blind retries.
  Setup requires the chat migration, a supervised worker and provider credentials;
  Codex employee tasks require the matching execution-scoped CLI hooks.

- **OTLP attribute stability policy.** `docs/guide/otlp-attribute-stability.md`
  lists the stable `preloop.*` span attributes and metrics, the experimental
  `gen_ai.*` names, and the deprecation window for renames (CHANGELOG
  "Telemetry" entry, then both names emitted for at least two minor releases
  or 60 days). A unit test keeps the exporter, the registry and the docs in
  sync.

- **Subscription reconnect without re-onboarding.** `preloop agents reconnect
  "Claude Code"` and `preloop agents reconnect "Codex CLI"` repair provider OAuth
  credentials while preserving enrollment, policy and configuration. Working
  server credentials are preserved during repeated onboarding; credential imports
  serialize with refresh and reject recently consumed tokens. Invalid grants stop
  retrying until re-authorized, and gateway errors distinguish those from transient
  provider failures.

- **Exact digest periods in Cost.** `/console/cost` accepts an
  `account_id`, `start_date` and `end_date` link (UTC, microsecond
  precision) and shows that window without changing the saved preset;
  mismatched or malformed links fetch nothing. Login keeps such return
  paths and rejects non-local ones. Gateway usage CRUD adds full-window
  model and agent rankings with unknown and remainder totals.

- **Session artifacts guide.** `docs/guide/artifacts.md` covers kinds and
  caps, labels, the MCP and REST deposit paths with tested examples, where
  artifacts appear, retention and budget, the standards mapping and every
  error code. The browser agents page now says what the console shows and
  that Playwright MCP `--image-responses omit` yields steps without
  screenshots (#1090).
- **`deposit_artifact` MCP tool.** An agent stores a file, image, transcript
  or text on its own runtime session through the MCP endpoint alone; it
  shows up in the session's artifact list and timeline. Takes one MCP
  content block, answers with a `resource_link` and the artifact descriptor,
  and reports refusals with the same codes as the REST deposit API.
  Default-off: enable it on the Tools page or in a flow's
  `allowed_mcp_tools`. See `docs/architecture/mcp.md` (#1081).
- **`preloop flow trigger --stop-on-interrupt`.** When `--wait` is
  interrupted by SIGINT or SIGTERM, the CLI stops the execution on the
  server (one stop request), prints the execution id and final status, and
  exits 130 or 143. A run that already finished is reported, not stopped,
  and the whole sequence fits in 5 seconds. On by default when stdin is not a TTY, so a cancelled
  CI job no longer leaves its run going; off in a terminal. See
  `docs/guide/flows/ci-trigger.md` (#1032).
- Merging or closing a pull request (GitHub, GitLab or Bitbucket) stops
  every execution still working on it: queued, running, parked, and runs a
  comment on the request resumed. The stop goes through the same code as
  the console's Stop button, runs whether or not a flow subscribes to the
  merge, and is a no-op when nothing is bound. Flows that trigger on
  `pull_request_merged`/`pull_request_closed` (or the merge request
  equivalents) are left alone and still start. The execution records why
  in `stop_reason` and `stop_source` (`pr_merged`, `pr_closed`), the
  console shows the reason on the execution page, and each stop is logged
  as a `flow_execution_stopped_for_pull_request` event (#1032).
- `webhook_config.supersede_on_update` (default off): when a pull or merge
  request gets a new head, the flow's run on the older head is stopped
  (`stop_source` `pr_superseded`) before the run for the new head starts.
  The Pull Request Reviewer preset sets it. Existing flows cloned from the
  preset keep their current behaviour until the flag is set on them (#1032).
- The MCP firewall derives a `browser_step` activity from each proxied
  Playwright MCP (`@playwright/mcp`) `browser_*` tool call on a runtime
  session, with no adapter on the agent side. The step joins the
  `tool_call` row through the correlation id, the image returned by
  `browser_take_screenshot` becomes the step's screenshot artifact under
  the API's size, type and budget rules, and typed text, pressed keys and
  selected values are never copied. What the agent receives does not
  change. `MCP_PLAYWRIGHT_DERIVE_BROWSER_STEPS=false` turns it off. (#885)
- Persistent runners can be deleted and have their token rotated.
  `DELETE /api/v1/runners/{runner_id}` refuses with 409 while the runner holds
  an execution; `?force=true` halts those executions and deletes it anyway.
  `POST /api/v1/runners/{runner_id}/token` returns a new token once and the
  old one is rejected at once. Both disconnect the live runner. The CLI adds
  `preloop runner rotate-token` and `preloop runner disable --delete
  [--force]`, and the Runners console page has Rotate token and Delete
  actions.

- Schema for account hierarchies (#986): accounts carry a parent, root,
  materialized path and depth (every existing account becomes a root, depth
  is capped at 1 for now); a `person` table links the `user` rows (one per
  account membership) of one human; plus account access grants, resource
  shares with a materialized recipient table, resource tags, tag key policies
  and access rules. Tables and columns only, no endpoints yet. Existing users
  are backfilled onto persons: rows with the same verified email share one
  (at most one row per account), every other row gets its own. Upgrade note:
  two revisions touch every `user` row. `20260928_person_backfill` links rows
  with row locks only, so reads and new sign-ups continue, but an update to an
  existing `user` row (a login records `last_login`) waits until it commits.
  `20260928_person_constraints` then holds an exclusive lock on `user` across
  the NOT NULL scan, two foreign key and two check validations and two index
  builds, and every query on `user` waits while it runs. Measured on one
  million `user` rows (local Postgres 16): the backfill took 40 to 57 s, the
  locked revision 2 to 3 s. Both grow with the row count. On a large `user`
  table, or where those stalls are not acceptable, drain the API first (see
  "When to drain the API first" in `docs/operations/schema-migrations.md`).
- **Revoke one CLI login.** Each `preloop auth login` records a
  `cli_session` row and its JWTs carry the row id (`sid`); the refresh
  token also carries a `jti` that rotates with the row, so a refresh token
  that was already used is rejected. `POST /oauth/revoke` with a CLI access
  or refresh token now revokes that login (both tokens stop working) and
  returns `revoked` truthfully. `preloop auth logout` calls it before
  clearing local credentials. `GET /api/v1/auth/sessions/cli` and
  `DELETE /api/v1/auth/sessions/cli/{id}` (CLI: `preloop auth sessions
  list` and `revoke <id>`) list and revoke logins. `POST /auth/refresh` no
  longer accepts a CLI session refresh token. CLI tokens from before this
  change move onto a session the next time they refresh (#839).
- Provider onboarding guides for Amazon Bedrock and Azure OpenAI
  (`docs/guide/providers/`): console steps, credential fields, minimum IAM
  policy or Azure role, a first gateway request, Cost page pricing, and common
  errors. `preloop models smoke <model-alias>` sends one small chat completion
  through the gateway and prints status, latency, tokens and the usage row id.
  Non-streaming gateway responses now carry an `X-Preloop-Usage-Id` header.
- Azure OpenAI is selectable in **Add model** with a deployment name, an
  **API version** and a **Base model (for pricing)**. The gateway now sends the
  resource root and api-version to Azure (a pasted deployment URL or
  `/openai/v1` URL is reduced to the resource root), and a deployment or a
  Bedrock inference profile ARN is priced from
  `meta_data.provider_runtime.base_model` when set.
- The Codex permission hook now pulls Preloop's rotated ChatGPT login back
  into the local `auth.json` (atomic write) or the macOS Keychain, so a laptop
  and Preloop sharing one Codex OAuth grant stop revoking each other. A
  token-free `GET /api/v1/ai-models/{model_id}/credentials/marker` reports
  when Preloop's copy is newer; the export response gains `last_refresh`.
  When both copies changed, the later `last_refresh` wins. `preloop agents
  sync-credentials "Codex CLI"` reconciles in both directions and prints which
  direction ran. A pull is refused unless the local login and Preloop's copy
  name the same ChatGPT account. A single holder stays the recommendation for
  headless hosts.

- Extension hooks for account hierarchy in `preloop.plugins.account_hooks`:
  a login row selector, a revoke fan-out for "sign out everywhere", a
  visibility provider for models, MCP servers, managed agents, flows and
  runners owned by another account, one `authorize(ctx, action, resource)`
  decision consulted by `require_permission`, gateway model access, tool
  policy, runner dispatch and list endpoints, extra budget policies and spend
  buckets, inherited kill switch scopes, a billing account resolver, and an
  `account_ids` list on the gateway usage summaries. Every hook is a no-op
  until a plugin registers it, and adds no query when unset.
- Copilot and Cursor host execution profiles can run review and
  implementation flows. A profile that sets `allow_checkout` clones the
  flow's repositories into the run directory at the pinned commit, with a
  per-repository read credential that is sent only over https (or to a
  loopback tracker) and never stored in the lease or the clone. Flows with MCP tools get a per-run `preloop-flow` MCP server whose
  token is scoped to the execution and revoked at completion, so a PR
  Reviewer can read the diff and post its review. The usage hook links the
  CLI session and its events to the flow execution, Copilot premium
  requests are stored as a subscription row, and the execution page shows
  "N premium requests, not metered by the gateway" with the linked
  sessions (`GET /api/v1/flows/executions/{id}/host-sessions`). Pull request
  creation and clone setup commands stay refused on host profiles.

- A Jira project can be bound to a GitHub or GitLab repository
  (`git_clone_config.repository_bindings` on a flow, or
  `settings.repository_bindings` on the Jira project). A Jira-triggered flow
  with git clone enabled clones that repository with the code host's
  credential and writes the opened pull request back to the issue as a
  comment and a remote link. See
  `docs/guide/flows/jira-repository-binding.md`.

- Jira `jira:issue_updated` deliveries now also start flows subscribed to
  Issue Labeled, Issue Unlabeled and Issue Status Changed, derived from the
  changelog. `trigger_config.status_to` matches the new status. Flows
  subscribed to Issue Updated keep firing on every edit, including label
  and status edits, and their `labels` condition still reads the issue's
  labels.

- The flow form edits Review instructions for the Pull Request Reviewer, and
  for any prompt that references `flow.review_instructions`. The flow page
  shows the text when it is set. The reviewer prompt still keeps the first
  16 KiB.

- The environment image (`environments/preloop/Dockerfile`) runs the backend
  and frontend tests offline. `/opt/preloop-tests` now installs the backend
  lock (`.github/requirements/app-dev.txt`, hash-pinned, the same set as the
  CI backend shards) instead of a separate tooling list. `preloop-pytest`
  runs pytest from a checkout, starting a throwaway PostgreSQL with pgvector
  0.8.6 when `DATABASE_URL` is unset, and keeps agent tokens away from the
  tests. `preloop-frontend-deps` copies a prebuilt `frontend/node_modules`.
  The Pull Request Reviewer runs the test files a PR touches when these
  runners are present. The image grows from 1.07 GB to 1.52 GB compressed.
- A Copilot coverage matrix (`docs/guide/copilot.md`) states, for each
  Copilot surface, whether MCP tool calls are governed, whether model
  calls are metered, whether hooks record a session, and whether spend
  is gateway usage or the premium-request import.
- Private runners on Windows and macOS run host execution profiles (Cursor,
  Copilot CLI) end to end. The runner finds `cursor-agent` and `copilot`
  through per-OS locations (`%APPDATA%\npm`, `%USERPROFILE%\.copilot`,
  Homebrew and npm global paths), unwraps npm `.cmd` shims to `node.exe` so
  prompts never pass through `cmd.exe`, enforces Windows command-line limits
  with named errors, and kills the whole process tree on halt (`taskkill
  /T`). `preloop runner enable` installs a logon scheduled task on Windows
  and a launchd agent on macOS, both running as the user with output in
  `~/.preloop/runner.log`; `install`/`uninstall` are accepted aliases. Host
  jobs now start from an allowlisted environment (system baseline, the
  harness's own variables, plus profile `pass_env` names) instead of the
  operator's full environment, `workspace_root` is optional (defaulting to
  `~/.preloop/host-workspaces`), and Copilot hook entries use `powershell`
  on Windows. See `docs/guide/runners/quickstart-windows.md` and
  `quickstart-macos.md`.

- Semantic search settings on the Sessions page: a card to opt the account in
  to embedding its session content, name the model and endpoint, choose
  `summaries_only` or `full` (with the storage cost of each), and set the
  daily cap, with corpus progress and the last degraded reason shown. A viewer
  sees it read-only; saving needs `manage_budgets`. The `semantic_not_enabled`
  search notice links to it. `PUT /api/v1/runtime-sessions/settings/embedding`
  now takes `enabled`, `daily_cap_usd`, `provider`, `model_identifier` and
  `base_url` alongside `scope`, and its read carries the deployment default
  cap, the kill switch state and corpus progress.
- The environment image (`environments/preloop/Dockerfile`) installs the
  distro Perl toolchain: `perl`, `cpanminus`, `perlver`
  (`Perl::MinimumVersion`), `perlcritic`, and `prove`. The default hosted
  reviewer sandbox remains `ghcr.io/openai/codex-universal` and still does
  not include Perl. A private runner installs the linter with
  `cpanm Perl::MinimumVersion`.

- Cost per issue (`/console/cost/by-issue`, linked from the Cost page) rolls
  agent cost, tokens and run counts up to each tracker issue across flows, with
  the first event to PR opened, PR opened to approved, and approved to merged
  times in hours. Filters by period, project and flow; per-project and per-flow
  summaries are sums of the issue rows; runs that cannot be tied to exactly one
  issue are shown as unassigned. CSV and JSON export under
  `/api/v1/cost/by-issue/export`, and `/api/v1/cost/by-issue/rebuild` backfills
  earlier runs. Per-flow cost charts are unchanged.

- Cost per issue shows the tracker's own estimate next to the agent cost:
  Jira Original Estimate, GitLab time estimate, or a configured story points
  field or estimate label (tracker `meta_data.issue_estimate`). It is read
  from the tracker only and stays empty when the tracker has none. The CSV
  and JSON exports gain `estimate_hours`, `estimate_points`, their sources
  and `pr_opened_at_source`. The unassigned bucket now lists its runs
  (`/api/v1/cost/by-issue/unassigned/executions`), and a scheduled rebuild
  (`ISSUE_COST_REBUILD_*` settings, on by default, hourly over the last 72
  hours) records runs whose terminal hook did not.

- Spend outlier alerts on the Attention page: a developer whose UTC-day spend
  is a multiple of their 28-day median, whose spend is mostly one top-tier
  model two days running, or a session over a cost threshold. Each alert fires
  once, is dismissable with the existing dismissals, and comes back on a new
  day that still matches. Thresholds are per account
  (`/api/v1/attention/spend-outliers/settings`), and the weekly digest can
  list the week's findings with dismissed ones marked.

- The Cost page has a Copilot tab that imports GitHub Copilot seats, daily
  premium-request spend per developer and model, and per-user usage metrics
  from GitHub once a day. The operator enters the seat price. The figures are
  marked "Not metered by the gateway" and never count toward gateway usage,
  budgets or quota. See `docs/guide/copilot-usage-import.md`.
- Flows can run GitHub Copilot CLI on a private runner as a host execution
  profile (agent type `copilot`, profile `"executable": "copilot"`). The run
  uses the runner user's Copilot login and seat, keeps the profile's
  `allow_tools` / `deny_tools` rules, requires the Preloop approval hook for
  `allow_all_tools`, and succeeds only on one Copilot `result` event with exit
  code 0. Host runs are marked "Not gateway metered" on the execution page.
  Missing login and a model the seat does not offer fail with named errors.
- The Pull Request Reviewer reads `.preloop/review-policy.md` in full and
  treats it as blocking rules. The same text can live on the flow as
  `review_instructions` when the repository cannot commit that file
  (`{{flow.review_instructions}}`). A declared version linter runs when
  matching files change. Perl defaults to `perlver --blame`
  (`Perl::MinimumVersion`) and the review says the linter was unavailable
  when the sandbox has no perl.

- The execution page Report tab reads one evidence-pack member at a time
  (`GET /api/v1/flows/executions/{id}/evidence/members`) and shows the report,
  findings and register. A verdict or findings summary on the run appears in
  the header strip and links to that tab. Members above 8 MiB stay on the
  full pack download.

- The console Settings > Records page shows audit chain status and
  verification, signing keys, retention, legal holds, and signed period
  exports. The audit timeline links to that page and marks a row sealed only
  when the row already carries a chain sequence. A flow execution shows its
  evidence pack. Approvals and runtime sessions can place or release a legal
  hold.

- `python -m preloop.cra measure` prints the platform's NTIA minimum-elements
  measurement for one or more CycloneDX or SPDX JSON files. SBOM Verify and
  Release Security Audit copy `passed` and `missing` from that object.
  Persisted SBOM and release audits carry the same object as
  `minimum_elements_measured` (on `sbom_audit` for a release audit).

- Plain console API keys can opt into a runtime session by sending
  `X-Preloop-Session-Id` on a gateway request. Vendor session headers and
  body-level ids still require a runtime principal, and a request with no
  valid header records usage without creating a session. Refs #912.
- `FLOW_EVIDENCE_LOG_PLAINTEXT` (default true) keeps today's Kubernetes
  behavior: without a direct-upload token, `result.json`, the evidence pack,
  and the workspace snapshot are still written to the pod log as base64.
  Set it false, and use direct upload, when those bytes must not be in pod
  logs. If plaintext is off and an execution has no upload token, the
  wrapper fails closed: no artifact bytes, and an evidence receipt of
  `failed` / `plaintext_disabled`. Encrypted log transport remains a
  separate decision in #268.

- `preloop agents install-runtime --desktop` installs a loopback-only headless
  desktop (Xvfb on `:99`, x11vnc on `127.0.0.1:5900`, Chromium) and exports
  `DISPLAY=:99`. `POST /api/v1/agent-deployments` accepts `desktop` and reports
  `installed`, `failed`, or `skipped` without failing a runtime that already
  validated. Non-root users install packages with `sudo -n`. The VNC password
  is passed only to `x11vnc -storepasswd` (briefly visible to other local
  users; VNC DES keeps the first 8 characters) and is not written elsewhere.

- **Sandbox runtime and node placement for agent pods.** Helm gains
  `agentExecution.runtimeClassName`, `agentExecution.nodeSelector` and
  `agentExecution.tolerations` (all empty by default) so agent Jobs and the
  hosted publication verifier run under a stronger runtime (Kata
  Containers, gVisor, Firecracker) and on the node pool that provides it.
  Malformed or Kubernetes-invalid values are ignored so a typo cannot stop
  an agent from starting (#1076).

### Changed

- **`preloop agents onboard "Claude Desktop"` is the full onboarding.** It
  adds the MCP bridge as before and then offers to install Desktop's direct
  model route into this device's managed configuration (macOS managed
  preferences via `sudo install`, `/etc/claude-desktop/managed-settings.json`
  on Linux, machine policy via `reg import` on Windows), after naming the
  destination in the preview and asking once. The credential helper's cache
  is pre-seeded with the managed agent's credential so Desktop traffic is
  attributed to the Claude Desktop agent. A managed configuration that is not
  this Preloop's is never touched; declining or a failed privilege escalation
  leaves the file staged under `~/.preloop/agents/claude-desktop/` with the
  install command. Offboarding removes what onboarding installed. A routed
  Desktop now reports `fully_onboarded`; `--model-route` keeps printing the
  configuration for an MDM.
- **Agents see their own models, not the whole account.** A managed agent's
  gateway credential is now offered exactly its configured models: the
  explicit allowlist under the agent's *Models & spend* when one is set,
  otherwise the models its onboarding bound plus the siblings the gateway
  registered for it. Account-wide BYOK and hosted models no longer appear in
  `GET /openai/v1/models` (the Anthropic listing already filtered by
  allowlist) or in the `model_not_authorized` enumeration just because they
  exist, and a request for one is a `400` that says the model is not
  configured for this agent. Agents with no configured models, plain API
  keys and console user tokens keep seeing the full inventory. The console's
  *Models & spend* status line describes the configured-models default
  instead of claiming every model is allowed.
- **Backend CI is eighteen shards, each aimed under seven minutes.**
  Durations from a green main run balance `duration_based_chunks`. A shard
  reuses Postgres on `127.0.0.1:5432` when it is already up and only creates
  a database; otherwise it starts `pgvector/pgvector:pg16`. Self-hosted
  setup is `.github/self-hosted-runners.md`.

- **Breaking for integrators that match `403`:** model gateway budget
  denials now return `429` on every router (`/openai/v1`, `/anthropic/v1`,
  `/gemini/v1beta`), with a provider-shaped body (`billing_error`,
  `insufficient_quota` with `preloop_code`, or `RESOURCE_EXHAUSTED`), an
  integer `retry-after` (seconds to the budget window reset, 3600 when
  unknown) and `x-should-retry: false`. Policy denials (kill switch, model
  allowlist, model authorization, content policy) stay `403`. The CLI live
  check, runtime failure categories, stream recovery and the rate limit
  report classify the budget `429` as budget, not as an upstream rate limit.
  See "Status codes" in the model gateway guide (#1447).

- Renamed tracker built-in `search` to `search_issues`. The legacy name `search`
  is retained as a deprecated alias (disabled by default on fresh accounts,
  available when explicitly referenced by a flow allow-list or policy) and will
  be removed in 0.18.0 (#1044).
- Reduced `search_sessions` description and schema to under 250 tokens (was 633
  tokens), preserving model context budget during tool definitions (#1044).
- **Console: Shoelace assets ship with the console.** The theme
  stylesheets, autoloader, lazily loaded components and icons are served
  from `/vendor/shoelace/` on the console's own origin instead of a public
  CDN. Air-gapped and egress-restricted installs now render styled, and the
  themed components match the bundled Shoelace version.
- **Approval and invitation pages need no CDN.** The public pages behind
  approval links (email, Slack, mobile) and invitation links loaded Shoelace
  from a CDN and broke on air-gapped installs. They are now self-contained
  HTML with inline styles and icons, with the same behaviour.
- **Console: navigation.** Settings is grouped (Account, People & access,
  Developers, Personal); the kill switch is a top-level Emergency item; the
  Account page is reachable on every edition; browser tabs are named after
  the page; detail pages keep their nav highlight; unknown console URLs show
  the 404 inside the console; and a "Skip to content" link and an operable
  sidebar toggle were added.
- **Console: one vocabulary.** Rule actions, approval outcomes and run
  statuses use the same labels and colours on every page ("Require
  approval" is amber everywhere; a reviewer's denial and a policy block are
  told apart).

- `webhook_config.webhook_secret` is optional in the flow API, so a flow
  triggered by tracker events can carry `webhook_config` for
  `supersede_on_update` alone. An update that sends `webhook_config`
  without the secret keeps the stored one, and creating a webhook flow keeps
  the other `webhook_config` keys next to the generated secret. The console
  treats a flow as a webhook flow only when it has a secret (#1032).
- The flow execution stop command lives in
  `preloop.services.flow_execution_stop`, shared by the endpoint and the
  pull request stops. Stopping an execution that already ended now answers
  `{"status": "not_running", "execution_status": ...}` and leaves the row
  as it was; it used to overwrite a finished run with STOPPED. A second stop
  of a stopped execution still answers `{"status": "stopped"}` (#1032).
- Release security audit verdicts: pass means: minimum elements passed, gate
  passed, no open (non-VEX-closed) findings, no failed cross-checks, no
  gap/partial register items. A finding closed by a valid VEX statement
  (`not_affected` with a recognised justification, or `fixed`, plus a
  statement id) stays in the findings ledger and the evidence pack, is counted
  in `vuln_scan.closed_by_vex`, and no longer holds a clean audit at
  `pass_with_findings`. A cross-check skipped because its input was not
  delivered names that input in `missing_input` and is listed in
  `limitations[]` instead of holding the verdict; a check that ran and failed
  still holds it. `gap` and `partial` register items hold it, `declared` items
  do not. The platform derives `closed_by_vex` and `limitations` at persist,
  stamps them on `drift`, and recomputes the overall verdict with a recorded
  correction in either direction: down by one step at most, and never away
  from `fail` when the gate, SBOM validity or minimum elements failed.

- API keys whose scopes are all `mcp:*` (flow execution, runtime session and
  managed agent credentials) are limited to MCP and the runtime routes that
  check their own credentials. Other REST routes answer 403 with
  `detail.code` `api_key_scope_denied`, and console WebSockets refuse them. A
  flow execution key also stops authenticating on REST, MCP and the model
  gateway once its execution has finished (the browser-step flush and the
  agent control and note pull routes keep accepting it until revocation or
  expiry). `API_KEY_SCOPE_ENFORCEMENT=audit` logs
  instead of refusing, and `off` turns the check off. Personal API keys are
  unchanged.

- `aiosmtplib` is no longer a core dependency (nothing imported it).
  `maxminddb` and `user-agents` moved from the core dependency list to a new
  `ee` extra, since only the Enterprise Edition growth plugin uses them. The
  hash-pinned locks no longer carry these packages or `ua-parser`. Builds
  that need them install `".[ee]"`.

- The console's browser error reporting reads its Sentry DSN from
  `VITE_SENTRY_DSN` at build time and is off when the variable is unset. The
  repository no longer contains a DSN. The frontend Docker image accepts it
  as a build argument.

- The console execution page paints as soon as the execution row loads.
  Logs, flow, metrics and model calls then load side by side into their own
  sections, and a failed one no longer holds up the rest. The first
  model-call read asks for the newest 500 calls only. The run totals still
  come from the execution row and metrics, and the timeline offers the
  earlier calls. `GET /api/v1/flows/executions/{id}/gateway-events` accepts
  `model_calls_only` and returns `has_more`. The execution detail response
  now carries `flow_name`. A new index on `flow_execution_log`
  (`execution_id`, `log_type`, `timestamp`) serves the filtered read.

- At persist, a `minimum_elements.passed: true` claim is replaced when the
  delivered SBOM bytes are missing elements, and the agent's claim is kept
  on `verdict_corrected`. The verdict floor then moves the label to `fail`.
  An agent who already failed minimum elements keeps that claim. When
  `counts_by_severity` is the only contract failure, it is recomputed from
  the findings list and recorded per key. A run is never made less severe.

- One-year usage summaries aggregate session and model totals before joining
  session, agent, flow, and principal labels, and hash the daily series by
  materialized day bucket. Per-user windows use
  `ix_api_usage_account_principal_id_ts`. Replay exclusion, retry handling, and
  the breakdown limit are unchanged. Refs #914.

### Fixed

- Policy model I/O hints distinguish provider model names from Preloop UUIDs.
  Approval lists expire overdue requests on read, retaining their deadline as
  resolution time. Execution headlines prefer terminal causes, native tool
  events retain call IDs across replay, and persistent Agent Control runs expose
  command progress and tracking-session navigation. Refs #1786, #1787, #1681,
  and #1675.

- A feedback continuation no longer force-pushes a reviewed pull request
  when the resume rebase leaves HEAD unchanged. `--force-with-lease` is
  used only after that rebase moves HEAD. An amended or squashed tip is
  refused and written to `evidence/push-refused-<repo>.txt`. Each
  repository has its own marker, so one checkout cannot force-push or
  block another. The continuation prompt says to add commits on top of
  the published history
  ([#1659](https://github.com/preloop/preloop/issues/1659)).

- The Claude sidecar reports a turn that ends on an error result (such as an
  API error) as a failed command right away, instead of leaving the flow
  execution running until its timeout. A timed-out turn now stops the session
  and its Claude Code child. The bundled Agent SDK moves to 0.3.296, a newer
  `claude` on PATH (or `claude_executable`) is used when present, and each
  turn logs the binary and version it ran.

- **Console requests (#1590, #1591, #1593, #1586, #1588)**: pages ask each
  question once. The kill switch is one shared poll for the banner and the
  Emergency page, a write from the tab stops later reads from joining an
  older one, the plan page hands its plan-change options to the comparison
  card, the price list is read once per page, the flow form takes the agents
  the flow page just read, the invite dialog reads teams and roles only when
  it opens, the model pages skip the reload that the socket's first sign-in
  triggered, a refused realtime subscription is no longer delivered as news,
  and the CI capabilities read is shared. The Overview reads its audit
  figures and exceptions in one `GET /audit-logs/overview` (Enterprise)
  started with the fold. The execution page reads the newest 200 log lines
  without model call rows (`exclude_model_calls`), sends each line once, and
  draws the newest 60 timeline rows; metadata-only gateway events leave out
  request and response bodies. The model page opens no session by itself,
  and a session opens with its latest 50 turns (`/activity?limit`). Session
  and agent pages ask for online desktops only when `/features` reports
  `desktop_views`, and the duplicate check calls the default model at its
  own endpoint instead of api.openai.com.

- **Re-onboarding no longer strands gateway-registered subscription models.**
  Picking a model in Codex CLI's or Claude Code's own picker makes the
  gateway register a sibling row on the agent's subscription-OAuth secret and
  bind it to the agent. `preloop agents onboard` then replaced the agent's
  binding set with the onboarded model only, and the next request for the
  sibling was refused with `400 model_not_authorized` ("bound to another
  agent's subscription credentials") although nothing else held it. The
  binding replacement now keeps autoregistered siblings that share a
  credential secret with the new set, and the gateway re-binds a stranded
  same-secret sibling (reactivating the slot, never duplicating the row)
  before it considers refusing. A bound row on a different secret still gets
  the 400 unless the principal holds its own subscription template, in which
  case it registers its own sibling as before.
- **Windows runner runs as a per-user logon task without elevation**
  (#1513): `preloop runner enable` (and the login prompt) register the task
  from an XML definition with a logon trigger scoped to the user and an
  interactive, least-privilege principal, which a standard account may
  create; the "open an elevated PowerShell" step is gone. The definition
  drops the `schtasks` defaults that stopped the runner after 72 hours or
  on battery power, keeps it running while the screen is locked, and ends
  it at sign-out (the runner reports offline). Task names carry the user
  (`PreloopRunner-<user>`) so a second user on the machine gets a separate
  task and runner identity; a 0.17.0 task is still found and upgraded. A
  refused registration names the cause (`task_creation_prohibited_by_policy`
  with the Group Policy key, `task_creation_denied` with the `schtasks`
  command an administrator can run for the user,
  `task_scheduler_unavailable`), and `preloop runner status` prints the
  context the runner runs in. Harness binaries are resolved explicitly under
  the task's registry `PATH`: npm global, winget links, pnpm, Volta, the
  Copilot standalone install, `~/.local/bin`, scoop, and
  `%ProgramFiles%\nodejs` / `%NVM_SYMLINK%` for the `node.exe` that
  unwraps npm shims.
- **Checkpoint failures name the HTTP status and reason** (#1331): a refused
  workspace capture, restore or evidence upload used to log only
  `PRELOOP_CHECKPOINT failed HTTPError`. The marker now carries
  `status=<code> detail=<reason> op=<capture|restore|evidence>`, read from a
  bounded slice of the API's JSON error body (`detail=not_json` for a proxy
  error page), never the URL, token or body. Each refused artifact PUT also
  writes a `flow_artifact_rejected` audit row, so a hosted refusal can be
  diagnosed without ingress access logs. Reported by Alex J Lennon, Dynamic
  Devices (@ajlennon).

- **The console audit list keeps rendering under a steady live-event stream.**
  Every websocket `audit` event restarted a full-page spinner load, so on an
  account with continuous agent traffic `/console/audit` never settled and a
  slow `/audit-logs/grouped` answer could be overwritten by an older one. Live
  refreshes are now background loads that keep the rows on screen, run at most
  one at a time with a bounded trailing refresh, and are dropped once a newer
  foreground load has taken over; a successful refresh also clears a stale
  permission denial. Regression coverage lives in `audit-view.test.ts` (#1278).
- **A flow's spend limit and iteration limit are enforced.** The flow form
  sent `max_budget` and `max_iterations`, which the API silently dropped, so
  a flow saved with "$5 per run" had no limit. The API now stores them as the
  gateway-enforced `agent_config.limits.max_usd` / `max_turns`, returns them
  on every flow read, and clears one on `null`. The form shows no limit as
  blank (it displayed 30 and $10 that were never applied), validates the
  values, and OpenHands uses the turn limit as its own iteration cap.
- **Console UX fixes from a full review.** Per-agent and per-model limits
  can be created again (a duplicated template binding emptied the subject
  picker). A live update can no longer move which request a keyboard "A"
  approves. Approvals, Audit, flow and approval-link pages show load
  errors with Retry instead of empty states or endless spinners. A "Tracker
  event" flow can no longer be saved as a webhook flow by omission. An HTTP
  429 shows a rate-limit message instead of the upgrade dialog, which no
  longer opens on deployments without billing. Thirteen pages that lost
  their title and description on a direct load now import their header.
  One-time secrets (API keys, webhook signing secrets) can no longer be
  dismissed by Escape, and copying works on plain-HTTP installs.
  Destructive actions use the console's confirmation dialog with their
  consequences. The kill switch page no longer shows "not halted" when it
  cannot read the status. Link and dark-mode meta text meet WCAG AA
  contrast, and Agent detail cards follow the dark theme.

- **Listing a server's discovered MCP tools returns 200 again.**
  `MCPToolResponse` declared `id` and `mcp_server_id` as `str`, but
  `GET /api/v1/mcp-servers/{id}/tools` validates ORM rows whose identifiers
  are `UUID`s, so the list raised a pydantic validation error that surfaced
  as a 500. The schema now uses `UUID` and serializes those fields back to
  strings (#1137).
- **Schedule-triggered flows created after the scheduler started now fire.**
  The reconcile job's id shares the per-flow job prefix, so its first pass
  removed itself and later flows never got a job until a restart.
- A Jira-triggered flow bound to a code-host repository now clones that
  repository on Copilot and Cursor host execution profiles too, with the
  code-host tracker's credential only. Before, the host checkout ignored the
  binding and failed the lease with "no repository URL". A binding that
  cannot be applied fails the lease with a launch error that names it.

- Cost per issue: "PR opened" is the pull request's creation time from the
  forge when Preloop bound it by branch lookup or saw a later pull request
  webhook, instead of the bind time, on GitHub, GitLab and Bitbucket. Runs
  failed by the stale execution monitor or by a crashed local dispatch are
  now counted on their issue.
- `POST` and `PUT /api/v1/ai-models` check `credential_payload` against
  `credential_type` when it is written. A Codex subscription payload needs
  `access`, `refresh`, `account_id` and `expires` (integer epoch
  milliseconds); a Claude Code payload needs `access`, with optional
  `refresh` and `expires`. A payload that breaks this now gets 422 listing
  the missing or invalid keys, and nothing is stored. Before, it got 200, the
  model showed as active, and the first completion failed with "credentials
  are incomplete". `access_token`, `refresh_token` and `expires_at` get a
  hint naming the expected key. The CLI converts an expiry given in seconds
  to milliseconds before pushing (#1026).

- Bedrock models saved with the `aws` provider alias no longer send the stored
  AWS credential JSON as an API key; they unpack it like `bedrock` models.

- The flow page no longer writes websocket payloads or the enable and
  disable result to the browser console. Enabling or disabling a flow
  shows a toast, and a failed update shows the server reason in a toast.
  Other `console.log` and `console.debug` calls in the
  console go through a helper that a production build drops. The
  frontend test run fails if a new call is added outside that helper.

- Stopping a run and resolving a duplicate tell the operator when the
  request fails. The six TODO comments in the console that named no
  issue are gone. The frontend test run fails if a TODO or FIXME has
  no issue number.

- The API client does not log token-refresh progress, request URLs, or
  tracker credentials. The same console check rejects `console.log` and
  `console.debug` in that file.

- Saving a tracker from the console persists connection details such as a
  Jira username. The update accepts `connection_details` and the legacy
  `config` key. When both are sent, `connection_details` wins.
- Tracker registration no longer rewrites an HTTP error raised while reading
  the request, including a 401 from the connection test, as "Invalid request
  format".
- API usage counts `create_issue` only for `POST /api/v1/issues`. Other POSTs
  whose path contains `/issues` are not counted as issue creation.
- Notify-only response evaluation reads the account id from the gateway auth
  context, the same place as the rest of the gateway.
- Managed agent config files (`writeJSONDocument`) are written atomically, so
  a concurrent reader never sees a partial file; a symlinked config keeps its
  link. The host execution cleanup test no longer races its fake CLI's pid
  file.
- A vulnerability finding whose `epss` or `cvss` is a numeric string is
  coerced to a number when the string is finite and in range (EPSS 0 to 1,
  CVSS 0 to 10), recorded on `verdict_corrected`, and re-validated. A
  string that does not parse stays a contract failure naming the finding
  index and the value. The verdict and the gate the agent submitted are
  not relaxed.

- Model prices stay current between releases. Every API, gateway and worker
  process now fetches the upstream litellm price map on startup and every
  `MODEL_PRICE_MAP_TTL_SECONDS` (six hours by default) and merges new and
  changed prices over the vendored snapshot, so a model released after the
  snapshot is priced on its first request instead of waiting for a miss.
  Operator-reviewed prices and the snapshot's first-party Moonshot and z.ai
  rows are never overwritten. Each fetch logs one line (INFO on success with
  the entry count and body sha256, WARNING on failure) and each
  negative-cache entry logs one WARNING, and `/health` reports the last fetch
  under `model_price_map`. A request denied because its model has no price
  now also starts a price lookup; before, the denial never triggered one and
  every retry was denied the same way. `model_price_live_lookup_enabled`
  switches all of it off for air-gapped deployments (#801).

- A flow execution dispatched in process (no execution worker) whose run
  raises before the runner records an outcome is marked `FAILED` with the
  error and a failure category, instead of staying `PENDING` with the
  exception never retrieved. The dispatch task is kept referenced until it
  finishes.

- NATS admin alert tasks are kept referenced until they finish, and a failed
  alert is logged instead of dropped.

- The improve-compliance modal no longer logs full API responses to the
  browser console.

- Release OpenVEX states that `undici-types` 7.16.0 is not affected by
  undici runtime advisories matched through its repository URL, because
  the package ships only TypeScript declarations. `lodash.camelcase`
  4.3.0 stays a dev dependency of the test runner (its parents have no
  release that dropped it) and is recorded as not on the shipped
  frontend execute path. Frontend SBOMs mark declaration-only packages
  with `preloop:types_only`.

- The Claude family autoregister verifies an unknown `claude-*` identifier
  against Anthropic's models endpoint before creating a catalog row
  (`model_gateway_claude_family_autoregister_verify_upstream`, default on). A
  404 no longer becomes a permanent model bound to the agent; an inconclusive
  probe still registers as before and is marked `unverified`. Refs #950.

- A workspace checkpoint that exceeds the storage cap logs
  `PRELOOP_CHECKPOINT skipped checkpoint_oversized` and lets the run finish.
  The last completed checkpoint stays the resume point. Other checkpoint
  errors still block publication.
- A gated tool call whose approval window is longer than
  `approval_park_after_seconds` parks the execution when the request is
  created, instead of polling in process for that long first. The park is
  stored before the tool result is returned, so a harness that drops the
  call still leaves a run waiting for the human. A failed, cancelled, or
  timed out execution cancels approval requests it still holds as pending.
- Native host execution profiles reject `publication_mode: isolated` before
  execution. A stored publication snapshot is no longer stripped from the
  host lease, and a missing snapshot still fails with the existing policy
  error. Container isolated publication is unchanged.
- Legacy publication now appends the current execution and head SHA to an
  existing pull request or merge request, keeping earlier records and human
  prose. A malformed, oversized, or rejected provider update leaves the
  description unchanged and is not reported as a successful publication.
  Isolated GitLab publication is still unsupported.
- Release SBOMs carry a per-component supplier derived from local package
  metadata, and the release SBOM job fails when the platform
  minimum-elements measurement does not pass. The backend runtime image
  drops pip, setuptools and wheel after install. The frontend lockfile
  pins the `cookies` dev dependency to 0.9.2. OpenVEX files ship with the
  SBOM artifact.
- Release SBOMs stamp a declared SPDX license on components that lack one,
  when Python, npm, or Go package metadata names that license unambiguously.
  The SBOM job's quality table prints license coverage before and after the
  stamp.
- Harness images pin Node and install Pi and DeepSeek from lockfiles, so
  Scorecard no longer reports floating image or npm dependencies. Empty
  `except` handlers that intentionally ignore an optional driver or an
  expected flush failure now say why.
- PR follow-up trusts a reviewer by username or GitHub App slug. Enabling
  follow-up starts with `preloop`, which matches reviews from `preloop[bot]`.
  An empty list still ignores every bot. Cursor flows no longer ask for a
  Preloop catalog model. Leave Cursor model blank to use Cursor Auto, or set
  a Cursor model id such as `grok-4.7-high` and map it on the runner profile.
  The first repair of a publication that stored no native session continues
  on the published branch when checkpoint uploads are disabled. A later
  repair still requires its own checkpoint. A repair that failed or timed
  out before it stored a session is tried again from that same published
  branch, and the review it already picked up is not dropped. That failure
  does not count as no progress, and a thread already stopped for no
  progress in that situation is picked up again.
- Pi and DeepSeek can check out a pull request on Kubernetes. The workspace
  volume stays owned by root, so Git accepted the clone and then refused
  the commit checkout as dubious ownership. Both harnesses run as that
  non-root user.

- Codex no longer opens a Preloop MCP session when both MCP allowlists are
  empty, so a failing HTTP transport cannot reconnect until the flow
  timeout. `agent_config.sandbox_type: read-only` launches Codex with
  `--sandbox read-only`, disables the `shell_tool` feature, and does not
  pass `--yolo`. `codex exec` already defaults to never asking for
  approval; the read-only config also sets `approval_policy = "never"`
  so a resume cannot wait on a person. Any other value, including the
  preset default `exec`, is unchanged.

### Known limits

- Personal runners install as a per-user service (systemd user unit, launchd
  agent, logon scheduled task). A system-context service is planned (#1488).
- Cursor CLI reports `auto` as its only model; probing the account's models
  is planned. Runtime hints (signed out after a failed run, observed models)
  reset when the runner restarts.
- A harness is turned off with the `runner.json` key; there is no
  `preloop runner harnesses` command yet.
- Remote sessions support GitHub Copilot CLI only. Each turn is a separate
  process that resumes the session: the console shows a turn's result and its
  tool calls and approvals, not tokens as they stream, and the agent cannot
  ask a question in the middle of a turn (it ends the turn and you answer
  with the next one). Stopping a running turn kills the process; the next
  turn resumes. The streaming ACP mode and Cursor, Claude Code, Codex and
  OpenCode sessions are planned (#1489), as is a web terminal (#1490).
- Approvals raised by the Copilot approval hook during a remote session
  appear on the hook's own session in **Sessions**, not on the remote
  session's timeline.
- `read_only` authorized directories are refused, because Copilot CLI has no
  read-only mode. Sessions cannot push; flows keep using host-exec
  publication. A checkout start that reaches the runner later through a
  heartbeat has no credential and ends with `checkout_failed`.
- Harness routing decides `fallback_server` when the run starts; a runner
  that goes away mid-run does not fall back. Sharing a personal runner with a
  team is planned.
- Remote sessions have no iOS or Android UI yet; the API is ready.

### Pull requests by area

Every pull request merged to `main` between `v0.16.0` and this release (335).

#### Gateway

- Opt a plain API key into runtime sessions with X-Preloop-Session-Id ([#922](https://github.com/preloop/preloop/pull/922))
- Opt plain API keys into runtime sessions with X-Preloop-Session-Id ([#926](https://github.com/preloop/preloop/pull/926))
- Onboard Codex CLI for Agent Control ([#933](https://github.com/preloop/preloop/pull/933))
- Codex CLI sidecar and console gate ([#934](https://github.com/preloop/preloop/pull/934))
- Keep one live Codex OAuth secret across enrollment rows ([#954](https://github.com/preloop/preloop/pull/954))
- Keep Preloop's Codex OAuth copy in sync with the local ChatGPT login ([#962](https://github.com/preloop/preloop/pull/962))
- Verify a claude-* identifier upstream before the Claude family autoregister creates a catalog row ([#963](https://github.com/preloop/preloop/pull/963))
- Agents refresh must prefer a verified family alias, not the longest dated row in the catalog ([#964](https://github.com/preloop/preloop/pull/964))
- Alert on spend outliers per developer and model ([#971](https://github.com/preloop/preloop/pull/971))
- Bind API-key and gateway authentication to the key's account ([#991](https://github.com/preloop/preloop/pull/991))
- Bedrock and Azure OpenAI onboarding guides with an end-to-end smoke check ([#995](https://github.com/preloop/preloop/pull/995))
- Refresh the upstream price map at runtime and log every miss ([#1003](https://github.com/preloop/preloop/pull/1003))
- Bound the Codex stream idle wait and name a silent-stream timeout ([#1015](https://github.com/preloop/preloop/pull/1015))
- Pull Preloop's rotated Codex OAuth bundle back into the local login ([#1030](https://github.com/preloop/preloop/pull/1030))
- Follow Claude Code stock family defaults ([#1053](https://github.com/preloop/preloop/pull/1053))
- Accept Codex cross-chat deliveries without call_id ([#1114](https://github.com/preloop/preloop/pull/1114))
- Fix Claude and Codex subscription recovery without re-onboarding ([#1158](https://github.com/preloop/preloop/pull/1158))
- Microsoft Entra ID and managed identity auth for Azure OpenAI ([#1168](https://github.com/preloop/preloop/pull/1168))
- Require live OAuth recovery before offboard cleanup ([#1187](https://github.com/preloop/preloop/pull/1187))
- User budgets include API-key traffic; reserve the team subject ([#1188](https://github.com/preloop/preloop/pull/1188))
- Support AWS Bedrock Quickstart API keys ([#1273](https://github.com/preloop/preloop/pull/1273))
- Fix Responses API translation for openai-compatible providers (unhashable dict in litellm params) ([#1322](https://github.com/preloop/preloop/pull/1322))
- Diagnose and accept Codex multi-agent deliveries without call_id in Responses history ([#1329](https://github.com/preloop/preloop/pull/1329))
- Truncate upstream bodies in gateway alerts; pin openai-compatible reasoning wire shape ([#1338](https://github.com/preloop/preloop/pull/1338))
- Resolve gateway aliases to the account's own model before a system hosted row ([#1371](https://github.com/preloop/preloop/pull/1371))
- Persist stable gateway aliases for API key model selections ([#1391](https://github.com/preloop/preloop/pull/1391))
- Expose dropped upstream audit error details ([#1395](https://github.com/preloop/preloop/pull/1395))
- Normalize Responses API cache and reasoning token details ([#1402](https://github.com/preloop/preloop/pull/1402))
- Show subscription workload separately from marginal API spend ([#1403](https://github.com/preloop/preloop/pull/1403))
- Fix Codex MCP canary canonical search tool expectation ([#1406](https://github.com/preloop/preloop/pull/1406))
- CLI and docs: onboard Claude Desktop model routing ([#1427](https://github.com/preloop/preloop/pull/1427))
- Anthropic gateway: Claude Desktop and Claude apps gateway upstream compatibility ([#1429](https://github.com/preloop/preloop/pull/1429))
- E2E harness for Claude apps gateway and Claude Desktop routing ([#1430](https://github.com/preloop/preloop/pull/1430))
- Keep Codex OAuth prompt-cache affinity (session-id, x-codex-turn-state) ([#1441](https://github.com/preloop/preloop/pull/1441))
- Upstream Responses WebSocket with incremental relay for the Codex path ([#1457](https://github.com/preloop/preloop/pull/1457))
- Model gateway: return 429 for budget denials on every router ([#1458](https://github.com/preloop/preloop/pull/1458))
- Anthropic gateway: accept organization IdP tokens ([#1461](https://github.com/preloop/preloop/pull/1461))
- OTLP/HTTP ingest for Claude client telemetry ([#1465](https://github.com/preloop/preloop/pull/1465))
- Pass upstream Responses usage through; expose cache split on indexed records ([#1473](https://github.com/preloop/preloop/pull/1473))

#### Flows and CI

- Route the model and the reasoning effort by complexity label, and make the implementation preset commit as it goes ([#858](https://github.com/preloop/preloop/pull/858))
- Unprivileged harness pods cannot clone into CRI workingDir ([#867](https://github.com/preloop/preloop/pull/867))
- Stop empty-allowlist Codex reviews from hanging on MCP and shell ([#873](https://github.com/preloop/preloop/pull/873))
- Trust reviewer names and continue a session-less PR repair ([#875](https://github.com/preloop/preloop/pull/875))
- Let Pi and DeepSeek check out a root-owned workspace ([#876](https://github.com/preloop/preloop/pull/876))
- Retry a follow-up that failed before it stored a session ([#877](https://github.com/preloop/preloop/pull/877))
- Pick up a follow-up that stopped before the agent ran ([#878](https://github.com/preloop/preloop/pull/878))
- Per-execution token, turn and cost ceilings ([#879](https://github.com/preloop/preloop/pull/879))
- Preserve full command result payload on terminal mark ([#880](https://github.com/preloop/preloop/pull/880))
- Legacy publication upserts execution provenance on continuation, with an explicit mode by provider matrix ([#921](https://github.com/preloop/preloop/pull/921))
- Legacy publication upserts execution provenance on continuation ([#927](https://github.com/preloop/preloop/pull/927))
- Fail closed on isolated publication mode for native runner profiles ([#932](https://github.com/preloop/preloop/pull/932))
- Define the persistent workspace contract for flow execution ([#935](https://github.com/preloop/preloop/pull/935))
- Fail closed on isolated publication mode for native runner profiles, with or without a stored snapshot ([#936](https://github.com/preloop/preloop/pull/936))
- Skip an oversized workspace checkpoint instead of failing the run ([#941](https://github.com/preloop/preloop/pull/941))
- Allow review resumes without checkpoint uploads and show chain cost ([#948](https://github.com/preloop/preloop/pull/948))
- Implement the persistent workspace contract ([#953](https://github.com/preloop/preloop/pull/953))
- Bind the published PR deterministically and stop the false transient retry ([#965](https://github.com/preloop/preloop/pull/965))
- Honor a repository compatibility policy and run version linters when relevant files change ([#969](https://github.com/preloop/preloop/pull/969))
- Run Copilot CLI from flows: private-runner host execution profile first, container harness second ([#972](https://github.com/preloop/preloop/pull/972))
- Add a backport preset for release branches ([#973](https://github.com/preloop/preloop/pull/973))
- Review every non-draft PR on prod from GitHub Actions ([#992](https://github.com/preloop/preloop/pull/992))
- Add a Perl toolchain to the flow agent image ([#994](https://github.com/preloop/preloop/pull/994))
- Delete a persistent runner and rotate its token ([#1010](https://github.com/preloop/preloop/pull/1010))
- Windows and macOS private runners with host execution profiles for Cursor and Copilot CLI ([#1016](https://github.com/preloop/preloop/pull/1016))
- Ship a ready backend test venv in the flow environment image ([#1024](https://github.com/preloop/preloop/pull/1024))
- Stop superseded and orphaned workflow runs from filling the runner queue ([#1029](https://github.com/preloop/preloop/pull/1029))
- Apply the repository binding to host-exec checkouts ([#1031](https://github.com/preloop/preloop/pull/1031))
- Stop PR review executions when the PR is merged, closed or superseded ([#1034](https://github.com/preloop/preloop/pull/1034))
- Stop the execution when preloop flow trigger --wait is interrupted ([#1035](https://github.com/preloop/preloop/pull/1035))
- Match a flow trigger to the repository in its payload ([#1071](https://github.com/preloop/preloop/pull/1071))
- Runner log lines with NUL bytes no longer lose the batch ([#1200](https://github.com/preloop/preloop/pull/1200))
- Keep refused resumes off the repair budget; fail runs that never opened their PR ([#1204](https://github.com/preloop/preloop/pull/1204))
- Ready-for-development spec, risk and readiness tags, opt-in dispatch label ([#1212](https://github.com/preloop/preloop/pull/1212))
- Scheduled runs carry the previous fire time and a time window ([#1215](https://github.com/preloop/preloop/pull/1215))
- Audio transcription agent preset ([#1227](https://github.com/preloop/preloop/pull/1227))
- Trigger_config.labels_all to route issues by tag ([#1246](https://github.com/preloop/preloop/pull/1246))
- Agent pods: configurable runtimeClassName (Kata / Firecracker / gVisor) and node placement ([#1247](https://github.com/preloop/preloop/pull/1247))
- Add opt-in Perl toolchain image for Codex and verify image selection ([#1249](https://github.com/preloop/preloop/pull/1249))
- Let a maintainer opt a fork PR into the prod reviewer with a label ([#1264](https://github.com/preloop/preloop/pull/1264))
- Add fail-closed restricted CI identity foundation ([#1271](https://github.com/preloop/preloop/pull/1271))
- Restore CI identity test and scanner compatibility ([#1272](https://github.com/preloop/preloop/pull/1272))
- Enforce restricted CI REST authorization boundary ([#1274](https://github.com/preloop/preloop/pull/1274))
- Add native restricted CI setup, recovery and operator verification ([#1316](https://github.com/preloop/preloop/pull/1316))
- Make execution stop durable: record the request, refuse launch after stop, confirm termination separately ([#1325](https://github.com/preloop/preloop/pull/1325))
- Enforce timeout_seconds as a wall-clock deadline from launch ([#1326](https://github.com/preloop/preloop/pull/1326))
- Release the orchestrator transaction before slow work in the runtime-session loop ([#1327](https://github.com/preloop/preloop/pull/1327))
- Checkpoint client: report HTTP status and reason, never exceed the ingress body cap ([#1337](https://github.com/preloop/preloop/pull/1337))
- Flow artifact quota refusals report retained, quota and incoming bytes; add account usage endpoint ([#1364](https://github.com/preloop/preloop/pull/1364))
- Skip duplicate workspace snapshots within a thread ([#1369](https://github.com/preloop/preloop/pull/1369))
- Alert the owner after N consecutive failures of a flow ([#1428](https://github.com/preloop/preloop/pull/1428))
- Safe generated branch names; fail when a required PR is skipped ([#1432](https://github.com/preloop/preloop/pull/1432))
- Chunk large Docker launch scripts like Kubernetes ([#1433](https://github.com/preloop/preloop/pull/1433))
- Verify a resumed PR branch against its PR base ([#1435](https://github.com/preloop/preloop/pull/1435))
- Keep platform evidence out of agent commits ([#1436](https://github.com/preloop/preloop/pull/1436))
- Keep each backend CI shard under seven minutes ([#1445](https://github.com/preloop/preloop/pull/1445))
- Stop storing the evidence pack twice per hosted exit ([#1462](https://github.com/preloop/preloop/pull/1462))
- Skip the workspace snapshot when the checkout is already on the code host ([#1464](https://github.com/preloop/preloop/pull/1464))
- Reclaim root-owned self-hosted workspace before backend checkout ([#1467](https://github.com/preloop/preloop/pull/1467))

#### Console

- List, edit and remove model price overrides ([#860](https://github.com/preloop/preloop/pull/860))
- Emit absolute og:image and twitter:image URLs ([#866](https://github.com/preloop/preloop/pull/866))
- Remember flow execution list filters across navigation ([#942](https://github.com/preloop/preloop/pull/942))
- Show a run's findings and report from its evidence pack ([#947](https://github.com/preloop/preloop/pull/947))
- Paint the execution page from the detail row and stream the rest ([#966](https://github.com/preloop/preloop/pull/966))
- Edit review_instructions on the flow form ([#996](https://github.com/preloop/preloop/pull/996))
- Expose unknown and partial per-issue cost coverage for subscription-backed runs ([#1075](https://github.com/preloop/preloop/pull/1075))
- Artifacts inline in the session timeline, with count and kind icons in the session header (Closes #1083) ([#1118](https://github.com/preloop/preloop/pull/1118))
- Exact digest periods and full-window model/agent rankings ([#1140](https://github.com/preloop/preloop/pull/1140))
- Flow runs dispatched from GitHub Actions show up as "Manual Test Run" in the console ([#1198](https://github.com/preloop/preloop/pull/1198))
- Make the executions list cost its page, not the table ([#1205](https://github.com/preloop/preloop/pull/1205))
- Fix continuation navigation and test memory retention ([#1209](https://github.com/preloop/preloop/pull/1209))
- Make console loading progressive and reduce list API work ([#1225](https://github.com/preloop/preloop/pull/1225))
- Artifacts page with filters, gallery and empty states ([#1229](https://github.com/preloop/preloop/pull/1229))
- Fix model rule form: send condition_type and keep PII types and extra conditions on edit ([#1248](https://github.com/preloop/preloop/pull/1248))
- Running rows on the Flow executions page overlap the model column ([#1252](https://github.com/preloop/preloop/pull/1252))
- Console UX review: fixes for broken flows, silent failures, governance safety, navigation and accessibility ([#1277](https://github.com/preloop/preloop/pull/1277))
- Coalesce live audit refreshes so the list renders under traffic ([#1284](https://github.com/preloop/preloop/pull/1284))
- Sessions and Approvals lists: page past the first 50/100 and label counts honestly ([#1301](https://github.com/preloop/preloop/pull/1301))
- Console audit list never renders under live traffic: each LIVE event restarts the load and shows the spinner ([#1302](https://github.com/preloop/preloop/pull/1302))
- Console nav: promote Approvals and Sessions out of "Audit" and add a "Needs attention" entry ([#1303](https://github.com/preloop/preloop/pull/1303))
- One estimated cost per run across list, header and chain total ([#1305](https://github.com/preloop/preloop/pull/1305))
- Flow edit form: keep saved trigger events state and validate only what the API requires ([#1370](https://github.com/preloop/preloop/pull/1370))
- Console nav: Approvals and Sessions back under Audit, drop Needs attention entry, align rows ([#1375](https://github.com/preloop/preloop/pull/1375))
- New account in the switcher, Subaccounts card on the Account page ([#1381](https://github.com/preloop/preloop/pull/1381))
- Report explicit edition and add branded console help menu ([#1386](https://github.com/preloop/preloop/pull/1386))
- Collapse advanced flow settings and guard unsaved changes ([#1392](https://github.com/preloop/preloop/pull/1392))
- Clarify subscriptions and show hosted model allowance and attribution ([#1394](https://github.com/preloop/preloop/pull/1394))
- Fix Cost budget discrepancy with Overview ([#1405](https://github.com/preloop/preloop/pull/1405))
- Models tab, daily spend strip, Spend settings and API usage nav entry ([#1468](https://github.com/preloop/preloop/pull/1468))

#### CLI

- `preloop agents install-runtime --desktop` installs a loopback-only headless desktop; deployment API passes it through ([#901](https://github.com/preloop/preloop/pull/901))
- Make CLI chain verification canonicalize rows exactly as the server seals them ([#943](https://github.com/preloop/preloop/pull/943))
- Make CLI JWT logins individually revocable ([#1002](https://github.com/preloop/preloop/pull/1002))
- Console views and CLI profiles for multi-account and account hierarchy ([#1017](https://github.com/preloop/preloop/pull/1017))
- Scrub PRELOOP_TOKEN and PRELOOP_URL from CLI unit tests ([#1043](https://github.com/preloop/preloop/pull/1043))
- Preloop sessions list with server-side filters, live state and steer/attach ids ([#1153](https://github.com/preloop/preloop/pull/1153))
- Make discovery JSON safe and add offline inventory ([#1190](https://github.com/preloop/preloop/pull/1190))
- Preloop artifacts put, ls, get ([#1223](https://github.com/preloop/preloop/pull/1223))
- Sessions attach sends commands to managed agents as new turns ([#1228](https://github.com/preloop/preloop/pull/1228))
- Approval decisions from the CLI are recorded via console; docs say api ([#1300](https://github.com/preloop/preloop/pull/1300))
- Synchronize the offboard recovery test fixture ([#1323](https://github.com/preloop/preloop/pull/1323))
- Keep validated runtime when desktop fails; make desktop install work on Ubuntu 24.04 ([#1361](https://github.com/preloop/preloop/pull/1361))
- Export offline managed Claude Code hook bundles ([#1439](https://github.com/preloop/preloop/pull/1439))

#### Agent Control

- Usage logs cannot tell a refused tool call from a successful one ([#874](https://github.com/preloop/preloop/pull/874))
- Add encrypted, account-isolated runtime_session_artifact store ([#899](https://github.com/preloop/preloop/pull/899))
- Browser_step activity contract, batch ingestion API and search indexing ([#900](https://github.com/preloop/preloop/pull/900))
- Purge, legal-hold and expiry coverage for runtime_session_artifact ([#907](https://github.com/preloop/preloop/pull/907))
- Allowlist egress proxy image for sandboxed browser traffic ([#908](https://github.com/preloop/preloop/pull/908))
- Per-account storage budget for session artifacts with eviction and session marker ([#909](https://github.com/preloop/preloop/pull/909))
- Advertise desktop capability from runtime plugins and expose it on the managed agent ([#910](https://github.com/preloop/preloop/pull/910))
- Browser profile , Playwright MCP inside the sandbox, forced through the egress proxy sidecar ([#911](https://github.com/preloop/preloop/pull/911))
- Resolve repository identity at the permission hook and show it on approvals and the session timeline ([#928](https://github.com/preloop/preloop/pull/928))
- Aggregation-first session breakdown and hashed daily buckets bring one-year summaries under 300 ms ([#929](https://github.com/preloop/preloop/pull/929))
- Resolve repository identity at the permission hook and show it on approvals and the session timeline ([#930](https://github.com/preloop/preloop/pull/930))
- Aggregation-first session breakdown and timeseries query shape with parity tests and one-year benchmark ([#931](https://github.com/preloop/preloop/pull/931))
- Park long windows when the request is created ([#937](https://github.com/preloop/preloop/pull/937))
- Add a notify-only action for model-call policies ([#980](https://github.com/preloop/preloop/pull/980))
- Add account hierarchy, person, grant, share, tag and rule schema ([#999](https://github.com/preloop/preloop/pull/999))
- Screenshot artifacts on browser steps with per-session bound ([#1005](https://github.com/preloop/preloop/pull/1005))
- Opt an account in to semantic session search ([#1007](https://github.com/preloop/preloop/pull/1007))
- Add no-op account hierarchy extension hooks in auth, gateway, budgets, kill switch and usage ([#1018](https://github.com/preloop/preloop/pull/1018))
- Show originating session and model in approval requests ([#1050](https://github.com/preloop/preloop/pull/1050))
- Audit tool calls under the name the client called ([#1072](https://github.com/preloop/preloop/pull/1072))
- Artifact kinds, per-kind caps and media allowlist, labels and provenance columns (Closes #1079) ([#1110](https://github.com/preloop/preloop/pull/1110))
- Render browser steps and screenshots in the session timeline (Closes #869) ([#1111](https://github.com/preloop/preloop/pull/1111))
- Artifact deposit and list REST API (Closes #1080) ([#1112](https://github.com/preloop/preloop/pull/1112))
- Rename search to search_issues and trim search_sessions schema (Closes #1044) ([#1116](https://github.com/preloop/preloop/pull/1116))
- Index transcript and document artifact text into session search with label filters (Closes #1082) ([#1117](https://github.com/preloop/preloop/pull/1117))
- Live session UX: explicit model activity, structured tool cards, and inline approvals ([#1131](https://github.com/preloop/preloop/pull/1131))
- Show live session tools, processing and inline approvals ([#1132](https://github.com/preloop/preloop/pull/1132))
- Bound policy-notice and spend-outlier digest sections to one account and reporting window ([#1154](https://github.com/preloop/preloop/pull/1154))
- Opt-in discovery reporting and agent.discovered event ([#1170](https://github.com/preloop/preloop/pull/1170))
- Disclose independent agent control support and probe evidence ([#1189](https://github.com/preloop/preloop/pull/1189))
- Allow overriding governance policies per flow ([#1214](https://github.com/preloop/preloop/pull/1214))
- Account-wide artifact search endpoint ([#1216](https://github.com/preloop/preloop/pull/1216))
- Artifact counts and kind icons on the session list ([#1219](https://github.com/preloop/preloop/pull/1219))
- Per-account opt-in for storing audio artifacts ([#1220](https://github.com/preloop/preloop/pull/1220))
- Include session artifacts in evidence export with per-file sha256 and an A2A manifest (Closes #1088) ([#1221](https://github.com/preloop/preloop/pull/1221))
- Scheduled transcript evaluation preset (suggestions via ask_user, actions via request_approval, report artifact) ([#1224](https://github.com/preloop/preloop/pull/1224))
- Audit policy apply, rollback and version deletion ([#1242](https://github.com/preloop/preloop/pull/1242))
- Show standalone policy denies, search tool name while typing ([#1251](https://github.com/preloop/preloop/pull/1251))
- Render browser_step rows inline in the session chat view with screenshot lightbox and thumbnail strip ([#1255](https://github.com/preloop/preloop/pull/1255))
- Let a conductor steer the runs it started (lineage, list_sessions, spawn-time id) ([#1256](https://github.com/preloop/preloop/pull/1256))
- Add a shared sensitive-data detector library with regulated types, custom patterns and keywords ([#1257](https://github.com/preloop/preloop/pull/1257))
- Add a redact action and redact sensitive data on every storage write path ([#1261](https://github.com/preloop/preloop/pull/1261))
- Add reference-only logging for selected tools, servers and agents ([#1263](https://github.com/preloop/preloop/pull/1263))
- Keep result fields and matched rule on reference-only tool_call rows ([#1373](https://github.com/preloop/preloop/pull/1373))
- Keep rule saves open and test draft policies without side effects ([#1389](https://github.com/preloop/preloop/pull/1389))
- Validated account access rules and committed H4 invalidation ([#1396](https://github.com/preloop/preloop/pull/1396))
- Let a parked flow run its approved tool call ([#1431](https://github.com/preloop/preloop/pull/1431))
- Enforce shared-resource boundaries and consumer runtime attribution ([#1448](https://github.com/preloop/preloop/pull/1448))
- List policy versions from preloop policy list ([#1460](https://github.com/preloop/preloop/pull/1460))

#### Integrations

- Onboard GitHub Copilot CLI through the MCP firewall ([#917](https://github.com/preloop/preloop/pull/917))
- Record Copilot CLI sessions and gate native tool calls ([#919](https://github.com/preloop/preloop/pull/919))
- Point the Copilot cloud agent at Preloop MCP ([#920](https://github.com/preloop/preloop/pull/920))
- Roll up cost and cycle time per tracker issue ([#974](https://github.com/preloop/preloop/pull/974))
- Import GitHub Copilot usage, seats, and premium request spend ([#975](https://github.com/preloop/preloop/pull/975))
- Bind a Jira project to a code host repository ([#981](https://github.com/preloop/preloop/pull/981))
- Add a Bitbucket Cloud tracker with pull request review ([#982](https://github.com/preloop/preloop/pull/982))
- Honor global flags before preloop copilot and close out #896 ([#997](https://github.com/preloop/preloop/pull/997))
- Persist edits from the console and surface the real registration error ([#1011](https://github.com/preloop/preloop/pull/1011))
- Make Copilot host execution profiles complete for review and implementation flows ([#1020](https://github.com/preloop/preloop/pull/1020))
- Bitbucket pull request creation, publication and feedback paths ([#1025](https://github.com/preloop/preloop/pull/1025))
- Derive browser_step rows from Playwright MCP tool calls in the firewall ([#1033](https://github.com/preloop/preloop/pull/1033))
- Fix GitHub App tracker installation ID validation ([#1052](https://github.com/preloop/preloop/pull/1052))
- Correct Copilot flow MCP coverage and document publication and cost boundaries ([#1074](https://github.com/preloop/preloop/pull/1074))
- Warehouse-sim MCP server with synthetic transcripts for artifact demos and tests (Closes #1091) ([#1108](https://github.com/preloop/preloop/pull/1108))
- Artifact content shape mapping to MCP ContentBlock, A2A Part and OTel GenAI parts (Closes #1078) ([#1109](https://github.com/preloop/preloop/pull/1109))
- Deposit_artifact builtin tool for agents (Closes #1081) ([#1115](https://github.com/preloop/preloop/pull/1115))
- Let webhook receivers decide with one documented call ([#1129](https://github.com/preloop/preloop/pull/1129))
- Forward upstream tool errors and audit their real outcome ([#1147](https://github.com/preloop/preloop/pull/1147))
- Add opt-in Bitbucket Data Center 10.2 LTS provider ([#1157](https://github.com/preloop/preloop/pull/1157))
- Agent.onboarded event when an agent is enrolled and validated ([#1169](https://github.com/preloop/preloop/pull/1169))
- Add governed event-driven employees and private chat integrations ([#1178](https://github.com/preloop/preloop/pull/1178))
- One row per provider issue; triage stores unsynced deliveries ([#1199](https://github.com/preloop/preloop/pull/1199))
- Browser Use adapter that reports steps and screenshots to the session timeline ([#1217](https://github.com/preloop/preloop/pull/1217))
- Search_artifacts and get_artifact builtin tools with label and time-window filters ([#1218](https://github.com/preloop/preloop/pull/1218))
- Skyvern importer that attaches task steps, screenshots and artifacts to a session ([#1222](https://github.com/preloop/preloop/pull/1222))
- Publish paths for the Codex sidecar and Nanobot plugin ([#1226](https://github.com/preloop/preloop/pull/1226))
- Resolve policy references to existing MCP servers and workflows ([#1240](https://github.com/preloop/preloop/pull/1240))
- GET /api/v1/mcp-servers/{id}/tools returns 500: UUID vs str in MCPToolResponse ([#1241](https://github.com/preloop/preloop/pull/1241))
- Define issue cycle-time semantics and reconcile a Jira and Bitbucket export ([#1245](https://github.com/preloop/preloop/pull/1245))
- Add authenticated Bitbucket Data Center webhooks with replay-safe triggers ([#1253](https://github.com/preloop/preloop/pull/1253))
- Feed mapped Copilot premium-request spend into outlier evaluation with delayed-day replay ([#1254](https://github.com/preloop/preloop/pull/1254))
- Run sensitive-data detectors on MCP tool arguments and results ([#1258](https://github.com/preloop/preloop/pull/1258))
- Wire managed Bitbucket Cloud grants through onboarding, REST and late Git publication ([#1260](https://github.com/preloop/preloop/pull/1260))
- Approval request summary stays null when the model summary fails; fallback only used for the webhook ([#1304](https://github.com/preloop/preloop/pull/1304))
- Pick up MCP server config changes, route proxied tools at call time, audit refusals ([#1372](https://github.com/preloop/preloop/pull/1372))
- Trigger.dev integration guide and example ([#1385](https://github.com/preloop/preloop/pull/1385))
- Same-named MCP tools: first-wins, shadowed warnings, explicit tool_prefix ([#1390](https://github.com/preloop/preloop/pull/1390))
- Bind Jira-triggered PRs to the bound code-host repository ([#1434](https://github.com/preloop/preloop/pull/1434))
- Run the implementer on a Jira issue of a bound project ([#1437](https://github.com/preloop/preloop/pull/1437))
- Add durable callback receipts and unique signing bindings ([#1451](https://github.com/preloop/preloop/pull/1451))
- Import Claude Code analytics from the Anthropic Admin API ([#1459](https://github.com/preloop/preloop/pull/1459))
- Managed Bitbucket publication for Copilot host profiles (#1069, part 1) ([#1463](https://github.com/preloop/preloop/pull/1463))
- Copilot host feedback continuation on the originating runner (#1069, part 2) ([#1466](https://github.com/preloop/preloop/pull/1466))
- Document VS Code Copilot Chat manual BYOK ([#1470](https://github.com/preloop/preloop/pull/1470))
- Let restricted CI credentials reach the webhook subscription handlers ([#1471](https://github.com/preloop/preloop/pull/1471))

#### Personal runners

- Personal runners threat model and controls (T1-T12) ([#1491](https://github.com/preloop/preloop/pull/1491))
- Harness inventory and remote session wire contracts ([#1492](https://github.com/preloop/preloop/pull/1492))
- Publish and show the harness inventory ([#1518](https://github.com/preloop/preloop/pull/1518))
- Offer a personal runner install after login ([#1520](https://github.com/preloop/preloop/pull/1520))
- Workspace policy and short-lived checkouts for remote sessions ([#1521](https://github.com/preloop/preloop/pull/1521))
- Harness-aware routing and seat cost label ([#1522](https://github.com/preloop/preloop/pull/1522))
- Runner-hosted Copilot CLI remote sessions ([#1523](https://github.com/preloop/preloop/pull/1523))
- Start a remote session from the console ([#1519](https://github.com/preloop/preloop/pull/1519))
- Windows runner as a per-user logon task without elevation ([#1533](https://github.com/preloop/preloop/pull/1533))
- Drop a duplicate harness inventory type so the CLI compiles ([#1534](https://github.com/preloop/preloop/pull/1534))

#### Security

- Pin harness image dependencies and clear CodeQL quality findings ([#902](https://github.com/preloop/preloop/pull/902))
- Audit integrity, retention, legal holds and signed exports without the CLI ([#944](https://github.com/preloop/preloop/pull/944))
- Pass our own Release Security Audit (per-component SBOM suppliers, pip/setuptools in the runtime image, build-only npm advisories) ([#945](https://github.com/preloop/preloop/pull/945))
- VEX for undici-types git-range matches and drop the vulnerable lodash.camelcase ([#968](https://github.com/preloop/preloop/pull/968))
- Count team-granted roles in has_permission ([#989](https://github.com/preloop/preloop/pull/989))
- Resolve email verification and password reset to an exact user row ([#990](https://github.com/preloop/preloop/pull/990))
- Remove the unused OSS get_user_permissions helper ([#1000](https://github.com/preloop/preloop/pull/1000))
- Fix get_user_permissions to share the team-role resolver ([#1008](https://github.com/preloop/preloop/pull/1008))
- Enforce MCP scopes on API keys ([#1014](https://github.com/preloop/preloop/pull/1014))
- Close the CRA gap register items on our own repository (runbooks, default credentials, repo hygiene, secrets baseline, workflow audit) ([#1022](https://github.com/preloop/preloop/pull/1022))
- Read the account from the auth context in the content policy ([#1023](https://github.com/preloop/preloop/pull/1023))
- Validate OAuth credential_payload keys at write time ([#1028](https://github.com/preloop/preloop/pull/1028))
- Redact auth_config secrets on every read path ([#1141](https://github.com/preloop/preloop/pull/1141))
- Dispatch channel_configs webhooks, show signing secret once, record real decision channel ([#1143](https://github.com/preloop/preloop/pull/1143))
- Add tenant-bound managed OAuth grants and atomic rotation CRUD ([#1156](https://github.com/preloop/preloop/pull/1156))
- Enforce account scoping in project and organization lookups ([#1191](https://github.com/preloop/preloop/pull/1191))
- Server-side sign out with a generic session hook ([#1259](https://github.com/preloop/preloop/pull/1259))
- Clear Scorecard dependency and pinning findings ([#1276](https://github.com/preloop/preloop/pull/1276))
- Bind restricted CI review executions to approved heads and principal ownership ([#1279](https://github.com/preloop/preloop/pull/1279))
- Fix main frontend test and open security findings ([#1320](https://github.com/preloop/preloop/pull/1320))
- Require authenticated owner for WebSocket execution commands ([#1321](https://github.com/preloop/preloop/pull/1321))
- Keep CodeQL on merged PR heads and upgrade nanobot-ai ([#1330](https://github.com/preloop/preloop/pull/1330))
- Redact database credentials from connection log lines ([#1374](https://github.com/preloop/preloop/pull/1374))
- Persist provider receipt anchors for managed OAuth expiry ([#1388](https://github.com/preloop/preloop/pull/1388))
- Enforce delegated grant introspection on MCP tool dispatch ([#1404](https://github.com/preloop/preloop/pull/1404))
- Enforce one-time restricted runtime authority at exact MCP boundaries ([#1456](https://github.com/preloop/preloop/pull/1456))

#### Docs/Ops

- Open or update a tracking issue when the freshness gate fails ([#856](https://github.com/preloop/preloop/pull/856))
- Keep changelog notes on disk to avoid ARG_MAX ([#865](https://github.com/preloop/preloop/pull/865))
- Honest plaintext switch for the Kubernetes evidence log channel ([#923](https://github.com/preloop/preloop/pull/923))
- Measure SBOM minimum elements on the platform and derive severity counts from findings ([#939](https://github.com/preloop/preloop/pull/939))
- Send the cost digest on Monday, not after every deploy ([#940](https://github.com/preloop/preloop/pull/940))
- Keep supplier contacts schema-valid (urls are not emails) ([#946](https://github.com/preloop/preloop/pull/946))
- Resolve the findings of the 2026-09-25 full-repo code health review ([#970](https://github.com/preloop/preloop/pull/970))
- Make three intermittently failing main tests deterministic ([#998](https://github.com/preloop/preloop/pull/998))
- Copilot coverage matrix (what Preloop governs and meters per surface) ([#1001](https://github.com/preloop/preloop/pull/1001))
- Document the compatibility policy for public surfaces ([#1004](https://github.com/preloop/preloop/pull/1004))
- Mark findings and design-note guide pages as non-normative ([#1006](https://github.com/preloop/preloop/pull/1006))
- Accept numeric-string epss on findings with a recorded correction instead of failing the audit ([#1009](https://github.com/preloop/preloop/pull/1009))
- Resolve the three findings of the 2026-09-27 code health rerun ([#1012](https://github.com/preloop/preloop/pull/1012))
- Accurate PR timestamps, terminal-path hooks and a scheduled rebuild for per-issue cost and cycle time ([#1013](https://github.com/preloop/preloop/pull/1013))
- Findings closed by valid VEX and input-absent cross-checks no longer hold a clean audit at pass_with_findings ([#1019](https://github.com/preloop/preloop/pull/1019))
- Fill component licenses from package metadata so the license flag clears ([#1021](https://github.com/preloop/preloop/pull/1021))
- Make the OSS repo the single source of the documentation site ([#1046](https://github.com/preloop/preloop/pull/1046))
- Refresh documentation and landing screenshots from the 0.16 console ([#1047](https://github.com/preloop/preloop/pull/1047))
- Increase agent memory and refresh GitHub publication credentials ([#1051](https://github.com/preloop/preloop/pull/1051))
- Session artifacts guide and fix the browser-agents console claim (Closes #1090) ([#1119](https://github.com/preloop/preloop/pull/1119))
- Trim warehouse-sim to the fixture, move demo seeding private ([#1146](https://github.com/preloop/preloop/pull/1146))
- Stop 500 on POST /projects and add repository transfer ([#1160](https://github.com/preloop/preloop/pull/1160))
- OTLP attribute stability policy and drift test ([#1166](https://github.com/preloop/preloop/pull/1166))
- Reference sizing for Helm on AKS ([#1167](https://github.com/preloop/preloop/pull/1167))
- Restore the User reference in websockets (main CI red since #1155 merge) ([#1206](https://github.com/preloop/preloop/pull/1206))
- Serve Swagger UI and ReDoc assets locally so API docs work on air-gapped installs ([#1306](https://github.com/preloop/preloop/pull/1306))
- Stamp LLM##:2026 identifiers on the OWASP coverage page ([#1313](https://github.com/preloop/preloop/pull/1313))
- Give vendored braces a supplier so the release SBOM passes ([#1324](https://github.com/preloop/preloop/pull/1324))
- Fix owner websocket stop test teardown mock ([#1328](https://github.com/preloop/preloop/pull/1328))
- Native Windows support wording and public session-content commitment ([#1363](https://github.com/preloop/preloop/pull/1363))
- Compare footer block and VS_PAGE_META entries for new comparison pages ([#1387](https://github.com/preloop/preloop/pull/1387))
- Explain sensitive-data detection and reference logging ([#1393](https://github.com/preloop/preloop/pull/1393))
- Preserve versioned safe source observations ([#1442](https://github.com/preloop/preloop/pull/1442))
- Reclaim self-hosted disk before backend tests ([#1443](https://github.com/preloop/preloop/pull/1443))
- Guide experimental Anthropic governance pilots and evidence ([#1450](https://github.com/preloop/preloop/pull/1450))
- Measure ticket creation to sampled configured-policy PR readiness ([#1452](https://github.com/preloop/preloop/pull/1452))
- Revert "Reclaim self-hosted disk before backend tests" ([#1453](https://github.com/preloop/preloop/pull/1453))
- ADR 0001 and compatibility policy text for API versioning before 1.0 ([#1469](https://github.com/preloop/preloop/pull/1469))

#### Dependencies

- Dependency and toolchain updates: [#861](https://github.com/preloop/preloop/pull/861), [#863](https://github.com/preloop/preloop/pull/863), [#864](https://github.com/preloop/preloop/pull/864), [#1036](https://github.com/preloop/preloop/pull/1036), [#1037](https://github.com/preloop/preloop/pull/1037), [#1038](https://github.com/preloop/preloop/pull/1038), [#1039](https://github.com/preloop/preloop/pull/1039), [#1040](https://github.com/preloop/preloop/pull/1040), [#1041](https://github.com/preloop/preloop/pull/1041), [#1042](https://github.com/preloop/preloop/pull/1042), [#1049](https://github.com/preloop/preloop/pull/1049), [#1062](https://github.com/preloop/preloop/pull/1062), [#1144](https://github.com/preloop/preloop/pull/1144), [#1210](https://github.com/preloop/preloop/pull/1210), [#1307](https://github.com/preloop/preloop/pull/1307), [#1309](https://github.com/preloop/preloop/pull/1309), [#1310](https://github.com/preloop/preloop/pull/1310), [#1311](https://github.com/preloop/preloop/pull/1311), [#1312](https://github.com/preloop/preloop/pull/1312), [#1318](https://github.com/preloop/preloop/pull/1318), [#1376](https://github.com/preloop/preloop/pull/1376), [#1377](https://github.com/preloop/preloop/pull/1377), [#1378](https://github.com/preloop/preloop/pull/1378), [#1379](https://github.com/preloop/preloop/pull/1379), [#1380](https://github.com/preloop/preloop/pull/1380).

## [0.16.0] - 2026-09-21

Highlights: **Alibaba Cloud Model Studio (Qwen)** and **AWS Bedrock** join the
model providers with live discovery and honest cost estimates, **operator
notes** steer a running agent at its next turn boundary from the console, the
CLI or another agent, **session search** makes transcripts findable by keyword
or embedding with saved searches and an index that retention and legal holds
cover, **flow composition** lets one execution start another through
`run_flow` with an execution tree, a cost rollup and a parent that parks on
`WAITING_FOR_CHILDREN`, **runners** hold several executions each and gain a
one-shot ephemeral mode behind a `run-flow` GitHub Action, **OTLP export**
ships gateway and MCP telemetry to any collector, a **repo review preset
family** adds architecture, code health, standards, docs currency and
portfolio lenses with one-page verdict covers, and the **console** gains an
Activity feed, an Inventory box, model prices you can read and set, and user
avatars.

### Added

- No-progress guard for runs that never edit anything. A live run whose
  checkout is still provably clean after `agent_config.no_progress_after_seconds`
  gets one reminder delivered into the session that is still running, and is
  stopped after a further `no_progress_grace_seconds` (default 600) if nothing
  has changed. Terminally, an agent that reports failure while the container's
  post-execution git block found no commit is now classified
  `agent_no_progress` instead of `unknown`, and
  `agent_config.retry_on_no_progress` can create exactly one retry, optionally
  on a stronger model or a higher reasoning effort. Both keys are unset by
  default, so existing flows are unaffected, and a run with any workspace
  change is never nudged or stopped by the guard.
- Price overrides can be read, edited and removed in the console: the Cost page
  lists every override with its rates, effective dates and notes, and a model's
  detail page can drop its override and fall back to the catalog price.
- A model whose requests carry no price can be marked "unpriced is expected"
  (or snoozed for seven days) from the Models list or the model detail page.
  The marker is stored as `model-unpriced:<alias>` with a stable
  `unpriced:<alias>` fingerprint, so a new unpriced request does not bring the
  model back, and the Models count, the row badge and the inbox's
  "N models unpriced" item all honour it. Restore undoes it.
- Issue triage durably reuses executions for the same issue revision and project
  context across automatic events and manual single/batch runs. Verified issue
  assessments persist as bounded, versioned context for the existing readiness
  lifecycle; they do not authorize implementation. Triage execution keys receive
  HTTP 403 on mutating REST routes; scoped MCP assessments on their bound issue
  remain supported. Persistent agent execution,
  matrix runs and delegated triage runs are rejected because those paths cannot
  preserve the required execution scope and shared revision ownership.

- Model by label: `agent_config.model_by_label` maps a complexity label to a
  model and a reasoning effort, first match wins, evaluated at trigger time
  after the existing `model_routing` rules. A rule that only names an effort
  keeps the flow's model and asks it to think harder; Codex receives the
  choice as `model_reasoning_effort` in `config.toml`. The flow form in the
  console edits the list, the chosen label and effort are logged on the
  execution, and a label that arrives on an untrusted webhook payload can
  never introduce a rule of its own. The list is empty by default, so
  existing flows route exactly as before.

- Agent harnesses are told the context window and output ceiling of the
  model they run on. Codex gets `model_context_window` and
  `model_max_output_tokens` in `config.toml`, OpenCode gets
  `limit.context` and `limit.output` in its provider model entry. Each
  number comes from `ai_model.model_parameters` when an operator set one
  and from the vendored price catalog otherwise; when neither source knows,
  the setting is left out and one INFO line says so, so the harness keeps
  its own default rather than trusting a guess. Harnesses that assumed a
  small window were compacting early and re-reading context they already
  had.

- Persistent flow execution: a flow with
  `agent_config.execution_path = "persistent"` delivers the rendered prompt
  to `target_agent_id` as one audited Agent Control `send_message`. The
  execution binds the command id, takes its terminal status from
  `command_result` / `command_error`, and the flow timeout interrupts the
  session. Missing or offline targets fail at start; there is no ephemeral
  fallback.

- Cost summaries accept optional `include_breakdown=false` and repeatable
  `breakdown` selections while preserving the full response by default.
  The Cost console shows totals first and loads tab details independently,
  with section retries and protection against stale date-range responses.

- Pi and DeepSeek Harness agents: CLI installation and onboarding, console/API
  identities, ephemeral Docker/Kubernetes/private-runner flows, native tool
  approvals, lifecycle events, and message/interrupt control of active sessions.
  The shared `@preloop-ai/harness-plugin` connects both runtimes to Preloop.
  Pi MCP startup failures keep native tools blocked and log a sanitized
  category (HTTP status or OS error code) to stderr, not the raw exception.

- `run-flow` composite GitHub Action (`.github/actions/run-flow`) and a
  guide, `docs/guide/flows/github-actions.md`. The action installs a
  pinned CLI, triggers a flow with the payload piped through stdin, and
  fails the job on the execution's verdict, writing `execution-id`,
  `execution-url` and `status` outputs first so a later step can still
  post the link. With `mode: runner` it starts a one-shot ephemeral
  runner on the job's own VM, pins the execution to it with a per-run
  label, and stops it on the way out. The guide covers both modes, token
  setup, the double-review trap when a webhook already drives the same
  flow, and what changes on self-hosted GitHub runners.

- Private runners hold several executions at once (default 2, owner
  ceiling 1..32 editable in the console, `PATCH
  /api/v1/runners/{runner_id}/concurrency`). `--concurrency`,
  `PRELOOP_RUNNER_CONCURRENCY` and `runner.concurrency` set what the
  process will hold (flag, then env, then file, then 2). Halt and
  status are per execution. A connected process can only lower the
  ceiling, never raise it, and a process that does not report
  concurrency is treated as one slot, including a rollback to a
  pre-multi-slot CLI that reuses the same runner id. The migration
  carries live single-slot leases into `flow_runner_assignment`.

- One-shot ephemeral runner mode for CI: `preloop runner fg --once
  --ephemeral [--labels ...] [--wait-for-job 15m]` registers a runner that
  belongs to a single process, runs exactly one execution, prints its
  console URL, and unregisters on every exit path (clean finish, Ctrl-C,
  SIGTERM, SIGHUP). It never reads or writes `~/.preloop/runner.json`, so
  it cannot take over a persistent runner's identity on the same host, and
  it defaults its label to `ci-<hostname>-<pid>` so a pinned flow reaches
  that process and no other. The exit status is the job's verdict: `0`
  SUCCEEDED, `1` FAILED/STOPPED/TIMEOUT, `2` nothing leased within
  `--wait-for-job`. The control plane records the row as ephemeral and
  deletes it when the runner unregisters or its heartbeat lapses past the
  online grace, instead of leaving an offline row behind; the console
  Runners page badges one while it is connected.

- Portfolio Review preset (`portfolio-review`). Discovers the
  independently built projects in one repository from manifests and build
  descriptors, asks a human which of them to review, then starts one
  child execution per selected project per lens (docs currency, code
  health, release security audit) and parks while they run. The report
  aggregates the children's own result envelopes: per project the child
  execution id, its state and its recorded cost. Projects a cap never
  reached are listed under coverage and the run still completes. The
  security lens runs only where the project ships an SBOM; elsewhere the
  row reads `not_checkable` with the reason `no SBOM available` and buys
  one "add SBOM generation" follow up. A lens that is not on the flow's
  callable list is refused rather than skipped. The selection form also
  asks how deep to read and for how much: `max_cost_usd` is a ceiling
  the human sets, never a forecast, and fan out stops when measured
  spend crosses it. The agent itself holds no write tool, so it files
  nothing and opens nothing. Two platform steps run after it exits, each
  off unless the flow configures it. `report_publication` commits the
  generated report as one file on a stable `preloop/report/<slug>` branch
  built in a throwaway worktree and opens or updates one pull request
  against it; a byte-identical document commits nothing and records
  `identical_document`, and every failure degrades into
  `result.report_publication` from a closed vocabulary.
  `follow_up_filing` turns the rows a human approved at the gate into one
  tracker issue each, keyed on a stable follow-up id so a re-run files
  nothing twice, and writes the issue identifiers back into the stored
  result. Both keys are reserved to the control plane, so an agent cannot
  author a receipt for work it has no tool to do. Guide at
  `docs/guide/flows/portfolio-review.md`.
- `models.crud.billing_preflight` reports the entitled half of the fleet:
  entitled accounts per plan, how many of them sit at or over a given seat
  or agent ceiling (seats counted as active users plus live invitations, the
  way the seat gate counts them), and the same counts for a single account.
  Read-only aggregates, no names, emails or provider identifiers.
- The Sessions search box searches session content. A typed query goes to
  the ranked content search endpoint instead of the identifier filter, and
  results render per session with a few snippets each, every snippet carrying
  its timestamp and a tag naming why it matched. Opening a snippet lands on
  that turn in the transcript and puts the query, the session and the turn in
  the location, so the link is shareable and the back button returns to the
  results. An empty box goes back to the plain list. The page states what the
  answer could not do: a partial coverage notice when the corpus stops inside
  the range being searched, and the endpoint's degraded marker when semantic
  ranking did not run.
- Stopping a flow that is parked on the flows it started stops those flows
  too, at any depth. The parent leaves `WAITING_FOR_CHILDREN` before anything
  else, so a child finishing at that instant resumes nothing and the sweep
  never picks the run up again; a child that had already finished, or that
  finishes while the stop is in flight, keeps its status, its result and its
  cost. Each stopped child records why it changed, which the execution tree
  now shows, and the stopped parent records the coverage it reached and what
  the tree had cost. Docs in `docs/guide/flows/flow-delegation.md`.
- Session embedding scope. `session_embedding_setting` carries `scope`,
  `summaries_only` (the shipped default for a new account) or `full`.
  Under `summaries_only` the worker claims only a session's own title and
  summary chunk, which is about one short chunk per session instead of the
  roughly 40 a transcript produces, so 10k sessions cost about 60 MB of
  vectors rather than about 2.4 GB plus the index. `full` embeds every
  chunk, under the same daily cap. Changing the scope in either direction
  touches no vector that exists: narrowing stops new transcript chunks from
  the next pass, widening hands the untouched backlog back to the worker.
  Keyword search still reads the whole corpus. Read and write it at `GET`
  and `PUT /api/v1/runtime-sessions/settings/embedding`; an unknown scope is
  a 422.
- Every session content search is audited. One row per call through the
  existing audit path, with `action="query"`, `resource_type="session_search"`
  and a status of `success`, `denied` or `failure`; details carry the mode, the
  filters that narrowed the read, the result count and a stable hash of the
  query. The query text itself is stored only when the account sets
  `session_search_audit_store_query_text`, because a query is often the secret
  somebody is hunting for, and even then it is cut at 512 characters. An
  unknown-scope refusal echoes at most 64 characters of the caller string.
  A search made through the `search_sessions` tool is recorded with the agent
  as the actor and `source="mcp"`. An audit write failure is logged and never
  changes the search answer. Docs at `docs/guide/session-search-audit.md`.
- `search_sessions` built-in tool. An agent searches the runtime session
  corpus before repeating work: ranked results, one trimmed snippet per
  session, a match reason and the endpoint's degraded markers. Scope is the
  calling agent's own sessions; `scope: "account"` is refused by name until an
  operator grants it, never silently narrowed. The response is size-capped and
  reports what it dropped. Default-off, so a flow selects it in its allow-list
  or an account enables it on the Tools page, and an access rule that denies it
  stops the call. Docs at `docs/guide/agent-session-search.md`.
- Sessions similar to the one being read. `GET
  /api/v1/runtime-sessions/{id}/similar` ranks other sessions of the account
  against a stride sample of this session's own chunks, using vectors the
  indexing worker already wrote: nothing is embedded, no provider is called
  and no spend is recorded, so an account at its daily embedding cap still
  gets the list. A session is only compared with chunks carrying the same
  embedding model identity, and only `clear` chunks are probes or matches.
  Each result carries its best similarity plus a coarse band (`close`,
  `related`, `loose`); the console shows the band and keeps the number in a
  tooltip, because a cosine number reads as a measurement it is not.
  Everything the comparison could not do is named in a degraded block rather
  than raised: nothing indexed for this session, no other session in the same
  vector space, only part of a long session sampled, a time window applied.
  There is no default time window: the session worth finding is often an old
  one. The console shows the neighbours in a collapsed panel under the session
  replay, each entry linking to the other session with its matching passage
  inline. Ranking constants and band cut points are tunable and not validated
  against a labelled set; the decisions behind them are recorded in
  `docs/architecture/similar-sessions.md`.
- Saved session searches. `POST/GET/PATCH/DELETE
  /api/v1/runtime-sessions/search/saved` and
  `POST /api/v1/runtime-sessions/search/saved/{id}/run` store a query, mode,
  filters and snippet preferences under a name and re-run them, under the same
  `view_runtime_sessions` permission the search endpoint takes. Nothing about
  a past answer is stored. A saved search is private until its author shares
  it with the account, and only its author may rename, edit, share or delete
  it. A run reports every saved filter that no longer resolves (a deleted
  flow, a rotated api key, a key the filter schema no longer defines) and
  still applies the ones it can, rather than silently widening the search; it
  also says whether the ranking constants have moved since the search was
  saved, which is reported rather than pinned. A saved mode that cannot run
  today comes back as the search endpoint's degraded answer, not an error.
  See `docs/guide/session-saved-searches.md`.
- Semantic and hybrid ranking on `POST /api/v1/runtime-sessions/search`.
  `mode` accepts `keyword`, `semantic` or `hybrid`. The vector half only
  scores chunks stamped with the model that embedded the query, and the two
  candidate lists are fused by reciprocal rank (`RRF_K = 60`, both weights
  `1.0`, ties broken on session id; the constants are tunable and not yet
  validated against a labelled set). Every result says which half found it
  (`keyword`, `semantic`, `both`) and carries the similarity when the vector
  half scored it. A semantic half that cannot run (no account opt-in,
  deployment kill switch off, daily cap reached, provider failure, vectors
  from another model, backfill behind) returns keyword results with a named
  reason in the degraded block instead of an error, except in `semantic`
  mode, which returns an empty set with the same marker rather than a silent
  keyword fallback. Query vectors are cached per process for
  `SESSION_SEARCH_QUERY_EMBEDDING_TTL_SECONDS` (default 300, size
  `SESSION_SEARCH_QUERY_EMBEDDING_CACHE_SIZE`, default 256), so paging a
  result set does not re-embed the query; query embedding spend is recorded
  against the same daily cap as the indexing worker.
- A session is findable by its own generated summary. Persisting a session
  title and summary (plugin title hook, usage-import metadata, or a
  gateway auto-summary) writes one `session_summary` chunk into the search
  corpus, so a search for the words that describe what a session was about
  matches the summary sentence and not only the transcript. Regenerating the
  title rewrites that one chunk, and an identical regeneration (plugin title
  hook, usage-import metadata, or gateway auto-summary) changes nothing:
  `summary_updated_at` moves only when the text changes, so the corpus does
  not delete and reinsert an unchanged chunk. A session left with neither a
  title nor a summary keeps no chunk.
  Indexing failures are logged and never fail the title write.
- Callable-flows picker on the flow editor. When the delegation tool is
  on, the form lists the account's other flows (paging past the 100-row
  list default) and lets the operator choose which this flow may call,
  with optional per-entry ceilings. Entries that do not name a flow in
  the account get a row they can clear, but only once the full list has
  loaded. The field is omitted from a save that did not edit it, and
  from a save while the tool is off.
- Operator notes reach hook path agents. The permission hook writes the
  rendered note block into the Claude Code `PreToolUse` and Codex CLI
  `PreToolUse` `hookSpecificOutput.additionalContext`, and into the Cursor CLI
  `preToolUse` `additional_context`. Codex `PermissionRequest` and the Cursor
  `before*` hooks have no field that reaches the model, so a note claimed there
  is held for its session and rides the next tool call's carrying hook, once. A
  turn with no pending note produces the same response as before.
- `preloop sessions search` queries session content from a terminal
  through `POST /api/v1/runtime-sessions/search`. The query is the
  argument, `--from` / `--to` bound the time range, `--mode` picks the
  ranking mode and `--limit` pages past `--page-size` (at most 50) by
  offset. Default output is one readable block per session: identifiers,
  timestamps, why it matched and the matching turns. `--json` emits each
  response page exactly as the endpoint sent it; degraded markers, the
  indexed-through marker and the result count go to standard error so a
  piped payload stays clean. Exit status is 0 for results, 2 for no
  results and 1 for a failure, which prints one sentence rather than a
  server stack trace. Docs in `cli/README.md`.
- `preloop notes send` posts one operator note from the terminal to
  `POST /api/v1/operator-notes`. Name exactly one of `--agent`,
  `--session`, or `--execution`. The body is the argument, or stdin when
  piped. `--expires-in` is a Go duration between 60s and 7d; omitted, the
  server keeps the note deliverable for 24 hours. `--json` emits the note
  id and target only.

- `{{name|truncate(N)}}` prompt-template filter. `N` is a byte cap, the
  cut is on a UTF-8 boundary, and a marker names the full size so the
  agent can fetch the rest. Bare `|truncate` is 16 KiB. Preset 002
  (pull-request reviewer) caps the description at 16 KiB.
- Chunked agent launch-payload environment:
  `PRELOOP_AGENT_PROMPT_0..N` / `_CHUNKS` / `_BYTES` reassembled at
  `AGENT_PROMPT_FILE` (`/tmp/preloop/prompt.txt`), and
  `PRELOOP_INNER_SCRIPT_0..N` for the Kubernetes inner script.
  `AGENT_PROMPT` (and OpenHands `PROMPT`) is set only when the prompt
  is 64 KiB or less. Custom images must not require `AGENT_PROMPT`
  above 64 KiB. Docs in `ARCHITECTURE.md` and
  `docs/architecture/flows.md`.
- Flow-execution workers run up to `FLOW_EXECUTION_MAX_INFLIGHT` hosted
  monitors per process (default 10). The monitor loop is wait-bound; other
  worker pools stay serial. Helm sets `flowExecution.maxInflight` and a
  dedicated `flowExecution.databasePool` on the flow-execution pool.
- Issue triage on the standard issue tools. `get_issue` takes an optional
  `include` list (`label_catalog`, `revision`) that returns a fresh provider
  snapshot, the permitted complexity scheme and an expected revision.
  `update_issue` takes optional `expected_revision`, `assessment` and
  `complexity_label` and then returns the triage receipt. Triage writes are
  GitHub and GitLab only, require `edit_issues`, and follow the existing MCP
  approval path. No separate triage tools are advertised. The preset's
  triage-only write restriction is prompt-enforced; owners who want a
  mechanical gate can attach an approval policy to `update_issue`. Docs at
  `docs/guide/flows/issue-triage.md`.
- DORA agent-slice exports. `GET /api/v1/exports/asset-register` lists agents,
  tools, MCP servers, models, providers and runner hosts as one flat table
  with owners, first and last seen, and attached policies; it feeds an Art. 8
  ICT asset inventory and the agent-slice lines of an Art. 28 register of
  information. `GET /api/v1/exports/incident-candidates?from=&to=` lists
  failed executions, kill-switch activations, policy denies (persisted only
  with the Enterprise audit plugin), budget denials and gateway upstream
  failures, with timestamps, correlation ids and the affected agent, for the
  Art. 17 incident process. They are candidates: classification under Art. 17
  to 19 stays with the financial entity, so no severity, major flag or
  client-impact field is emitted. Both serve CSV or JSON, both are wrapped in
  the same manifest and digest as the CRA evidence pack, and both require
  `view_audit_logs` and audit themselves. Columns are identical in every
  edition; fields a deployment cannot record are empty and named in the
  manifest. Console buttons on the Audit page, `preloop export
  asset-register` and `preloop export incident-candidates` in the CLI, and
  docs at `docs/guide/dora-agent-slice.md`.

- Execution lineage fields on the flow-execution API response.
  `GET /api/v1/flows/executions/{id}`, `GET /api/v1/flows/executions`,
  and `GET /api/v1/flows/batches/{batch_id}/executions` now report
  `parent_execution_id`, `root_execution_id` and `delegation_depth` so a
  caller can tell a root run from a delegated child without reading logs.
  Executions that predate the columns, and every creation path that does
  not set lineage, read back as roots (no parent, no root id, depth 0).
- `run_flow` builtin tool: a flow execution can start another flow of the
  same account as a child of itself. Default off, so a flow opts in through
  `allowed_mcp_tools`, and the target must also be named on the flow's
  `callable_flows` allowlist. The call is asynchronous: it returns the
  delegation task record as soon as the child row exists and never blocks
  the calling turn. The child carries `parent_execution_id`,
  `root_execution_id` and `delegation_depth`. Refusals come back as rejected
  task records with a reason (`tool_not_allowed`, `flow_not_found`,
  `flow_not_callable`, `depth_exceeded`, `cycle_detected`,
  `fanout_exceeded`), each audited with the calling correlation id. Bounded
  by `FLOW_DELEGATION_MAX_DEPTH` (default 2) and
  `FLOW_DELEGATION_MAX_CHILDREN` (default 25, the matrix fan out ceiling).
  Docs at `docs/guide/flows/flow-delegation.md`.
- Cost ceilings for delegated children. `run_flow` takes an optional
  `max_cost_usd`, lowered to the calling flow's `max_usd_per_child` on the
  matching `callable_flows` entry and refused with `budget_exceeded` when
  the delegation tree cannot afford it. A ceiling covers a subtree, so it
  cannot be avoided by delegating one level deeper, and a refusal happens
  before the child row exists: children already running are never killed to
  make room. What a tree may commit is bounded by
  `FLOW_DELEGATION_MAX_TREE_USD` (default 50) and a child nobody named a
  ceiling for takes `FLOW_DELEGATION_DEFAULT_CHILD_USD` (default 2); either
  set to 0 removes that ceiling. Children of one execution now share a
  `batch_id`, so `GET /api/v1/flows/batches/{batch_id}/executions` rolls up
  a fan out's cost, tokens and tool calls with no new endpoint. Existing
  budget policies are unchanged: this is an admission rule layered on them.
- Execution tree on the execution page. A delegating run lists what it
  started: one row per child with the flow, the label the caller passed, the
  state, the duration and the cost, expandable to grandchildren and linked to
  each child's own page. A failed child shows its failure category and a
  refused one is visibly distinct, carrying no cost. The panel totals the
  subtree (launched, succeeded, failed, refused, cost, tokens) and shows the
  run's own cost beside that total rather than added to it. A run that
  delegated nothing says so in one line. Behind it,
  `GET /api/v1/flows/executions/{id}/tree` returns the execution, every
  descendant of it and a rollup over them in the same shape the batch listing
  uses; asking a child returns that child's subtree.
- `get_execution` builtin tool: a flow execution can read the state, cost,
  tokens and result of an execution it started, or of itself. Default off,
  like `run_flow`. Scope is enforced on the server and is exactly the caller
  and its descendants; a sibling, an unrelated execution of the same
  account, an execution of another account and an id that names nothing are
  all refused with the same reason (`execution_not_found`) and the same
  message, so a refusal cannot be used to learn what exists. The answer is
  the same task record `run_flow` returns: a failed execution carries its
  failure category on the status message, and the result comes back as an
  artifact only when the execution is terminal and `include_result` is set.
  A result larger than `FLOW_DELEGATION_RESULT_MAX_BYTES` (default 16384) is
  truncated, flagged and pointed at `GET /flows/executions/{id}/result`. One
  audit row per call, permitted or refused.
- `run_flow(wait=true)` waits for every child the calling execution has
  started. It waits in process for `FLOW_DELEGATION_WAIT_SECONDS` (default
  90) so a fast child never costs a park cycle, then parks the run on the
  new `WAITING_FOR_CHILDREN` status: the container, the runner and the
  runtime token are released and the flow timeout budget pauses, exactly as
  a park on a human decision does. The parent resumes as a new execution
  that natively continues the same agent session once every tracked child
  is terminal (completed, failed, stopped or refused), with one completion
  record per call in the trigger payload under `children` and a prompt block
  with one row per call: execution id, flow, label, final state, cost and a
  result pointer. The results arrive as that next turn, not as the return
  value of the `run_flow` call, which is the same honest limitation the
  human park has. A parent whose children are still running at
  `FLOW_DELEGATION_CHILD_WAIT_SECONDS` (default 6 hours) resumes anyway with
  an expired record for each of them; the children are not stopped. The
  execution monitor sweep recovers a parent whose resume never landed, and
  concurrent child completions resume it exactly once. Docs at
  `docs/guide/flows/flow-delegation.md`.
- Per-account flow-execution admission cap
  `FLOW_EXECUTION_MAX_RUNNING_PER_ACCOUNT` (default 5, Helm
  `flowExecution.maxRunningPerAccount`). The cap counts hosted
  executions only. Work assigned to a private runner is bounded by
  that runner's own concurrency and is not counted against the shared
  allowance. An account may override it through
  `account.meta_data["flow_execution_max_running_per_account"]`. A refused
  execution stays PENDING with `queued_reason=account_concurrency_cap`.
  One flow also keeps at most one active run per tracker object.

- Review runs can start from a previous execution. The trigger payload
  accepts `previous_result_execution_id` (an execution id or the `last`
  sentinel). The runner resolves that execution inside the same account
  and writes its stored result to `previous/result.json`, or a mismatch
  marker if it cannot. Schedules gain a bounded static `payload` (20 keys,
  4096 UTF-8 bytes) so a weekly subscription can name the baseline without
  a caller on the tick. Guide at `docs/guide/flows/repo-review-presets.md`.

- **CRA Article 14 reporting: the judgement and the clock**: presets 005 and
  006 now emit a `reporting` block instead of a bare `art14_candidates` list of
  KEV CVE ids. KEV membership says a vulnerability is exploited somewhere, not
  that this product is affected, and it carries no deadline. The block records
  `actively_exploited` (from named exploitation evidence), `affected` (from VEX
  or reachability, with the source named, `undetermined` when neither
  answered), `reportable` (exactly `actively_exploited AND affected is True`)
  and the three Article 14 deadlines computed in UTC from a single
  `discovered_at`: early warning at 24 hours, notification at 72 hours, final
  report at 14 days. The validator forces `undetermined` when the KEV fetch
  failed or the scan did not complete, so silence is not read as safety. The
  audit report cover prints an ARTICLE 14 REPORTING BOX and the new
  `cra.reportable_vulnerability` webhook event fires once per candidate,
  idempotent on (execution, cve). The obligation applies from
  11 September 2026. Preloop computes the judgement and the clock and does
  not file: there
  is no ENISA submission client, the payload carries
  `not_a_legal_determination` and `filing_is_manufacturer_responsibility`, and
  the filing decision stays with the manufacturer.
- **Record retention, legal hold and period export**: an account now states
  how long it keeps each class of record (audit rows, approvals, evidence
  pack records, runtime sessions, usage) in days, with a floor of 183 days
  (six months, the AI Act Art. 26(6) horizon) that a deployment can raise and
  nothing can lower, and a 365 day default.
  `GET/PUT /api/v1/retention/settings` and `GET /api/v1/retention/purge-preview`.
  A bounded background sweeper deletes what is past retention: batches of
  1000, a batch ceiling, a wall clock budget per pass and an off-peak UTC
  window, one audit row per class per pass with the cutoff and the count. It
  is **off by default** (`RETENTION_PURGE_ENABLED`), so an upgrade never
  silently starts deleting audit history, and `RETENTION_PURGE_DRY_RUN` gives
  the counts without the deletes. A legal hold
  (`POST /api/v1/retention/holds`, mandatory reason, actor recorded, audited
  on both place and release) freezes one execution, approval or evidence
  pack: the purge skips it and the evidence janitor leaves the ciphertext
  alone past `expires_at`, so a held pack is still downloadable. Evidence
  receipts now report the real `legal_hold` state instead of a hardcoded
  false; `object_lock` stays false because Preloop cannot verify a property
  of the storage layer beneath it.
  `POST /api/v1/retention/exports?start=&end=` returns a tar.gz of one period
  (audit rows, approvals, evidence receipts, holds) with a `manifest.json`
  carrying a sha256 per member and a digest over the member list, in the same
  shape an evidence pack manifest uses. The bundle is signed as of the entry
  below; the digests and the signature show the archive is the one Preloop
  built and has not been altered since, not that the records were true when
  they were written.

- **Tamper-evident audit log and signed, verifiable exports**: audit rows are
  now sealed into a per-account hash chain. A bounded background pass gives
  each row a `chain_seq`, the previous row's `row_hash` as `prev_hash`, and
  its own `row_hash` over a canonical serialisation, so an edit, a deletion
  from the middle or a reordering breaks every hash from that point on
  (`AUDIT_CHAIN_ENABLED`, on by default: it only adds hashes, it never
  removes a record). `GET /api/v1/audit/chain/status`, `/chain/verify`,
  `/chain/segment` and `/chain/checkpoints`; the segment endpoint serves the
  canonical payloads and stored hashes so `preloop audit verify` recomputes
  every hash locally, reports the first break with its sequence and row id,
  exits non-zero on a break, and says so when its verdict differs from ours.
  Every `AUDIT_CHAIN_CHECKPOINT_INTERVAL` sealed rows a checkpoint over the
  chain head is signed, which is the anchor a customer keeps off the
  platform. The retention purge raises the chain's `pruned_below_seq` floor
  as it deletes, so enforcing retention does not read as tampering.
  Each account gets an Ed25519 signing key, stored encrypted like other
  secrets, with the public half on `GET /api/v1/signing/keys` and rotation
  through `POST /api/v1/signing/keys/rotate` (retired keys stay published and
  their signatures stay valid). Period exports carry a detached
  `signature.json` over the manifest digest, and evidence packs are signed at
  capture with the signature served on the receipt and the download headers.
  `preloop evidence verify <archive>` checks both, and `--public-key` checks
  a bundle against a key you kept yourself, without contacting us.
  What this does not do, stated in the docs as well: a compromised server can
  forge a record before it is signed, and the chain proves order and
  non-deletion within the range it names, not that the server told the truth.

- **Approval windows on a human timescale, with parked executions**: an
  approval or question can now stay open for hours or days instead of the
  fixed 5 minutes. `approval_window_seconds` is a per-flow setting (flow form
  takes an amount plus minutes/hours/days) that overrides the workflow
  default, and `ask_user`/`request_approval` accept an optional
  `timeout_seconds` bounded by that window; an account can only tighten the
  cap through `meta_data.approval_window_max_seconds`. When the window is
  longer than the in-process wait (90 s by default,
  `APPROVAL_PARK_AFTER_SECONDS`), the tool returns a `parked_for_human`
  result instead of burning the window: the execution moves to the new
  non-terminal `WAITING_FOR_HUMAN` status and the container and runner are
  released. The decision (console, mobile, API or public link) enqueues a
  resume that restarts the same agent session through the existing `_resume`
  continuation path with the answer injected, and an expired window resumes
  with an "expired" answer so the agent finishes instead of failing with
  `cra_result_missing`. The per-flow `timeout_seconds` budget is paused while
  parked (only compute time counts), the resume claim is a single conditional
  UPDATE so a duplicate decision is harmless, and reminders re-notify at 50
  and 90 percent of the window. Executions list and execution page show
  "waiting for <who>, since <when>, expires <when>". Presets 006 and 014 set
  a 3 day window for interactive waiver collection.
- **CRA runtime result.json contracts and fail-closed CI gate**: versioned
  validation for presets 004–007 at the hosted and private-runner persist
  boundary, contradiction reconciliation, and `python -m preloop.cra.ci`.
  Default release policy is a clean pass; `pass_with_findings` is explicit;
  fail and unknown verdicts cannot be accepted. Evidence archives use the
  durable size caps, gzip/tar integrity, digest binding, and content
  fingerprints so a packed rejected decision cannot bind to an accepted
  API result when envelope/SBOM fields match. Known controller
  publication/provenance/dossier/verification annotations are ignored;
  unknown agent fields are compared. Claimed approvals and waivers fail
  closed when platform authority is unavailable; due-diligence matching
  requires an exact human `request_approval` operation (AI-judged and
  auto-approved rows are rejected). Interactive release-audit waivers
  bind stored `ask_user` answers (exact finding ids and human reason);
  ambiguous `request_approval` prose, including `waive_finding`, is
  not a waiver. KEV/CVSS gate thresholds come
  from trigger/CI `gate.fail_on_kev` / `gate.fail_on_cvss_gte` (default
  KEV or CVSS >= 9.0), never from model-authored `gate.policy` text.
  Webhook URLs are redacted in errors and the webhook POST is
  not retried. Guide: `docs/guide/flows/security-audit-presets.md`.

- **Supported-release vulnerability maintenance**: opt-in product/release
  inventory, one durable item per advisory/component, implementation then
  human approval then re-audit before a new baseline. Completion reads
  controller publication receipts and evidence artifacts; agent availability
  flags, test claims, and approval JSON are not authority. Guide:
  `docs/guide/flows/security-maintenance.md`. Presets `004`–`007` are
  unchanged; `011` remains the generic implementer and `014` is a
  conservative isolated-publication overlay.
- **Durable evidence transport**: hosted containers and private Docker
  runners can upload CRA evidence packs through the existing encrypted
  artifact API (`kind=evidence`) instead of the Kubernetes log channel.
  Retrieval verifies digest and account/execution binding and reports
  missing, expired and failed distinctly. Retention is configurable
  (`FLOW_EVIDENCE_RETENTION_HOURS`) and is not a legal hold. Guide:
  `docs/guide/flows/evidence-storage.md`. Status polls use the persisted
  receipt only (`kind=evidence`); download headers carry the verified
  digest. Tracking: issues #268, #386. Private Docker completions carry the
  trusted bootstrap `evidence_upload` outcome (`uploaded` / `failed` /
  `absent`) outside agent JSON so a failed final PUT cannot leave a stale
  trap artifact marked available. The upload outcome is emitted even when
  `result.json` is missing or invalid. WebSocket complete snapshots the
  leased job before publication close and lease clear so a direct-upload
  flag is not lost when `pending_job` is committed to null.

- **Product/release provenance mapping and isolated multi-repo publication**:
  optional `product_provenance` (`preloop.cra.product_provenance/v1`) names
  a supported release, build, SBOM digest, and constituent repos+SHAs.
  Product-mode audits reject duplicate, ambiguous, unauthorized, or
  mismatched mappings against pinned, then observed, checkout SHAs and
  supplied artifact bytes. A moving branch tip is not a verified checkout.
  Agent-written SHAs are declarations, not build attestation. A
  deterministic dossier manifest records raw versus annotated result
  digests and a `kind=evidence` receipt. Hosted and private isolated
  publication can publish the CRA code-repos-plus-compliance-repo topology
  with per-repo receipts; resume keeps branch/base/head history; local
  commits and partial remotes are not success. Optional
  `git_clone_config.publication_approval` binds a human platform approval
  to each frozen candidate `(repository, branch, base, head_sha)` before
  any writer lease is minted. A missing saved execution or flow, or an
  unreadable clone config, refuses the lease instead of treating absence
  as opt-out. Human decisions have `auto_approved_reason is None`. Default
  flows without that opt-in are unchanged. Isolated publication approval is
  requested through the builtin `request_approval` tool's optional
  `publication_candidates` (exact `repository_url`, `branch`, `base`,
  `head_sha` tuples). Context text is not authority. Ordinary callers that
  omit the parameter are unchanged. Managed execution and agent API keys
  cannot approve, decline, decide, or batch-decide a publication-authority
  request; human console/JWT and token-link decisions are unchanged. Guide:
  `docs/guide/flows/product-evidence.md`.

- **Per-flow label-based model routing**: a flow can store optional ordered
  rules in `agent_config.model_routing` that map current issue labels
  (`any` / `all`) to an account-owned model and compatible harness. The
  flow's selected model and harness remain the default. The chosen rule
  or default is recorded on the execution and pinned for retries and
  native continuation from the persisted source execution; webhook
  bodies, tracker payloads, and authenticated trigger JSON (including
  planted `_resume` / `_matrix` / `_model_routing`) are ignored. Guide:
  `docs/guide/flows/model-routing.md`. Legacy executions without a complete
  recorded model/harness require an explicit new run. Durable feedback blocks
  with `model_identity_unavailable` instead of silently adopting new defaults.
- **Private-runner host execution profiles**: a self-hosted runner can advertise
  named local CLI profiles (first slice: Cursor `agent` / `cursor-agent` with
  the operator's existing local login). Flows select only the advertised
  profile name; the control plane never receives an executable, argv, env, or
  Cursor auth store. Hosted compute rejects this path. Native success requires
  a structured Cursor stream-json result plus exit 0 (`completion_protocol:
  host_exec`); Docker jobs keep the Docker launch v1 contract. Isolated
  publication and native CLI `--resume` fail closed. Cursor usage follows the
  operator's Cursor plan, not Preloop billing. Tracking: issue #450.

- **Account emergency halt**: audited gateway/tool/flow controls, persistent
  console banner, frozen approval deadlines and durable managed runtime stop
  requests with explicit termination confirmation. Recovery is staged, records
  a reason and preserves outstanding stops across process restart or re-enable.
- **Issue readiness and merge completion audits**: store reviewable acceptance
  contracts, authorize pickup using an existing project-configured label, and
  independently audit provider-verified merged code at its exact SHA. Explicit
  reconciliation can authorize revised scope after a prior implementation ends,
  preserving execution history; audit comments and bounded follow-ups deduplicate.

- **Approved flow environments and workspace recovery**: optional pinned profiles
  provide bounded setup and isolated services. Hosted executions can retain encrypted,
  scoped checkpoints and recover unpushed commits plus dirty/untracked files. Private
  runners retain leased local workspaces with quota and expiry controls. Raw private
  custom images remain supported without a named profile.
- **Issue Triage Assistant first slice**: rewrite of preset
  `issue-triage-assistant` for `issue_opened` / `issue_updated` (legacy
  `issue.opened` clones still match). Manual Run triage on a single issue
  or up to 25 selected issues via `POST /flows/run-preset`. Proposals only:
  comment plus `result.json`, no label apply, no `create_issue` /
  `update_issue`. See [issue-triage.md](docs/guide/flows/issue-triage.md).

- **Publication verification gate**: implementation flows can set
  `git_clone_config.verification` (`mode: gate` plus a trusted test
  profile). The runner re-runs required checks on the exact commit about
  to be published and refuses the push/PR when they fail or cannot run.
  Failures are classified as `verification_failed` (a required check ran
  and failed) or `verification_blocked` (a required check could not run).
  The automated-issue-implementation preset ships with the gate on and a
  conservative default that refuses non-docs code changes until operators
  add repository-specific rules.

- **`control_last_heartbeat_at` on managed agent summaries**: Agent Control
  presence now exposes the last WebSocket heartbeat timestamp on
  `ManagedAgentSummary` (list and detail, OpenAPI, TypeScript type) so the
  age of the signal is readable when debugging replica disagreement.

- **Codex ChatGPT-OAuth model auto-registration**: when Codex CLI (or any
  OpenAI-protocol client using a ChatGPT subscription-OAuth credential)
  asks for a `gpt-*` / o-series / `chatgpt-*` model the account has not
  registered (for example `gpt-6-astra` after a Codex update), the gateway
  lazily creates a sibling `AIModel` sharing the same OAuth secret and
  binds it to the requesting agent instead of answering 404. OpenAI remains
  the authorization boundary; `preloop models sync` still cannot discover
  against those credentials. Flag:
  `MODEL_GATEWAY_CODEX_FAMILY_AUTOREGISTER_ENABLED` (default on).

- **Native (no Docker) dev environment**: `docs/native-dev.md` describes
  running PostgreSQL, NATS, the API, and Vite on one host. `Dockerfile.dev`
  installs those system packages without copying the app;
  `.cursor/environment.json` uses it for Cursor Cloud.

- **Per-flow timeout budget**: `timeout_seconds` on a flow (create/update
  API, preset YAML, 60..86400 seconds) sets the wall-clock budget for one
  execution; unset keeps the deployment default
  (`FLOW_EXECUTION_MAX_WAIT_SECONDS`, 3600). A run that overruns it fails
  with a message that names the budget that expired, so a stuck run is
  distinguishable from work that legitimately needs longer. The PR reviewer
  preset ships with 1800 and the release security audit with 7200.
- **In-place completion nudge**: when an agent exits cleanly without
  confirming completion, its own container now reminds it once, on the same
  harness session and workspace, to write `result.json` and print the
  completion sentinel. The reminder runs before any push or PR creation and
  can never repeat a side effect, is bounded to one round
  (`FLOW_COMPLETION_NUDGE_TIMEOUT_SECONDS`, default 300; disable fleet-wide
  with `FLOW_COMPLETION_NUDGE_ENABLED=false`), and appears on the execution
  timeline as `completion_nudge`. Runs that used to fail as "exited 0 but
  did not produce the success sentinel", the largest failure class on
  staging, now mostly confirm themselves. For runtimes that cannot resume a
  session (Gemini, Aider, OpenHands, remote runners) a written
  `/workspace/result.json` is accepted as the completion signal instead.
- **Issue-implementation pickup and PR-comment resume**: `update_issue` can add a GitHub reaction (eyes on pickup) with no other fields. Flow prompts can use `{{execution.url}}`. Opening a PR records its URL on the execution, so a human comment on that PR restarts the same flow on the same branch. Unmatched comments do not start a run. Native CLI `--resume` is a follow-up (#356).
- **`preloop agents refresh` (alias `sync`), `preloop models sync`, and `POST /api/v1/ai-models/sync`**: refresh rewrites managed model sections of onboarded agent configs from the account catalog; models sync (and the endpoint) pull newly released provider models into that catalog using stored credentials.
- **Opt-in scheduled model-catalog sync**: `MODEL_CATALOG_SYNC_SCHEDULED_ENABLED` (default false; helm `config.modelCatalogSync.*`) runs the same discovery as `preloop models sync` for every account, attributing audit events to the `model-catalog-sync` system actor.
- **`preloop usage hook` accepts harness-agnostic events**: stdin is
  auto-detected as Cursor hooks (unchanged), generic NDJSON
  (`preloop.usage.event.v1`), or Codex CLI session rollouts. Codex
  one-shot import uses `--from codex --file`. Guide:
  `docs/guide/usage-hooks.md` (old `cursor-usage-hooks.md` path kept as
  a stub).

- **`resolve_sbom_upstreams` builtin (default-disabled)**: maps vendored
  Arduino/PlatformIO SBOM components (name + version) to an upstream
  repository URL and version-shaped tag candidates via the public library
  registries. A resolution requires a registry-confirmed name AND version
  match with a usable repository URL; everything else is unresolved with a
  reason. Default-off so regular sessions do not pay the tools/list context
  tax; security-audit presets 005 (SBOM Exploit Check) and 006 (Release
  Security Audit) allow-list it.
- **CRA result.json contract**: the four security-audit presets pin
  `/workspace/result.json` as a versioned contract (`preloop.cra.sbomaudit/v1`,
  `vulnscan/v1`, `releaseaudit/v1`, `duediligence/v1`). Tests parse each YAML
  Required shape, require the honesty line, validate example artifacts against
  those keys, and reject banned claims (`compliant: true`, `ce_mark: true`,
  "Article 14 filed").
- **CRA / AI Act evidence runbook**: rewrite of
  `docs/guide/flows/security-audit-presets.md` as a manufacturer-facing
  runbook for the shipped Apache presets (SBOM Verify, SBOM Exploit
  Check, Release Security Audit, Component Due Diligence). Opens with
  what the pack is not (Regulation (EU) 2024/2847; Art. 14 reporting
  from 11 Sep 2026; full CRA 11 Dec 2027; Preloop does not file Article
  14 reports), then the `result.json` contract aligned to the YAML
  prompts, a copy-paste CI hook (`workspace_files` plus poll `/result`
  and retain `/evidence`), and honest limits. Not a conformity
  assessment, CE marking, or certification.
- **Model I/O content policies**: instance policies can `allow`, `deny`,
  or `require_approval` on `model.request` and `model.response` using
  the existing policy engine. Built-in detectors cover PII, prompt
  injection heuristics, and a local moderation ruleset. The console
  restores `/console/policies` (sidebar next to Tools;
  `/console/governance` redirects there) as a rule-centric page. Describe
  a change edits the current policy with the account default model and
  shows a unified YAML diff that must be Saved. YAML import/export
  round-trips the new targets. Streaming buffers until the assembled
  response can be evaluated (deny cannot retract tokens already sent).
  See `docs/guide/model-content-policies.md`.
- **Private-cluster Helm install**: `helm/preloop/README.md` documents a
  ClusterIP + ingress install with private registry pull secrets, existing
  Postgres, Kubernetes Secrets (not values committed to git), and mounting a
  private CA via `extraVolumes` / `extraEnv` (`SSL_CERT_FILE`). Example
  overlay: `helm/preloop/values-private-cluster.yaml`. Compose and Helm are
  the supported install surfaces; this repo does not ship Terraform.
- **OpenAI-compatible upstream TLS**: LiteLLM completions and model
  discovery honor `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE`
  (and `PRELOOP_SSL_VERIFY=false` as a last resort) so a private
  OpenAI-compatible base URL such as `https://gateway.internal/v1` works
  with operator PKI. Public OpenAI, Anthropic, and OpenRouter keep the
  default trust store (including an `openai-compatible` model whose
  endpoint is `https://openrouter.ai/api/v1`).
- **OTLP export for gateway and MCP telemetry**: optional OpenTelemetry
  export (disabled by default) emits GenAI spans for governed model
  calls and MCP tool calls, including `gen_ai.conversation.id` when a
  runtime session id is present. Token and cost attributes match the
  `ApiUsage` row for that request. Exporter errors are logged and never
  fail the user-facing call. Helm `otlp.*` values and
  `docs/guide/observability-otlp.md` cover a generic collector, Langfuse
  OTLP ingest, and Datadog OTLP ingest.
- **GitLab `issue_labeled`**: an Issue Hook whose `changes.labels` adds
  a label now normalizes to `issue_labeled` (remove-only is
  `issue_unlabeled`). Filter field `added_labels` is set on GitHub and
  GitLab.
- **Alibaba Cloud Model Studio (Qwen)** as a model provider: the add-model
  dialog names it, existing rows keep the provider id `qwen`, and Fetch
  Models lists the live catalog for the region the API URL names (Beijing,
  Singapore International, a Singapore workspace host, US), with the key
  link following that hostname to the right regional console. The chat
  adapter covers streaming, tool calls, provider usage, thinking controls
  and ephemeral cache markers; omni, speech-to-speech and translate SKUs
  are matched by family token and hidden from the chat picker. Costs are
  estimates: Singapore International USD list tariffs from the native
  catalog seed the map, live `GET /api/v1/models` prices overlay it per
  host and region, and CNY sites stay unpriced rather than guessed.
  Time-banded Singapore International SKUs use Model Studio night hours
  (22:00-08:00 UTC+8). Mixed leftover audio/vision rates stay unpriced
  when usage reports those token classes. AI approval policies honour
  the configured region.
  Docs: `docs/guide/alibaba-model-studio.md`.
- **AWS Bedrock** as a model provider. The add-model dialog asks for an
  access key, a secret key, an optional session token and a region in place
  of the API URL and key pair, and discovery lists foundation models live
  from the Bedrock control plane (`list_foundation_models`), filtered to
  ACTIVE text-output chat models; embedding, image and video ids are
  dropped. Rejected credentials answer 401, and a small bundled catalog is
  the fallback only when boto3 is missing or the control plane is
  unreachable. Secret material is masked in serialized copies the way
  `api_key` already is; submit stores the credential blob the existing
  Bedrock completion path parses plus `meta_data.provider_runtime.region`.
  `preloop agents onboard` for Claude Code warns when a truthy
  `CLAUDE_CODE_USE_BEDROCK` survives in the launching shell, naming the AWS
  variables exported beside it, because that routes traffic past the
  gateway's budgets, policies and accounting.
- **Operator notes**: a short instruction from an identified human to a
  running agent, delivered at its next turn boundary. `POST` and `GET
  /api/v1/operator-notes` send and list one against an agent, a runtime
  session or an execution, and `POST
  /api/v1/operator-notes/{note_id}/cancel` withdraws an undelivered one.
  Sending takes `control_managed_agent` and is audited before the API
  answers the author. The gateway appends a claimed note
  to the outbound body as a trailing user message in the protocol's own
  shape, after policy enforcement and before anything reaches upstream, so
  no harness polls and a turn with no note costs nothing. Notes live on the
  agent-control table behind a `kind` discriminator and `claim_note` is an
  exactly-once UPDATE, so a retry cannot deliver the same note twice. The
  console carries an Operator notes composer on the agent page and on a
  live execution, showing each note's state (pending, delivered with
  channel and turn, acknowledged, cancelled, expired) and letting an
  undelivered one be withdrawn. Docs at `docs/guide/operator-notes.md`.
- **`send_note` builtin tool**: an agent can note another agent, session or
  execution, default off, through the same store, envelope and delivery
  rail a human note uses; the only new fact is the author, which the server
  stamps and the sender cannot choose. The default scope is descent: a run
  may note the runs it started, at any depth, and nothing else, keyed on
  lineage the platform wrote rather than an argument the caller passed. A
  sibling, the run that started it, and a caller with no lineage are
  refused before target resolution completes. Wider than descent is a
  grant, not a setting: the refusal falls through to a rule evaluation on
  `send_note` and only an explicit allow widens it, so deny,
  approval-required and evaluation failure all fail closed. Every refusal
  writes one `agent.note_scope_denied` audit row. Every console surface
  that renders a note names the author and the credential kind, and the
  sessions list reports per row how many notes a session received and who
  wrote the most recent one.
- **A subagent session records its parent**: runtime sessions carry a
  nullable, indexed `parent_session_id`, derived only where a harness says
  so on the wire (OpenCode's `X-Parent-Session-Id`, and a Claude Code
  subagent turn that still sends the parent's session id alongside
  `X-Claude-Code-Agent-Id`), and the usage-hook ingest path carries the
  `parent_conversation_id` it already reports onto the row the same way.
  Null means lineage unknown, not an error: an incapable harness, a hostile
  or oversized value, and a session that names itself all leave a null
  parent with the session still created. The parent is stored as a real
  session row id, looked up or created so a subagent that reaches the
  gateway first cannot race its parent into a second row, and is
  write-once. Per-harness findings in
  `docs/guide/subagent-session-identity.md`.
- **Every approval is attributed to its agent, key, session and run**:
  `approval_request` gains `api_key_id` (nullable FK, `ON DELETE SET NULL`,
  so revoking a key does not erase the history it produced), and the MCP
  creation paths (the builtin and proxied tool gate, the approval wrapper,
  the dynamic MCP server) record who was asking instead of nothing. The
  console renders one attribution line on every approval surface ("Agent x,
  Key y, Session z, Flow run w"), each part linked and each part omitted
  when nothing names it, with an id shortened to eight characters rather
  than falling back to a label nobody can click. Approval email and push
  name the agent when the request carries one, and keep the previous
  subject, lead line and subtitle verbatim when it does not.
- **`POST /openai/v1/embeddings`** on the gateway, beside chat completions
  and responses, with the same authentication, account-scoped model
  resolution, kill switch, budget preflight, retry ownership and usage
  accounting: one call lands one `ApiUsage` row with its account, key,
  model, prompt tokens and catalogue-priced cost. The ledger and the event
  copy of the response keep the model, the usage and the count and width of
  the returned vectors, not the float arrays; the caller still gets the
  vectors. Embedding models are now kept when the vendored price catalogue
  is refreshed (46 rows added), so the recorded cost comes from the
  catalogue.
- **Full-repo review preset family**: three read-only whole-repo presets
  sharing one skeleton, `008-architecture-strategy-review` (declared intent
  versus observed structure), `009-repo-code-health-review` (five health
  lenses over a sampled pass) and `010-standards-compliance-walk`
  (payload-named standards to a requirement register, refusing to run
  without a named standard), plus `016-docs-currency-review` as a fourth
  lens: it extracts five checkable claim types from a project's
  documentation (entry points, services, dependencies, environment
  variables, build or run commands), verifies each against the code with a
  recorded search, and emits a drift list of claim, document pointer and
  what the code shows under `preloop.review.docscurrency/v1`. Prose
  quality, tone and completeness are never reported and no documentation is
  ever written. Shared guarantees: command-only inventory, deterministic
  sampling with declared coverage, depth and budget knobs, empty MCP
  allowlists, a 006-style evidence pack, freeze-floor drift, evidence
  pointers on every claim, and a register that can never upgrade a verdict.
  Security lenses stay with the 004 to 006 audit family, referred to and
  never duplicated. Every report in the family now opens with the same
  one-page three-box verdict cover 006 mandates, adapted per lens and with
  the verdict sentence first; `result.json` is unchanged. Guide at
  `docs/guide/flows/repo-review-presets.md`.
- **The release security audit can be scoped to one project**: payload
  `project_path` makes one project inside a larger repository the unit of
  audit, the way the code health review already takes a path selector. SBOM
  lookup, the gap register file walk and every evidence pointer stay inside
  that path, and the result envelope records what was audited in an
  additive nullable scope block; no path means the whole repository and
  unchanged behaviour. A project with no SBOM of its own is reported
  `not_checkable` with its reason. This family verifies SBOMs and never
  generates them, so there is no fallback to manifests and never a
  neighbour's SBOM.
- **Per-source screening matrix and governed waiver inputs** for presets
  005 and 006: `db_resolvable` becomes a component-by-source coverage
  matrix, with `osv_purl` and `osv_git` (OSV git-range and commit queries
  through the `vcs_url` qualifier) as database sources and `nvd_cpe` and
  `osv_distro` labelled as heuristics, one negative control per source, the
  full matrix in `evidence/source-matrix.json`, and cover-page coverage
  lines derived from it. Heuristic hits never enter the severity gate.
  Preset 006 accepts an optional human-authored waiver file (id, reason,
  author, date) factored into the gate deterministically: an unwaived fail
  stays fail, every entry is echoed verbatim in `evidence/waivers.json` and
  listed on the cover page, and a model can never author a waiver.
- **Opt-in repo-audit MCP**: tools that emit classifiable SHA-plus-path
  rows, never values, so the release security audit can freeze a gap
  register instead of rediscovering the same findings on every run.
- **Generic Automated Issue Implementation preset**: the OSS implementation
  flow has one job, to read the issue, implement it, test, lint, commit to
  the checkout and report in `result.json`. Pushing and opening the pull
  request stay with the flow (`git_clone_config.create_pull_request`), so
  the agent carries no tool that can publish anything, and eligibility is
  decided by `trigger_config`, which already filters labels, instead of a
  prompt guard. Guide at
  `docs/guide/flows/automated-issue-implementation.md`.
- **PR feedback continuation is configurable from the console**: a flow
  form can turn on continue-implementation-after-PR-review and edit its
  controls, and a successful execution that published a pull request offers
  a preview of the follow-up on the execution detail page before it is
  adopted. Turning the option on does not merge a pull request. Guide at
  `docs/guide/flows/durable-implementation-feedback.md`.
- **Weekly model price review preset and a reviewed price feed**: preset
  `015-weekly-model-price-review` (disabled by default, cron Monday 06:00
  UTC) compares supported provider prices with the catalog, records
  first-party evidence, and prepares a pull request carrying the price
  fixes and a reviewed runtime feed. It publishes that pull request and
  never merges it or activates a price on an account. The optional
  reviewed-feed service runs in each API, dedicated gateway and worker
  process and fetches an operator-controlled HTTPS JSON artifact every six
  hours (`MODEL_PRICE_REFRESH_URL`, `MODEL_PRICE_REFRESH_ALLOWED_MODELS`,
  `MODEL_PRICE_REFRESH_INTERVAL_SECONDS`; an empty URL, the default,
  disables polling), so publishing a new artifact updates current estimates
  without restarting them. Docs at `docs/guide/model-price-refresh.md`.
- **A model's price is visible and settable on its page**: a Pricing card
  reports input, output, cached-input and per-request price in USD per
  million tokens plus which source produced them (an account override, the
  model's own configuration, the provider catalog, or nothing at all, which
  is why some requests land unpriced). `GET
  /api/v1/ai-models/{model_id}/pricing` resolves in the gateway's own
  order, so the card cannot claim a price the
  cost estimator would not use. Editing writes an account price override in
  force from a date the operator picks; an empty field stays empty instead
  of becoming $0, because "we do not know" and "free" price differently,
  and a saved price then offers "Apply to past usage since <date>", which
  reprices every gateway row in that window and reports how many changed.
  `POST /api/v1/ai-models/{model_id}/pricing/fetch` reads the prices
  OpenRouter publishes and fills the form without saving, because a price
  rewrites
  what past requests cost; a provider that publishes nothing says so on the
  button instead of failing when pressed.
- **Unpriced and zero-priced requests are counted apart**:
  `get_gateway_usage_by_model` now returns `unpriced_request_count`,
  `zero_priced_request_count`, `failed_request_count` and `last_request_at`
  on the same unpriced condition the account-level summary uses, so the
  Attention list can tell a hole in the price list from a free tier.
  Unpriced stays a warning; zero-priced becomes a low-tone item with one
  Expected action. An account override in force counts as a price,
  including $0, while an override that is off, not started or ended prices
  nothing. A server that sends neither count falls back to the old test on
  estimated cost, so nothing disappears.
- **Each budget period carries a forecast**: a global budget row shows a
  straight-line projection under the spend ("On track for $120.00 by Sep
  30"), amber once the forecast passes the soft limit and red once it
  passes the hard one. The projection is linear and says so in its tooltip.
  Nothing is shown before a tenth of the period has elapsed, where one
  expensive minute after midnight would forecast a five-figure day, nor for
  all-time budgets, which have no end to aim at. Period bounds come from
  the server when it sends them; otherwise the console mirrors the server's
  alignment, weeks from Monday included.
- **Activity feed, Inventory box and Users tab on the console Overview**:
  the feed is one time-ordered column (a tone dot, one line, the time, and
  a link to the most specific page that can act on it), filled from the
  last 24 hours of the audit timeline and kept up over the topics the page
  already subscribes to, capped at 30 rows and deduped by event id, with
  successful gateway calls and session heartbeats dropped. A row expands in
  place onto the fields that matter for its kind, a tool line leads with
  the caller, and a run of identical tool lines folds into one row with a
  count. From 1200px the feed is a sticky rail bounded to the viewport with
  its own scroll. The Inventory box puts four counts in tab labels over one
  table (agents, flows, models, tools), reuses the Usage card's range
  rather than offering a second one, and remembers the tab in
  localStorage. On Cloud and Enterprise a fifth Users tab lists who is on
  the account, their role, when they last logged in, how many agents they
  own and what those agents spent in the range; OSS is one operator per
  account, so the tab is absent rather than there and empty.
- **An agent's available models are editable in the console**: the Models
  and Spend tab gains an allow toggle per configured AI model plus a manual
  override for aliases that are not configured yet, persisted through the
  existing governance PUT. Budget edits no longer derive `allowed_models`
  from the budget keys, so a model can be granted or revoked without also
  being given a budget. Generated agent configs now list every authorized
  gateway model at session start instead of only the primary one (the
  primary stays the default), so the harness model picker shows what the
  console granted.
- **User profile avatars**: `avatar_url` and `avatar_source` on the user
  row, filled from the SSO provider's picture (Google, GitHub, GitLab) or
  by upload through `PUT /api/v1/users/me/avatar` and removed with the
  matching `DELETE`. An upload is validated, EXIF-stripped, cropped to a
  centre square, resized to 256x256 and stored as a base64 data URI.
  Precedence is manual upload, then the SSO image, then the initials
  placeholder, so an SSO refresh never overwrites a picture somebody chose.
- **`GET /api/v1/auth/users/me` returns `id`, `account_id` and `team_ids`**
  (teams inside the caller's own account, ordered by team name), purely
  additive on the wire. A client can now answer "is this pending approval
  waiting for me?" against a workflow's `approver_user_ids` and
  `approver_team_ids` instead of reading an `id` that was never there.
- **`@preloop-ai/opencode-plugin`**: an in-process OpenCode plugin that
  routes tool-permission approvals through Preloop Agent Control, mirroring
  the openclaw and Claude Code integrations, and forwards operator turns
  and stop commands from Agent Control into the local OpenCode session with
  delivered, acked and result status events and message-id dedupe. The
  opencode, openclaw and hermes plugins also refresh the gateway model list
  on WebSocket open and at session start, deriving the `GET /models` URL
  from the Agent Control WebSocket URL and reusing its bearer token, so a
  model granted in the console reaches the local picker without restarting
  the agent.
- **`preloop cursor`**: interactive `preloop cursor` is a TTY passthrough,
  because cursor-agent only emits structured events in `--print` mode.
  `preloop cursor run` injects stream-json, ships the usage it can measure
  as estimated, and never fabricates token counts. Docs in
  `docs/guide/cursor-cli.md`.
- **Per-conversation rollup for imported usage**:
  `imported_usage.usage_by_conversation` on `GET /api/v1/cost/summary`
  extends the existing imported-usage block rather than adding an endpoint,
  and the console cost summary renders it. Estimated and reconciled costs
  are separate fields per conversation and are never combined, a sum with
  no contributing rows stays null rather than 0, rows with no conversation
  id (CSV and JSON batch imports) are excluded, and
  `parent_conversation_id` is surfaced so a subagent conversation can nest
  under its parent thread.
- **Cloud billing surfaces (billing plugin only)**:
  `/console/settings/plan` renders the public pricing cards and comparison
  table from one shared component, with the account's own plan marked, an
  annual default, and a per-card action: an upgrade applies immediately and
  quotes the prorated amount, a downgrade or a move to Free takes effect at
  period end and never refunds, and an account with no subscription goes
  straight to checkout. An anonymous click on a cloud plan opens Stripe
  checkout for that plan and interval; the completed session creates the
  account and the welcome page collects the name and password, with the
  address marked verified because checkout supplied it, and a cancel at
  Stripe returns to the pricing page saying nothing was charged and no
  account was created. Someone who registers without a plan sees a one-time
  trial step on their first console visit, with the answer recorded before
  Stripe opens, so declining, cancelling, or a trial that ends without a
  card all land on Free and the step does not come back. A usage nudge
  banner replaces the upgrade prompt that used to open on first load: one
  line per limit at or past half of a plan ceiling, with the number in it,
  dismissable per limit and repeated at the next band (50, 80, 100
  percent), from `GET /api/v1/billing/nudges`. A 404 from that route means
  no nudges, so an OSS console renders no banner, no history cutoff row and
  no modal. The emergency (kill switch) controls move to
  `/console/settings/emergency`, off the billing surface.

### Changed

- The issue implementation preset asks for a commit at each milestone, with
  the first one within 20 minutes of the first edit and WIP commits
  explicitly allowed, so a run that is cut short keeps the work it already
  did instead of leaving an empty branch. Phase 1 now asks the agent to read
  by range with `grep -n` and `sed -n` instead of reading whole files, which
  leaves context for the edits. Flows derived from this preset are flagged
  with `preset_update_available`.

- Enable the Policies console by default for users with policy permissions.
  Operators can still hide it with `PRELOOP_POLICIES_CONSOLE=false`.

- CI prefers a matching system Python (through a venv) and only then
  falls back to `actions/setup-python`. The action has no Debian 12
  builds, so a self-hosted bookworm runner with `python3.11` already
  installed used to fail before any test ran. Distro Python is PEP 668
  managed; the venv is what makes `pip install` legal. Needs
  `python3.11-venv` on Debian. Public `ubuntu-latest` jobs are
  unchanged: they have no system 3.11, so they still use setup-python.
- Self-hosted backend shards run in a `python:<version>-bookworm` job
  container and reach Postgres by service hostname, so they do not bind
  host 5432. Two runner processes on one VM can run shards together.
  Public `ubuntu-latest` backend jobs stay on the VM with
  `localhost:5432`.
- Self-hosted GitHub runners are extra CI capacity, not a replacement
  pool. Frontend, plugins, and coverage stay on `ubuntu-latest`. Backend
  keeps its eight hosted shards by default; idle self-hosted Linux/X64
  runners take only overflow shards (the tail of the matrix, in a
  `python:<version>-bookworm` job container so they do not bind host
  5432). Sending every test job to three VMs serialized the suite and
  was slower than public runners.
- The setup-ci-python composite invokes its helper via
  `GITHUB_WORKSPACE`, not `github.action_path`. The latter is a host
  path and does not exist inside the self-hosted job container.

- Session embedding that was already opted in now embeds only a session's
  title and summary (`summaries_only`) after this upgrade. There is no
  flag that keeps the previous "every chunk" behaviour. An account that
  wants the old behaviour sends `PUT
  /api/v1/runtime-sessions/settings/embedding` with `{"scope": "full"}`.
  Narrowing deletes no existing vector; widening hands the untouched
  backlog back to the worker.
- Brand pricing config: `landing.pricing.deployment_options` is no longer
  read. The Dedicated tab is `landing.pricing.dedicated` (same card-plus-table
  shape as Cloud) with optional `cloud_label`. A leftover
  `deployment_options` key is ignored and will not render. EE brands.yaml
  already ships the replacement block.

- Helm gateway Deployments set `PRELOOP_SERVICE_ROLE=gateway` (API pods
  set `api`). `create_app` lazy-imports control-plane routers so a gateway
  process does not load flow orchestration or MCP HTTP. LiteLLM defaults to
  its bundled price map (`LITELLM_LOCAL_MODEL_COST_MAP=true`) unless the
  operator already chose otherwise. Account-governance, live-price
  negative, and Responses-capability caches cap at 4096 entries, and
  LiteLLM's retained stream-chunk list is dropped after cost copy.
- Gateway memory request is 768Mi (limit 2Gi). HPA minReplicas 2 / max 5
  with a 90% memory target. Hosted idle RSS is ~650Mi; a 256Mi request
  made HPA report ~250% and pin at maxReplicas while CPU was idle. More
  replicas copy that idle RSS. Use maxReplicas for real CPU/traffic, not to
  paper over an undersized request. Search-corpus indexing is queued off
  the response path, bounded by `GATEWAY_USAGE_INDEX_QUEUE_MAX_PENDING`
  (default 256) and `GATEWAY_USAGE_INDEX_QUEUE_ENABLED`. Dedicated gateway
  pods still run no audit-seal, retention, or optimization passes, so at
  least one `api` or `all` process must remain.
- CodeQL advanced setup uploads SARIF so Scorecard SAST sees every push and
  pull request. Disable GitHub default CodeQL setup or the upload is
  rejected.
- `execute_flow` / `resume_flow_execution` NATS publishes set `Nats-Msg-Id`
  `{task}:{execution_id}` so the 2m duplicate window collapses reaper
  republishes of the same unclaimed execution.
- Preset 001 (Issue Triage Assistant) writes remaining scope, acceptance
  and readiness onto the issue body and applies a complexity label.
  Operators who sync this preset to linked flows move from a
  proposals-only assessor to an issue writer.
- Failed implementation publication keeps the configured PR/MR when
  commits were already pushed. A failed `result.json` no longer refuses
  publication: the publisher opens a disclosed, non-closing PR/MR with
  `Refs` and the execution link. Configured verification still gates new
  pushes.
- **CRA VEX suppressions are applied before the severity gate, not after it**:
  preset 006 asked for VEX and the gate in one breath, so a run could escalate
  a finding to a human and then annotate it as `not_affected`, which made
  authoring VEX cost an approval interrupt instead of saving one. Order is now
  stated and deterministic, and `gate.vex_suppressed` must equal the set the
  body implies, field for field. A status only suppresses with a non-empty
  justification beside it: a bare `not_affected` stays in the gate, where
  before it was dropped from the gate silently. `affected` and
  `under_investigation` never suppress.
- bcrypt 5.0.0 raises on secrets longer than 72 bytes instead of truncating.
  New passwords stay capped at 72 characters. Login and `current_password`
  do not: hashing and verify use bcrypt's 72-byte prefix so existing longer
  passwords still authenticate (the same truncation passlib used to apply).
  Forgot-password remains available to set a new password under the cap.
- CRA `dossier_manifest.evidence` no longer reports a run's evidence pack as
  `missing` while `evidence-status` reports it `available`. The dossier is
  built before finalize persists the captured pack, so `load_evidence` sees a
  stale row; the orchestrator's in-memory captured receipt (the same receipt
  finalize stores) now fills that window, and a genuinely failed or expired
  DB receipt stays authoritative.
- The flow form only offers PR-dependent options where they apply. PR review
  and CI follow-up render when "Create a pull request on commit" is checked,
  and the success comment on the triggering issue also requires a tracker
  trigger with at least one issue or comment event. Hidden sections are
  preserved byte for byte in the submitted payload, since a flow can also open
  its pull request through the MCP `create_pull_request` tool.
- Security-maintenance repair: rebuilt SBOM ingest after approval, controller
  checkout from frozen publication records (not agent-writable `HEAD.txt`),
  per-component screening, background reconcile without
  GET, per-request approval policy, and managed-credential denial on console
  approval routes. Recheck removal is derived from the submitted SBOM bytes
  (advertised CycloneDX/SPDX JSON), not from model inventory omission.
  Baseline acceptance requires exact `release_id` and the digest of the
  supplied SBOM bytes on the controller envelope. The initial-baseline audit
  is scheduled through
  `POST /api/v1/security-maintenance/releases/{release_id}/baseline/audit`,
  which commits the execution then dispatches it through the existing flow
  trigger path.
  Omitted or null SBOM component lists, unsupported format versions, and
  malformed nesting cannot prove component removal.
- Abandoned security-maintenance dispatch claims expire after the same
  interval as flow-execution recovery (default 120 seconds). Sweep and the
  initial-baseline retry route redeliver a still-`PENDING` execution id;
  a live claim is not duplicated, and a started or finished execution is
  not restarted. Legacy `dispatching` records without a timestamp are
  treated as expired. Claim helpers flush and re-read the locked row and
  bound execution with `populate_existing` so a second session cannot
  finish or redeliver from a stale identity-map copy.
- Security-maintenance audit and recheck completion observes frozen Git
  bundles even when isolated publication is off. A hex40 pin plus
  `git_clone_config.repositories[].repository_url` produces a controller
  `product_provenance` mapping; agent `HEAD.txt` and forged
  `sha_status=verified` rows cannot establish checkout. Hosted and
  private post-exec export `evidence/branch.bundle` for those opted-in
  audits even with no code changes, no target branch, and publication
  off. The export does not commit, push, open a pull request, or mint
  writer credentials. Isolated publication is unchanged. The mapping is
  checkout observation, not signed build attestation.

- **Issue-duplicates AI errors use `{code, message}`**: `GET /issue-duplicates/check` and `POST /ai-suggestion` return `detail` as `{code, message}` instead of a string. `no_default_ai_model` is HTTP 422; `ai_model_error` (model-call failure) is still HTTP 500. Clients that parsed `detail` as a string need to read `detail.message`.

- **GitHub merged PRs emit `pull_request_merged`**: a closed-and-merged pull request is no longer normalized as `pull_request_closed`. GitLab Job Hooks expose `build_name` / `build_status`, and GitHub issue close exposes `state_reason`, so flows can filter `deploy:staging` success and merge-completed closes. The event pickers list Job Event and Deployment.

- **GitHub CI backend tests run in parallel, across 8 pytest-split shards**:
  the backend unit suite is sharded across GitHub Actions jobs with
  pytest-split, each with its own Postgres, so PRs are no longer gated on a
  single ~12-minute pytest process. Four shards left group 1 as the
  wall-clock pole (~7-9m vs ~3-4.5m), so eight `duration_based_chunks`
  slices split that first quarter in half. Coverage from the shards is
  combined before the 60% floor is applied.

- **Blog posts can show a hero image**: `og_image` in frontmatter is
  rendered as a figure under the tags on the post, as a linked thumbnail
  on `/blog`, and a missing `og_image` logs a build warning.

- **Policies console hidden behind `policies_console` (off by default)**:
  the page is still being reworked, so `/api/v1/features` now advertises
  `policies_console: false` unless an operator sets
  `PRELOOP_POLICIES_CONSOLE=true`. Instance admins (`is_superuser`) still
  see the sidebar link and the page. A direct `/console/policies` URL
  without access renders the usual permission-denied surface instead of an
  empty shell, and `/console/governance` still redirects there. Backend
  policy APIs are untouched, and per-tool policy on the Tools page is
  unaffected.
- **Policies page reworked into a working editor**: primary actions
  (Describe a change, Add rule, Import YAML, Export YAML) now live once in
  the view header, matching Tools, so Export is no longer duplicated and
  Import no longer hides inside the YAML tab. The YAML tab is a live editor
  over the active policy: it loads the current export, validates through
  `POST /api/v1/policies/validate` and shows schema errors inline, and only
  applies YAML that validates. Version history stays below the editor and
  the format example moved into a collapsed section.
- **YAML editor Save shows a diff first**: editor Save now uses the same
  `previewPolicyFile` flow as Import YAML, so applying a full policy cannot
  silently drop rules, MCP servers, or workflows. Validate-before-save,
  inline schema errors, Revert, and version history are unchanged.
- **Public markdown routes come from discovered content files**: `lit-app`
  registers `/terms`, `/dora`, and other static pages from
  `BRAND_CONFIG.static_markdown_pages` (Vite scans `content/<brand>/*.md`
  and `resources/*.md`). Nginx serves any `/<slug>.html` the build emitted
  instead of an allowlist. OSS does not hardcode EU instrument paths; EE
  adds a page by dropping a markdown file.

- **Provider model pickers are live-only**: bundled fallback catalogs
  are gone. A failed or keyless listing returns an empty picker with a
  safe `source`/`error` reason (timeout, network, empty_response,
  missing_endpoint, sdk_missing, missing_key, auth) instead of a stale
  guess. OpenAI STT/TTS ids are filtered from the same live
  `GET /v1/models` list. The pricing table is unchanged.
- **README is the product intro, not the operator manual**: ~390 lines
  down to ~200. Locked category line and lead, install + evidence first,
  ops (TLS, SMTP, Agent Control internals, QM proxy, smoke tests) moved
  to docs.preloop.ai and in-repo docs. Agents get a repo map
  (ARCHITECTURE.md by section, AGENTS.md, CONTRIBUTING.md). Capability
  pass after inventory: Flows and Talk named; Audit/AI Act pack is
  Cloud/Enterprise (`audit_logs`); `preloop policy apply` next to the
  YAML sample; trackers as flow triggers; imported usage in Cost.
- **ARCHITECTURE.md is an index of per-subsystem chapters**: subsystem
  docs moved to `docs/architecture/*.md`. The index is the map; read
  the chapter for the subsystem you are changing. Flows architecture
  lives at `docs/architecture/flows.md`. Empty leftover headers in
  `docs/architecture/overview.md` were removed. Redaction comments
  in `approval_service` point at `docs/architecture/security.md`.
  Frontend test/auth conventions that were only in
  `frontend/CLAUDE.md` now live in `frontend/README.md`; the stale
  file is not restored.
- **Named-instrument EU pages**: SaaS landing can ship `/cra-readiness`,
  `/dora`, and `/nis2` next to `/ai-act-readiness` when those markdown
  files exist. Each page names the regulation and article or date.
  Homepage FAQ can repeat the not-a-law-firm disclaimer. Evidence packs
  stay Apache presets, not an edition gate. Page titles and descriptions
  are brand-parameterized, and the footer links only the regulation pages
  a build actually pre-rendered.
- **Editions table lists differences only**: OSS is one operator per
  account. Users, teams, and RBAC are Cloud / Enterprise. Cloud is
  managed hosting; Cloud and Enterprise include support plans. Dropped
  Yes/Yes capability-tour rows and overclaims (CEL, AI-driven/quorum
  evaluation, AI Act pack, chargeback/forecasting as edition gates).
  CEL, AI-driven approvals, and quorum evaluation are OSS. Chargeback
  and forecasting stay Cloud / Enterprise cost features; they were
  dropped from the table because they are not users/teams/RBAC
  edition gates, not because they went away.
- **CRA / AI Act evidence named as an OSS use case**: README intro and
  What-you-get name the security-audit presets (`result.json`) as machine
  evidence, not a conformity assessment. Editions table still lists only
  users, teams, and RBAC.
- **Overview Top Models shows a preview per model**: each model lists its
  top four agents/flows/sessions by spend or usage, with a See N more
  control when there are more. Expanded groups cap nested sessions the
  same way so a busy model cannot dominate the card.
- **Codex onboarding is config-only**: `preloop agents onboard` no longer
  installs a `~/.local/bin/codex` PATH wrapper. Codex only requires a
  process environment variable when `env_key` or `bearer_token_env_var` is
  set; if `env_key` is set and the var is missing, Codex errors and never
  falls back to an inline token. Desktop onboarding writes
  `experimental_bearer_token` and inlined MCP `http_headers` instead, so
  Homebrew's `codex` can run without a wrapper. The Preloop runner still uses
  `env_key` because it launches Codex as a subprocess. Re-onboarding
  removes leftover Preloop wrappers. Gemini CLI still uses a wrapper
  because it reads gateway credentials from the environment.
- **Cloud and Self-hosted are the top-level axis of `/pricing`**: both tabs
  render through the same card row and comparison table, so they cannot
  drift into different layouts, and the tab bar is full width under the H1
  with `role=tablist` and its own one-line lead per tab. Monthly versus
  Yearly is a compact pill above the card row, shown on Cloud only, and it
  rewrites the price lines without changing the set of plans or table rows;
  Self-hosted editions are quoted, not bought. Price formatting moved into
  one module shared by the hydrated card and the server-rendered markup, so
  a crawler and a browser read the same sentence from the same numbers, and
  every plan follows one rule instead of the Business card carrying a
  special case. The default Self-hosted tab label is "Self-hosted"; the
  `dedicated` config key and the plan ids are unchanged.
- **Console visual refresh**: card, alert and empty-state styling is
  unified on the proposed dark glowing treatment, header action buttons are
  de-duplicated instead of appearing once in the view header and again in
  the list, empty states across trackers, flows, agents and governance
  share one pattern with the action that fills them, flow executions gain
  filters and copy actions, an audit event can be linked to and copied, the
  Overview gives model names room and ages its "Updated ... ago" line, and
  a custom agent's owner is told what that agent can actually do. Talk is
  also in the agents list kebab, disabled with the rest of the menu when
  Agent Control is not connected; cards and canvas nodes keep their own
  button rather than gaining a duplicate.
- **The Usage card keeps its numbers up while a new range loads**: the last
  range stays on screen at 60% opacity with a spinner in the header instead
  of dropping back to skeletons, the card says "from rollup" when the
  server reports the totals came out of a pre-aggregated rollup, and it
  adds "Long ranges take longer" under a year that has been loading for
  more than two seconds. A server that does not roll up sends neither
  provenance field, and the card then claims nothing about where the number
  came from.

### Fixed

- **`@preloop-ai/openclaw-plugin` 0.3.1**: `config.enabled=false` now
  registers nothing (no Agent Control channel, no tool-call hook), matching
  the manifest. Previously the flag was advertised and ignored (#857).
- Refresh the vendored model price catalog so Gemini 3.8 Flash is priced from
  the catalog, cache-read rate included, for both the `google` and `gemini`
  provider spellings (#850).

- Apply response content policies to returned reasoning and thinking text as
  well as final answers, including buffered streams and reasoning summaries.

- Private runner registration and the WebSocket hello send an empty
  `host_exec_profiles` list when none are configured, and registration
  accepts JSON `null` so older clients cannot be locked out (#838).
- Keep repeated model policy approvals on the application event loop, including
  background optimization jobs, so pooled database connections remain usable.
- Hermes fail-closed errors name the config file that was read and the
  `HERMES_HOME` / `HOME` values that selected it, so a systemd user unit
  pointing at a different YAML is visible. Discovery prefers the candidate
  (`config.yaml` or `config.yml` under `$HERMES_HOME` then `~/.hermes`)
  that actually contains `preloop.control`. Offboard, `preloop agents
  restore Hermes`, and `preloop agents install-plugin Hermes` restart the
  gateway the same way onboarding does, and on Linux print `hermes-*`
  systemd user units with the exact restart command. Guide:
  [hermes.md](docs/guide/hermes.md). `preloop-hermes-plugin` 0.3.1.

- Alibaba Model Studio flow estimates cover the Singapore International
  native catalog, not only chat SKUs. `GET /api/v1/models` is fetched
  without a text-generation filter so image, embedding, TTS, ASR, omni,
  and time-banded DeepSeek rows keep their first-party list prices.
  `deepseek-v4.1-flash` uses Model Studio night hours 22:00-08:00 UTC+8.
  Reviewed feeds round-trip `time_bands` instead of crashing or flattening
  a 2x idle/busy gap. Omni usage that reports audio or vision tokens on
  prompt or completion fails closed instead of using the text chat pair.
  Native rows that publish no prices stay unpriced. See
  `docs/pricing/reviews/2026-09-19-alibaba.md`.
- Claude Code onboarding through AWS Bedrock keeps the Bedrock inference
  profile (`us.anthropic.claude-sonnet-4-5-20250929-v1:0`) instead of
  rewriting `/model` selectors such as `sonnet` to the Anthropic Messages
  name `anthropic/claude-sonnet-4-5`. Gateway completions use LiteLLM's
  Converse route (`bedrock/converse/<id>`). A leftover slash-form vendor
  name is rewritten to the dotted Bedrock id
  (`anthropic.claude-sonnet-4-5`). Discovery also lists system inference
  profiles (`bedrock:ListInferenceProfiles`); a permission miss keeps
  foundation model ids and logs a warning.
- Native MCP calls commit remaining database work on success and roll back on
  failure or cancellation. Database errors are sanitized in both raised errors
  and compliance batch results, while unrelated provider errors retain their
  original status and detail. Failed batch items no longer poison the next
  item's database transaction (#805).

- Isolated publication checks receive the exact published base/head range and
  retain profile, environment and selection evidence. Successful checks can be
  reused only inside the controller for identical execution, artifact, profile
  and runtime inputs after confirmed teardown. Unavailable checks and runtimes
  are classified as `verification_blocked`, separately from failing tests.
  Failed durable repairs keep their latest workspace and conversation while
  recovering the prior PR binding through validated execution ancestry,
  including explicitly adopted publishing executions. New commits still pass
  the current verification gate before publication.

- Saved flow details expose the effective publication policy, including ungated
  legacy flows and configuration blockers, without claiming that configured
  isolation is an execution verification receipt.
- Hosted workspace recovery preserves never-pushed branches and their base
  commit identity across repeated checkpoints. Remote absence, divergence and
  connection failures have distinct outcomes. Codex command transcripts no
  longer masquerade as container/setup failures. The optional direct-checkpoint
  Helm overlay supports 64 MiB archives with matching proxy limits.

- Codex CLI enrollments share one OAuth SecretReference per managed agent
  instead of minting a second single-use lineage per model family. A
  re-onboard of a split pre-fix enrollment repoints family rows onto the
  live sibling secret (newest `last_verified` / `updated_at`), rather
  than rotating another grant and tripping provider reuse detection.

- Private-runner launch and server logs report the configured container image,
  including the legacy `docker_image` alias, instead of the harness default.
- CI feedback uses bounded current-head GitHub Actions job evidence to separate
  runner setup failures from code failures. Startup failures and explicit
  pipeline infrastructure reasons use bounded escalation rather than code repair.
- Agents in a split Kubernetes deployment call the gateway Service instead
  of the API Service. API pods run `PRELOOP_SERVICE_ROLE=api` and never
  mount `/openai/v1`, so a model row without an explicit
  `meta_data.gateway.url` sent every model call to a 404 and failed the
  flow execution with no upstream request. The chart now renders
  `PRELOOP_MODEL_GATEWAY_URL_K8S` (`gateway.inClusterUrl`, default
  `http://<release>-gateway:80/openai/v1`) on the API and worker pods, and
  the resolver falls back to the sibling `-gateway` Service. Runners keep
  using the public `${PRELOOP_URL}/openai/v1`. See
  `docs/operations/model-gateway-url.md`.
- The console keeps a model's `meta_data.gateway.url`. Enabling gateway
  routing from the model page, or saving any edit in the model modal,
  rebuilt the gateway block from three fields and dropped the URL written
  by `preloop agents onboard`.
- Tree-stop and child-wait tests bind the session factory to an object
  that still looks like a Session. GitLab sets `INIT_TEST_DATA=true`,
  so `TestClient` lifespan seeds via `next(get_db_session()).query`,
  and a contextmanager-only stub made those client tests ERROR at
  setup with `Database setup failed`.
- The log-persistence backpressure test waits long enough for a
  saturated sqlite pool inside a self-hosted job container. Overflow
  shards run there; a 5s/10s budget passed on `ubuntu-latest` and
  timed out on the VMs.
- GitHub CI overflow-plan tests compute `backend_plan` in Python, so
  GitLab's unit image (no `jq`) can still pin hosted-first routing.
- Backend shard routing indexes `backend_plan` with `matrix.group`.
  GitHub expressions reject minus, so `matrix.group - 1` made the
  workflow file invalid and no GitHub CI job could start. The plan
  array is 1-based (dummy `null` at index 0).
- Issues similar-duplicates tests drop coalesced GETs between cases,
  so a later spec cannot join an earlier in-flight `/issue-duplicates`
  response and render zero rows.
- The upgrade e2e checks out the 2026 `pro` plan, not the withdrawn
  `teams` id. Free accounts see the AI-titles upsell hint on the
  sessions list again. Custom-agent e2e opens the wizard from
  "Onboard existing agent". Overview e2e treats an empty gateway card
  as first-usable.

- A plan withdrawn from sale (`plan.is_active = False`) is grandfathered
  only for a subscription somebody is paying for, or for a trial of it that
  is still running. An ended or cancelled trial, a cancelled subscription,
  and an `active` row with no provider subscription id behind it all resolve
  to the default plan instead of keeping the withdrawn plan's terms and
  name. The rule lives once, in `preloop.models.crud.entitlement`, and is
  applied by `entitled_subscription`, `get_active_for_account` and the
  billing preflight aggregates, so console, checkout and operator counts
  agree. Operator note: a grant hand-provisioned on a withdrawn plan without
  a provider subscription id stops resolving when this ships. Count those
  rows before deploying (newest subscription per account, status `active` or
  `past_due`, plan row with `is_active = False`, provider id null or blank);
  re-establish any that are real by reconciling them against the provider,
  or by moving the account onto a custom plan row, which is on sale by
  construction and never subject to this rule.
- Code scanning and Code Quality findings on main: report-publication
  logs only closed-vocabulary outcomes, session-search credential
  redaction uses length-bounded patterns that still consume a labelled
  value past 4096 characters so it cannot leave a plaintext tail, the
  in-repo flow-trigger workflow checks out the default branch and
  installs a checksum-verified CLI from that tree's `scripts/install-cli.sh`
  instead of piping curl to sh, and the remaining CodeQL quality notes
  (unclosed publication fds, lock-file Close, unused locals/imports,
  mixed returns, test lambdas) are cleared.

- The console upgrade modal repeats what the server said instead of
  "Unexpected checkout response". `startCheckout` resolves a `refresh`
  answer (asking the billing views to re-read the subscription summary and
  returning the reason), surfaces the server's sentence for any other
  action, and keeps the redirect path. A deployment refusal such as
  `catalog_not_synced` now reaches the dialog word for word.

- The stale-claim reaper no longer re-publishes every unclaimed execution
  from every worker on every pass. One replica runs the pass per interval
  (a database lease), an execution nobody claims is re-dispatched on a
  doubling delay recorded on the row (30s, 60s, 2m, ... up to
  `FLOW_EXECUTION_REDISPATCH_BACKOFF_MAX_SECONDS`, default 900), and a pass
  that finds flow tasks already queued undelivered publishes nothing.
  Recovery of an execution whose owner died is unchanged: a claim clears
  the backoff, so it is adopted inside one stale window. Each pass logs one
  summary line with its counts instead of a line per candidate.
- Agent launch no longer fails with `exec /bin/bash: argument list too
  long` when a rendered prompt or Kubernetes inner script exceeds
  Linux `MAX_ARG_STRLEN` (131072 bytes). The prompt and script travel
  as base64 chunks. A pre-launch guard refuses a payload that reaches
  or exceeds the per-string or total budget, with a named
  `runner_error`. OpenHands (the default `agent_type`) uses the same
  transport. Refs #609.
- A labeled trigger matches the label the event carries, not the issue's
  whole label list. A flow already active on that issue or pull request
  coalesces further triggers instead of starting another run.

- GitHub App trackers keep their installation binding when edited. The
  edit modal used to run the API-token path: `POST
  /api/v1/trackers/test-and-list-orgs` built a token client for a tracker
  whose `auth_type` is `github_app`, offered the `personal` login instead of
  the installation's numeric owner ids, and saving replaced the scope rules
  with ones that matched no project. Both `test-and-list-orgs` and
  `list-projects-for-org` now build the client from the tracker's
  installation (same as the scanner) when `tracker_id` refers to an App
  tracker. `TrackerResponse` gains `auth_type`, `oauth_installation_id` and
  `github_installation_target_login` so the console can tell App trackers
  from token trackers; the edit form no longer asks for a token. A new
  App tracker is scoped to the installation being bound only, not to every
  installation on the account. When the App is already installed on the
  target account (GitHub shows its Configure page and never calls the setup
  callback), the add form offers a "Use an existing installation" picker
  next to "Connect with GitHub".

- Optional gateway session-summary failures no longer page as primary gateway
  outages or retry generation after every request. Failed primary requests skip
  summaries; successful calls use a bounded refresh cadence and isolated state.
- Native Responses forwarding to OpenCode Zen preserves authentic caller identity
  headers so the provider receives the original client identity for eligibility
  checks. Upstream credentials remain separate.

- Hosted OpenCode preserves each model's Responses or chat-completions protocol,
  including title generation and mixed model inventories. Known OpenCode Zen
  Responses models and explicit native overrides use the matching SDK adapter.
- Gateway retries no longer multiply with hidden SDK retries. Transient failures
  retain bounded recovery, explicit protocol mismatches return a terminal error,
  and native Responses can recover from a disconnect before body output begins
  without replaying an emitted stream. Handled upstream SDK errors no longer
  appear as unhandled application failures in Sentry.
- Gateway incident alerts share a bounded reservation across replicas. A local
  throttle remains available when the broker cannot be reached.

- **`workspace_files` beside `payload` is no longer silently ignored**: a
  manual trigger body shaped `{"payload": {...}, "workspace_files": [...]}`
  was accepted with 200, stored on the execution, and seeded nothing,
  because every reader looked only inside `payload` while the neighbouring
  `product_provenance` key had a top-level fallback. Both keys now use one
  lookup: inside `payload` first, then beside it. Declaring `workspace_files`
  in both places is a 400 rather than a silent winner. The same lookup now
  feeds the container seed environment, the trigger-time budget check, the
  `_workspace_file_paths` audit stamp and the evidence pack manifest, so a
  run's manifest digests the files it was actually given and records the
  declared source wherever `product_provenance` sat in the body.

- **A `product_provenance` mapping is usable on SBOM-only flows**:
  `repositories[]` was mandatory, so a flow with `git_clone_config: null`
  (preset 004) had no accepted body at all: omitting the list was rejected as
  incomplete and supplying it was rejected as unauthorized. `repositories` is
  now optional when `sbom.digest` identifies the product, and a mapping with
  neither is still refused. Naming a repository the flow does not clone is
  unchanged, still refused.

- **A malformed product mapping no longer consumes an execution**: shape
  validation (schema, identity, `repositories[]`, SBOM digest and path) runs
  at the trigger (manual and webhook) and answers 400, the way the
  workspace-seed budget check already did, instead of creating an execution
  that immediately fails.
  Contract errors name the schema, the offending key and
  `docs/guide/flows/product-evidence.md`. Fact-dependent checks (declared SHA
  versus observed checkout, declared digest versus supplied bytes) still run
  during the execution, where the facts are.

- **The manual trigger refuses reserved keys instead of carrying them**:
  `_resume`, `_answers`, `_answers_prompt`, `_feedback_prompt`, `_ci_failure`,
  `_workspace_file_paths` and `_subject` are platform-written control state,
  and a forged `_resume.source_branch` reached the agent and decided which
  branch it cloned and pushed to. They now get a 400 naming the key. Other
  top-level keys stay free-form and usable as template variables. `_matrix`
  and `_model_routing` keep their existing stripped-and-recomputed contract.
- **`tool_calls_count` was 0 on runs that used MCP tools**: the log parser
  matched three phrasings the runner never prints, so nothing incremented the
  counter, and the execution page read only agent-derived logs while the
  executions list also counted runtime session activity, so the two could
  disagree. The parser now matches the runner's own `mcp: <server>/<tool>
  started` marker (the started form only, so a call counts once) and the
  metrics take the largest of parsed logs, recorded activity and the stored
  rollup. Largest and not sum: a call is usually recorded twice, once by the
  agent and once by the server that served it.
- **A derivable CRA verdict label is corrected instead of discarding the
  audit**: a run that measured everything correctly but wrote
  `pass_with_findings` next to its own `minimum_elements.passed: false` was
  rejected whole as `cra_result_invalid`. The persist boundary now retries once
  with the verdict the body implies. Only the label moves, every measurement is
  persisted as submitted, the correction is escalation only (`fail` is never
  softened), the corrected document is re-validated in full so a second defect
  still fails closed, an incomplete run is never repaired, and the body records
  `verdict_corrected` with the submitted value and the reason.
- **A drift report and a null `drift` field can no longer both be true**: a
  release audit that completed its drift comparison and then stopped at a
  waiver question emitted an incompletion envelope with `drift: null` next to
  `artifacts.drift_report` naming a real file, which reads as no drift at all.
  `drift` is now allowed on the envelope for the release audit schema only, it
  is validated in full there, and a named report and a populated field imply
  each other in both directions. The verdict stays `error`, so the release is
  still denied.
- **`evidence-status` reported `integrity_verified: false` on packs that
  verify**: the field promised an integrity judgement and delivered "this
  endpoint did not look". It is now a three-state `integrity` (`verified`,
  `not_checked`, `failed`) plus an `integrity_note`, with the boolean kept for
  compatibility and true only for `verified`. On the legacy transport the poll
  hashes the archive it already has and answers `failed` with the observed
  digest on a mismatch, rather than letting the download be the first place
  anyone finds out. The direct transport answers `not_checked`, because a poll
  does not decrypt ciphertext, and `GET .../evidence` repeats the same word in
  `X-Preloop-Evidence-Integrity-State`.
- **`GET /flows/executions/{id}/artifacts` 401 explains itself**: that route
  pair is the runner's artifact transport and only ever accepts a minted
  `flow-artifact` capability, but `openapi.yaml` published it under
  `bearerAuth` as though an operator could call it, and the refusal was one
  word. Both routes are dropped from the published schema (no generated client
  or frontend referenced them) and the 401 now names the error code and the
  audience, sends a `WWW-Authenticate: Bearer realm="flow-artifact"` challenge
  and points at `GET .../evidence` and `.../evidence-status`. The reply names
  no execution and no artifact, and the route still answers 401 rather than
  404: undocumented is not disabled.
- **An approval that should park the run no longer ends it**: when the
  routing approval workflow had `async_approval_enabled` set (the shipped
  "Default Approval Workflow" does), `require_approval` returned its
  `pending_approval` payload before it reached the park handshake, so no
  window length could park the execution. The agent got an answerless
  result, wrote its incompletion envelope and exited, and the run was
  completed and failed closed while a human still held the question. Both
  paths now go through one `_park_and_build_payload` helper, so the
  decision to park is made in a single place. The monitor loop also
  re-checks for a park request in its terminal branch: the park is written
  by another process and observed on a 5 second poll, so an agent that
  exits inside that window used to be finalized first. A parked run is no
  longer fail-closed by the CRA persist boundary, since a park is not a
  release. Observed on staging execution
  `e42c6086-f637-4d18-be09-2395c4d488ca`, approval
  `6a7cd2dc-a9f8-4fa5-9870-b834f5bc1db2`: the waiver was answered 2 minutes
  20 seconds after the run had already been marked FAILED, against a 3 day
  window.

- **The failure message names the field that classified the run**: a
  result artifact rejected on its `verdict` reported `status=None`, which
  named a key the CRA incompletion envelope does not carry. The override
  now reports the field that actually decided on both the terminal exit
  and the sentinel-grace path, and records it on the milestone as
  `signal_field` / `signal_value`.

- **Preset sync no longer drops fields on existing presets**:
  `scripts/sync_flow_presets.py` updated existing global presets from a
  hand-maintained dict that omitted `approval_window_seconds`,
  `timeout_seconds`, `runner_pool`, `custom_commands`, `webhook_config`
  and `schedule_config`, and its change detection compared only 8 fields,
  so a preset whose only change was one of those was reported up to date.
  Create and update now derive from the same `FlowCreate`, and drift is
  computed over every field a preset can set. Effect: the 3 day approval
  window that presets 006 and 014 declare reaches the flow row instead of
  falling back to the 300 second default. A preset key that no schema
  claims is now logged rather than silently ignored.

- **Talk stays clickable on the agent page in a narrow container**: an
  action that renders its own element has no click handler an overflow
  menu item can call, so folding it produced a menu row that did nothing.
  Those actions now stay on the row, their width is reserved when the
  rest fold, and they are not clipped by the row's hidden overflow.

- **Console list bulk bar no longer shifts the table**: selecting rows
  swaps the bar into the existing toolbar instead of inserting a strip
  above the list, and the bar offers "Select all N" for the current page.

- **Hosted isolated publication keeps the controller `trusted_publication`
  receipt on the persisted result**: `_attach_product_evidence_records`
  still strips any agent-authored copy, then reattaches only the
  controller-passed receipt so resume can rebind. Omitted repository
  `clone_path` now defaults to `workspace`, then `workspace-2`, matching
  isolated bind/resume. Guide: `docs/guide/flows/product-evidence.md`.

- **Maintenance checkout uses frozen publication records**: `HEAD.txt` in an
  evidence archive is not release or build provenance. Recheck matches the
  candidate SHA against controller-verified `product_provenance` repositories
  (`sha_status=verified`) and isolated publication receipts.

- **Security-maintenance sweep rotates past a stuck prefix**: idle
  waiting-for-human `approval_pending` rows no longer occupy the bounded
  page. A durable per-account keyset continues later dispatch retries and
  baseline audits on the next sweep, wrapping when the cursor walks off
  the end. Expiry, claim recovery, and PENDING-only restart are unchanged.

- **CRA evidence binding recognizes controller `product_provenance` and
  `dossier_manifest` annotations**: packed agent JSON is still compared in
  full. Those controller records (and the older `provenance`/`dossier`
  spellings) do not fail a matching pack; a changed decision, waiver, or
  gate still does.

- **Invalid CRA completion keeps the original runner failure**: when a
  private runner already reported `FAILED` or `STOPPED`, persist-time
  contract diagnostics are appended instead of replacing that reason.
  Known credential formats are scrubbed first.

- **Duplicate evidence-identity helpers after a stacked merge** are
  removed. Artifact cache identity, execution refresh, and terminal
  receipts keep a single canonical implementation.

- **Ordinary evidence capture ignores non-string transport errors**:
  `evidence_transport_error` is only a failure when it is a non-empty
  string. Truthy mock auto-attributes no longer drop a getter-captured
  pack before it is persisted.

- **Checkpoint restore keeps its own response cap**: the shared artifact
  client reads workspace archives up to `PRELOOP_CHECKPOINT_MAX_BYTES`
  even when `PRELOOP_EVIDENCE_MAX_BYTES` is also set. Evidence PUTs stay
  on the evidence cap.

- **Hosted Docker direct upload stores once**: the EXIT-trap PUT is the
  durable write. After exit the control plane binds that artifact from
  `PRELOOP_EVIDENCE` log lines and does not copy leftover workspace files
  into a second store.

- Prevent database waits in authentication and approval summaries from blocking
  the API event loop; cancellation now waits for shared-session workers to finish.
  Native permission checks release authentication connections before human waits.
  Artifact quota locks permit independent account foreign-key inserts, OAuth
  refresh reloads current credentials and releases unnecessary locks, and agent
  heartbeats use the same row-lock order as operator lifecycle changes.

- **OpenCode log-filter tests no longer crash without Node**:
  `TestOpenCodeLogFilterJs` spawned `node` and raised `FileNotFoundError`
  in the GitLab agents job (Python slim image) and any local env without
  Node on `PATH`. Those cases skip; the agents unit job installs `nodejs`
  so CI still parses and executes the embedded filter.

- **Landing build fails on missing screenshots**: the brand Vite plugin
  now errors when a landing `hero.image` or feature `placeholderImg` is
  missing from `frontend/public`, so a 404 like the onboard-dialog still
  cannot ship silent again.

- **Talk window follows the latest message**: new turns (including after
  the 50-event page is full, and replies that arrive as activity rows)
  keep the thread at the bottom unless the reader scrolled up with a
  gesture. Session switches rebind the thread; layout growth re-sticks
  via ResizeObserver. The Jump to latest pill remains the only way back.

- **Agent Control presence is honest across replicas**: `control_online`
  is computed from a persisted heartbeat (~90s TTL) instead of whichever
  replica holds the WebSocket, so the badge no longer flaps offline on
  the replica that does not own the socket. `last_seen_at` (enrollment
  and gateway traffic) is no longer used as a stand-in for a live plugin.

- **Wrapper PR/MR create no longer sends invalid JSON**:
  `git_clone_config.create_pull_request` interpolated title and body into
  a curl JSON payload, so a multi-line `pull_request_description` (preset
  011) or a commit body with quotes made GitHub/GitLab reject the create
  after a successful push. The wrapper now `json.dumps` the payload, reads
  `pr_title` / `pr_body` from `/workspace/result.json` when the agent
  writes them, interpolates git-config placeholders (GitHub `issue.*`
  aliases GitLab `object_attributes.*`), names new branches
  `preloop/issue-{n}-{exec[:8]}`, logs the HTTP status, and restores the
  non-custom fallback body (flow execution link, plus a `**Commits:**`
  list on multi-commit pushes).
- **Cursor permission hook raised two approvals per shell command**:
  `preloop agents onboard Cursor --approvals` installs the same hook for
  `beforeShellExecution`, `beforeMCPExecution`, and `preToolUse`, and
  Cursor's `preToolUse` fires for every tool, so each shell command and MCP
  call reached the permission-check endpoint twice (two approval rows, or
  two prompts under enforce). The `preToolUse` hook now answers Shell and
  MCP tools locally and only raises approvals for native file tools such as
  `Write`, `StrReplace`, and `Delete`. The hook also reads the documented
  `mcp_server_name` key when matching the Cursor MCP allowlist and
  detecting the Preloop MCP server.
- **Unpinned flows fall back to hosted compute when every private runner is
  busy**: a busy runner cannot be leased, so it no longer counts as online
  capacity for the account default pool. The Runners page still shows a
  saved default that is currently offline.
- **Native tool approval workflow select reverts on a failed save**: the
  dropdown no longer keeps an unsaved pick after "Could not save", and the
  account default workflow is listed once (the empty option).
- **Automated Issue Implementation prompt uses normalized issue fields**:
  title, description, and number come from
  ``trigger_event.payload.object_attributes`` so GitHub ``issue.body`` and
  GitLab ``description`` both resolve. Label filters match GitHub
  ``issue.labels[].name`` and GitLab ``labels[].title`` as well as
  already-enriched string lists.
- **Similarity search embeddings no longer block the event loop**: comment,
  issue, and generic search query embeddings run in a worker thread so a
  slow OpenAI embedding call cannot serialize concurrent requests. Gemini
  aux 429s (`google.api_core.exceptions.ResourceExhausted`) classify as
  retryable rate limits, matching the OpenAI SDK path.
- **Unpriced-model admin mail skips customer-owned endpoints**:
  ``openai-compatible`` / ``custom`` models on a host we do not catalog
  (home LiteLLM, OpenCode Zen, a private proxy) stay unpriced on the
  Attention page, but no longer page an admin to add a global price.
  OpenRouter- and DashScope-fronted configs still alert.
- **Spending-limit save no longer posts a null notify user**: `/auth/users/me`
  has no `id`, so the limits editor used to send `notification_user_ids: [null]`
  and the API rejected the create. Recipients now come from the users list
  (matched by email, case-insensitive) or are omitted. Overlay clicks no
  longer close the limits dialog, so opening the notify dropdowns does not
  dismiss it.
- **Picking a period or subject no longer closes spending limits**:
  `sl-select` / `sl-dropdown` fire composed `sl-hide` when their popup
  closes. Overview and Attention treated that as the dialog hiding.
  The outer dialog ignores nested hides; parents listen for
  `budget-limits-hide`. The inner "Delete limit" confirm still receives
  its own `sl-hide` so dismissals clear `pendingDeleteId`.
- **Overview first paint no longer waits on the attention usage breakdown**:
  the shared attention loader used to fetch ``include_breakdown=true`` in
  parallel with wave 1, and the page waited for it before drawing. Attention
  now starts after the fold and still uses the shared 30-day window, so
  Overview and ``/console/attention`` stay in agreement. Wave 2's selected
  range is a separate query for the cards; a calendar-month Overview range
  is not reused as the 30-day attention window. The background refresh
  also bumps the "Updated … ago" stamp. `relative-time-label` does not
  start its timer until a timestamp is set.
- **CLI runner interrupt test no longer races `exec.Cmd`**: GitLab
  `test:unit:cli` (`-race`) failed because the test read `Process` /
  `ProcessState` while the runner called `Start`/`Wait`. It now watches a
  pid file from a helper process. Windows GitHub CLI CI does not implement
  `Signal(0)`, so liveness uses `tasklist` there.
- **Unused dashboard test helper and redundant asyncio import**: drop
  `isReddish` from `dashboard-view.test.ts` and the second `import asyncio`
  in the Kubernetes log streamer (`container.py` already imports it at
  module scope).
- **`POST /openai/v1/responses` forwards to the upstream Responses API**:
  a Responses request used to be transcoded into a chat-completions call,
  so an upstream that implements `/responses` but not `/chat/completions`
  (measured: OpenCode Zen) answered every request with
  `502 InternalServerError - Internal server error`. OpenAI-shaped API-key
  upstreams now receive the payload on their own `/responses` endpoint and
  the answer is relayed verbatim, streaming included, which also stops
  `instructions`, `reasoning`, `include`, `store` and `prompt_cache_key`
  from being dropped in translation. Upstreams that only speak chat
  completions are detected automatically (404/405/501, remembered per base
  URL for 15 minutes) and keep the previous behaviour with no configuration.
  `meta_data.gateway.responses_api` on the model row pins the choice
  (`auto` default, `native`, `transcode`). Auth, budgets, governance
  tool-stripping, accounting and audit run on both paths.
- **`preloop runner fg` reconnects when the control-plane WebSocket drops**: close 1006 (and other transport errors) no longer exit the process. The runner redials with backoff, keeps an in-flight Docker job, resends `complete`/`logs` on the new socket, and sends WebSocket pings alongside the JSON heartbeat. Ctrl-C still unregisters. Auth/`gone` errors stay fatal.
- **Console Runners page updates live**: register, connect, disconnect, lease, and complete publish `runner_updated` on the account websocket (`runners` topic) so status changes without a manual refresh.

- **Migration job now syncs global flow presets after alembic**: the
  post-upgrade hook runs `scripts/sync_flow_presets.py --no-propagate`
  in the same container so global presets stop drifting between deploys
  without rewriting derived user flows.
- **API and console pods carry `app:` labels**: the selector lived only
  on Deployment metadata, so `kubectl -l app=api` found nothing. Extra
  pod-template labels do not change `spec.selector.matchLabels`.
- **Console nginx accepts avatar uploads over 1 MB**: `client_max_body_size`
  now matches `gateway.proxy.bodySize` (default 32m). Oversized requests
  used to 413 at nginx; the console now surfaces an HTML 413 as "Image
  too large to upload." instead of a generic failure.
- **Scorecard supply-chain job pulls from GHCR**: `ossf/scorecard-action`
  is pinned to v2.4.4 (`ghcr.io/ossf/scorecard-action`). v2.4.0 pulled
  `gcr.io/openssf/scorecard-action`, which now denies unauthenticated pulls
  without GCP billing.

- **Blog posts no longer repeat the title**: the article template already
  emits `<h1>` from frontmatter. A leading `# Title` in the markdown (or
  the matching `<h1>` in the rendered body) is stripped so
  `/blog/preloop-0-15-0` does not show the headline twice.

- **Avatar upload rejects oversized files before buffering the body**:
  `PUT /users/me/avatar` reads the multipart in 1 MiB chunks and returns
  413 once the 5 MB cap is crossed, matching the audio upload helper.
  `process_avatar` still validates size after a complete read; this closes
  the same memory-exhaustion class as the decompression-bomb fix, on the
  upload-read path.
- **Describe a change no longer opens against a stale policy**: the button
  refetches the current export first and reports an error instead of
  silently opening an empty dialog when the export fails. Closing the dialog
  (including a programmatic hide after Save) resets the prompt and YAML so
  the next open is a fresh form; nested `sl-details` toggles do not reset it.
- **Tool-rule CEL detection matches the backend**: the Policies editor and
  the access-rule create/update endpoints classify `!`, ` in `, ternaries,
  and CEL functions as `cel`, so a deny rule cannot be stored as `simple`
  and silently fail closed to an approval prompt.
- **Add rule dialog no longer closes on every choice**: the dialog listened
  for `sl-hide`, which every inner `sl-select` emits when its dropdown
  closes, so picking a target or action dismissed the form. It now listens
  for `sl-request-close` and only Cancel, the close button, or Escape can
  dismiss it. The form also asks for the rule type first (tool call versus
  model text, then request versus response in plain words), offers presets
  that wire detector, condition, and action together, explains that
  detectors only produce facts (`pii.found`, `injection.score`,
  `moderation.flagged`) while the condition decides when a rule fires, warns
  when a condition reads a detector that is switched off, and refuses to
  save a deny or require_approval rule with an empty condition rather than
  defaulting it to match everything.
- **Switching back to a policy preset re-applies it**: choosing
  "Start from a preset" after writing a custom expression restores that
  preset's detectors and condition, instead of keeping the custom values
  while the preset card still looks selected.
- **Dismissing the policy diff dialog clears a pending YAML save**: Escape
  or the dialog close control now resets `_pendingYamlSave`, so a later
  Import apply cannot be treated as an editor save.
- **`get_route_from_filename` maps `pandora.html` to `/pandora`, not `/dora`**:
  top-level HTML files use the basename as the route, with no substring
  match against `dora`.
- **Token-free approval links open the console**: MCP and in-session
  notices now emit `/console/approval/<id>` (the registered SPA route)
  instead of `/approval/<id>`, which is the public token page and 404s
  without `?token=`. Bare `/approval/<id>` 404s unless `id` is a UUID,
  then 302s to `/console/approval/<id>`; email/Slack links with
  `?token=` are unchanged.
- **Edit-mode model refresh lists live models**: refreshing the picker
  while editing a saved AI model (for example a Z.ai key that now serves
  `glm-5.3-flash`) sends the model id so the server decrypts the stored
  key and lists live. Create-with-a-typed-key already did this; edit
  previously sent an empty key and fell back to a stale bundled catalog.
  Stored secrets are never returned to the browser. Typed keys still win.
- **Model I/O policy API 500 under RBAC**: `/api/v1/policies/model-io-rules`
  list/create/update/patch/delete used `@require_permission` without a
  `current_user` FastAPI dependency. Nested `get_account_for_user` does
  not put `current_user` in the handler kwargs, so the fail-closed
  permission check returned 500
  `Permission check requires current_user and db dependencies`.
- **Dev compose no longer races postgres/NATS or schema init**:
  `docker-compose.yml` healthchecks postgres (`pg_isready`) and NATS
  (`/healthz`, with `-m 8222`) and runs `init_db.py --force` in a
  one-shot `migrate` service. api/gateway/scheduler/worker wait for
  postgres, NATS, and `migrate` (`service_completed_successfully`) so
  they no longer crash-loop on an empty schema or race two concurrent
  inits. `start.sh` still waits for `DATABASE_URL` before `init_db.py`
  for non-compose local runs.
- **Vite blocked hosts behind a public hostname**: the console honors
  `VITE_ALLOWED_HOSTS` / `__VITE_ADDITIONAL_SERVER_ALLOWED_HOSTS` (and
  the hostname from `VITE_HMR_HOST` / `VITE_API_URL`) so Docker Compose
  behind nginx does not fail with "host is not allowed".
- **Approval poll logs approver lookup failures**: resolving a voter
  user-id to email is still best-effort (raw id is kept), but the except
  path now logs the traceback instead of a silent `pass`.
- **OTLP init-failed flag is process state, not a write-only global**:
  exporter setup failure is stored on a runtime object that `is_enabled()`
  and `_ensure_provider()` both read, so a broken collector is not retried
  on every span and CodeQL no longer flags an unused global.
- **OSS installer Compose `.env` `$` escaping**: passwords and other
  secrets that start with (or contain) `$` are written as `$$` so Docker
  Compose does not interpolate them or leak the rest of the value via
  `variable is not set` warnings. Re-runs unescape on read so values
  round-trip.
- **Overview Top Models card no longer flashes on live refresh**: websocket
  reloads fetched a lightweight gateway summary that cleared
  `usage_by_session`, then a second request filled the nested list back in.
  The card now keeps the breakdown until the detailed summary arrives and
  does not flip loading flags on background refresh.
- **Private-cluster Helm tests after OTLP merge**: default `values.yaml`
  now includes the `otlp` block from main. The private-cluster suite no
  longer asserts that block is absent, and the README no longer claims
  the chart does not define `otlp` values.
- **Bot-sender loop guard no longer swallows legitimate PR events**: the
  loop guard in `flow_trigger_service._is_preloop_triggered_event`
  dropped all webhook events whose sender started with "preloop",
  including `pull_request.opened` from the Preloop GitHub App. PRs
  created by the App on a human's behalf (e.g. #306, #307) never
  reached trigger matching, so the reviewer flow did not run. The guard
  now exempts PR/MR opened/reopened event types (intentional actions,
  not loop vectors) and matches bot identities by exact name instead of
  prefix, preventing false positives on usernames like "preloop-fan".

- **Agent Control eviction now sends close code 4000**: when a second
  WebSocket connects for the same managed agent, the server closes the
  previous connection with close code 4000 and a reason string instead
  of silently orphaning it. All runtime plugin clients (Python shared
  library, Hermes, OpenClaw, OpenCode, Claude Code sidecar) treat
  close code 4000 as a non-retryable eviction and stop reconnecting to
  avoid an eviction ping-pong loop. A warning-level log on the server
  names both connection identities.
- **Empty upstream streams no longer complete "successfully"**: an
  OpenAI-Responses stream whose upstream produced zero output items
  (or reported an in-band `error` chunk) used to be folded into a
  successful empty `response.completed`. Codex treats that as a
  completed no-op turn and exits 0 without printing anything, which a
  flow then fails as a missing success confirmation (staging
  executions 1ded95c8 / ffb122bd: 18,268 prompt / 0 completion
  tokens, agent silent). Such streams now emit an SSE `error` event
  and are recorded as a 502 upstream failure, so Codex retries the
  turn (verified against codex-cli 0.149.0: 5 retries, then a loud
  stream error) instead of dying silently.
- **z.ai GLM-5.3 was unpriced**: first-party list prices from docs.z.ai
  are now in the vendored catalog ($1.4 input, $0.26 cached input, $4.4
  output per 1M). z.ai has no price API, so
  `scripts/update_model_prices.py` refreshes those rows from the public
  pricing page alongside the litellm map.
- **Preloop-bot label events were dropped**: `_is_preloop_triggered_event`
  no longer skips `issue_labeled` / `issue_unlabeled`, so
  `update_issue` adding `agent-ready` can start an implementation flow.
- **Attention dismissals**: marking a model item fixed or restoring it
  returned 404 when the model alias contained a slash (reported and fixed
  by Alex Lennon, Dynamic Devices).

### Removed

- Flow failure comments. `notifications.on_failure.comment_on_trigger_issue`
  is still accepted by `POST/PATCH /api/v1/flows` (no 422 for stored flows or
  older clients) but is parsed and ignored: a failed or timed out execution no
  longer posts a comment with the redacted log tail on the triggering issue.
  A failed execution is an attention item on Overview instead. `notifications`
  is a JSONB column, so there is no migration; the ignored block is dropped
  the next time the flow is saved from the console. This matches the existing
  treatment of `notifications.on_failure.attention_item`.

### Security

- **Revoke CLI and console JWT sessions.** `user.auth_generation` is
  carried in every JWT as `gen`. `POST /auth/sessions/revoke-all` (CLI:
  `preloop auth logout --all`; console: Sign out everywhere) increments
  it so every outstanding access and refresh token is rejected. Tokens
  minted before this change have no `gen` and are treated as generation
  0, so the first bump invalidates them too. `POST /oauth/revoke` no
  longer reports success for a CLI JWT; it returns
  `unsupported_token_type` and points at revoke-all. The CLI refresh
  path now refuses an inactive user. API keys and runner tokens are
  unchanged.

- **Frontend `fflate` 0.7.5**: override the `deck.gl` transitive so ZIP64
  inflate cannot loop on a malformed archive (GHSA-px8p-9vwx-vf98 /
  Dependabot #126).
- **CodeQL runs from an in-repo workflow** on every pull request and every
  push to `main`, so OpenSSF Scorecard can see `github/codeql-action` on
  all commits rather than only the GitHub default-setup checks that some
  merged PRs skipped. SARIF upload stays off until GitHub default CodeQL
  setup is disabled (both cannot upload at once); then set ``upload: true``
  in ``.github/workflows/codeql.yml``.
- **`@preloop-ai/claude-plugin` overrides `fast-uri` 3.1.6 and `qs` 6.16.0**
  (Dependabot GHSA-5jgf-p345-68v8 / GHSA-f65p-4m7j-42xc / GHSA-fph4-wmhf-6fwf
  / GHSA-jqff-g426-hqxp, GHSA-x5fp-wj9c-mxmx / GHSA-4mjr-xmp4-gh2g).
- **Model I/O ``text_sha256`` stays a SHA-256 prompt fingerprint**:
  GitHub default CodeQL traces the Anthropic OAuth HTTP response into
  scanned model I/O and reports ``hashlib.sha256(...)`` as a password
  KDF. Inline ``# codeql[...]`` comments are not honored by that check.
  The digest is still SHA-256 (via ``hashlib.file_digest``) so existing
  ``text_sha256`` rows keep matching; it is an audit fingerprint, not
  password storage.

- **Drop python-jose for PyJWT**: auth tokens, email/reset tokens, WebAuthn
  challenge state, MCP OAuth authorize codes, and APNs ES256 client
  assertions now use PyJWT. python-jose pulled unmaintained
  `python-ecdsa` (CVE-2024-23342, no patch). Auth is HS256; APNs ES256
  already uses `cryptography` when present. PyJWT was already in the
  tree via firebase-admin / MCP.

## [0.15.0] - 2026-08-20

Highlights: **native flow schedules** run flows on cron or friendly
interval/daily/weekly cadences with a console editor and next-run previews,
**self-hosted runners** lease flow jobs onto your own machines with
`preloop runner`, **`preloop claude`** brings Happy-class remote control of
Claude Code sessions, **eval-grade flows** gain matrix fan-out, workspace
seeding, and a first-class `result.json` verdict channel, and **cost
accounting gets honest**: provider-reported cost is authoritative, unpriced
usage is never shown as $0.00, and reprice plus ledger backfill repair
history.

### Added

- **Security audit preset pack** (#259): three single-execution presets built
  on the Observe/Eval pattern (read-only toolset, mandatory
  `/workspace/result.json` with a versioned schema, evidence pack under
  `/workspace/evidence/`). **SBOM Verify** (`preloop.cra.sbomaudit/v1`)
  checks validity, NTIA/CRA minimum elements, completeness against delivered
  build manifests, and license flags for CI-emitted SPDX/CycloneDX documents
  (it verifies, never generates, an SBOM). **SBOM Exploit Check**
  (`preloop.cra.vulnscan/v1`) maps components to CVEs via OSV.dev, adds
  known-exploited flags from the CISA KEV catalog and best-effort EPSS
  scores, uses NVD as a rate-limited fallback only, applies a severity gate,
  and echoes VEX suppressions instead of dropping them. **Release Security
  Audit** (`preloop.cra.releaseaudit/v1`) runs both in one execution plus a
  drift comparison against a previous run's `result.json`, intended for
  webhook-fed release builds and scheduled re-audits. Payload contract,
  schemas, and honest limits in `docs/guide/flows/security-audit-presets.md`.
- **Layered preset directories** (#261): `PRELOOP_PRESETS_PATH` accepts an
  `os.pathsep`-separated list of directories. Later directories override
  earlier ones only when a preset declares the same slug; otherwise catalogs
  union, and a `disabled: true` preset in a later directory suppresses its
  same-slug predecessor (tombstone). Single-directory values match the
  previous behavior except that two files resolving to the same slug now
  de-duplicate (later file wins, with a warning) instead of both loading.
  Overlay deployments can now surface upstream presets without re-shipping
  them.
- **Observe / Eval preset with a first-class `result.json` artifact** (#231):
  new global preset with an empty MCP toolset by default (no write tools)
  whose prompt enforces a run-measure-report protocol ending with
  `/workspace/result.json` (`preloop.eval.result/v1`:
  status/summary/metrics/checks/artifacts). The runner captures the artifact
  after the agent finishes via the Docker archive API (works on exited
  containers; 256 KiB cap; invalid or oversized artifacts recorded as
  wrapped error objects), persists it as `flow_execution.result` (new JSONB
  migration), and serves it on `GET /flows/executions/{id}` plus a new
  `GET /flows/executions/{id}/result` (404 when no artifact). List rows stay
  light. Kubernetes capture is a stubbed TODO.
- **`result.json` is a second success-confirmation channel** (#234): agent
  CLIs exit 0 even when the agent died mid-task, so the printed sentinel
  stays a fail-closed positive-confirmation contract; but a
  `/workspace/result.json` with a success status now counts as positive
  confirmation of equal standing, cutting false negatives (a verifiably
  completed review was FAILED because the model forgot to print the sentinel
  after a 3.7M-token run). An explicit failure status in `result.json` wins
  over everything, including a printed sentinel, and an eval "fail" verdict
  is a completed evaluation, not a flow failure. A run failing only for
  missing confirmation says so explicitly and names both channels. The PR
  reviewer preset writes `result.json` as its completion act.
- **Matrix/batch trigger fan-out** (#230): one flow definition can drive a
  model x harness evaluation grid without cloning the flow per cell. The
  trigger body accepts a reserved `matrix` key: up to 25
  `{agent_type?, ai_model_id?}` cells, each producing one execution, all
  sharing a `batch_id` (new indexed column). Validation is all-or-nothing
  (cap, allowed keys, factory agent types, account-visible model, else 422)
  and all rows are committed before any cell is dispatched, so a mid-batch
  crash leaves visible PENDING rows rather than silently missing cells. The
  response returns `batch_id` plus per-cell execution refs, and a new
  `GET /flows/batches/{batch_id}/executions` lists a batch with a
  status/cost/token rollup. Non-matrix triggers are wire-identical to before.
- **Workspace seeding from trigger payloads** (#236, #238, #239): webhook
  trigger payloads can declare inline files to materialize in the agent's
  `/workspace` before the agent starts
  (`{"workspace_files": [{"path": ..., "content_base64": ...}]}`) instead of
  embedding fixtures into the prompt. Strict validation: relative paths only
  with path-traversal and `.git` guards (including nested `.git` and runtime
  symlink containment), strict base64, a 1 MiB total cap enforced on encoded
  size before decoding, and a 50-file cap. The orchestrator validates before
  any container starts; seeded paths are stamped into
  `trigger_event_details._workspace_file_paths` for audit and
  `content_base64` is redacted from prompt embeds.
- **Usage ingest push API** (#254): `POST /api/v1/usage/ingest`, the
  continuous-push evolution of the CSV usage import: an API-key-authenticated
  harness posts sanitized spend records as they occur. Records are identified
  by (source, external_id) per account; replays return 200 with per-record
  `deduplicated` flags and never double-count spend (a replay whose content
  hash differs is additionally flagged `conflict=true`, never a 409).
  Hook-shaped lifecycle events (`session_start`, `session_end`,
  `subagent_start`, `subagent_stop`, `response`, `compaction`) land as
  zero-cost imported rows so subagent fan-out is countable in near-real-time;
  `conversation_id` / `parent_conversation_id` are first-class indexed
  columns so worker spend can roll up under its parent thread. `cost_basis`
  distinguishes reconciled billing-export rows from hook-derived estimates:
  reconciled rows supersede estimates for the same scope and the two are
  never summed. Rows land as `usage_source='imported'`, identical to the CSV
  path, and stay out of gateway budget accounting.
- **CNPG scheduled backups in the Helm chart** (#257): CloudNativePG
  continuous backups replace the deploy-time pg_dump. The Cluster template
  gains `endpointURL` (S3-compatible stores), optional `serverName`,
  base-backup compression, and fail-fast validation when backups are enabled
  without a destination; a new ScheduledBackup CR template runs periodic base
  backups while WAL archiving stays continuous. Backup profiles for
  production and staging ship as value overlays, the chart README documents
  enablement, verification, on-demand backups, and the full restore
  procedure including PITR, and `scripts/helm-render-check.sh` runs lint and
  render assertions in CI. Base backups default to
  `backupOwnerReference=none` so pausing or uninstalling the schedule can
  never garbage-collect the restore anchors.
- **Signed release provenance**: the release workflow attests every published
  asset with SLSA build provenance and ships the `.intoto.jsonl` bundle as a
  release asset. Verify any downloaded artifact with
  `gh attestation verify <file> --repo preloop/preloop`.

- **Happy-class Claude Code control**: `preloop claude` owns the process
  (native TUI locally, Agent SDK when phone/web/watch takes over, any-key
  or Release returns to the TUI). Sidecar `@preloop-ai/claude-plugin`
  (`runtime-plugins/claude-preloop`) plus Agent Control G1/G2 (`claude_code`
  kind, native `session_source_id` on command envelopes). Approvals stay
  on the existing PreToolUse hook. Config lives in
  `~/.claude/preloop-control.json`. Live e2e in
  `runtime-plugins/claude-preloop/test/live-sdk.e2e.mjs` exercises query,
  session reuse, interrupt, takeover, and release against the latest
  Claude Agent SDK (`PRELOOP_LIVE_CLAUDE_SDK=1`).
- **Provider daily-ledger CSV backfill**: `POST /api/v1/cost/ledger-backfill/csv`
  (permission `manage_budgets`) and `scripts/backfill_openrouter_ledger.py
  --csv` accept an OpenRouter Activity → Explore daily export
  (`date__day,model,total_usage`) and distribute each (day × model) total
  across that account's still-unpriced gateway rows for the day — pro-rata
  by tokens, equal split when the bucket recorded no tokens. Display names
  are matched to recorded aliases via a shared family key; the export's
  "Other" bucket names no model, so its spend is reported as a residual and
  never allocated. Allocated rows are tagged `cost_source='reconciled'`
  (never mixed with estimates), re-runs are idempotent (only still-unpriced
  rows are ever written), and the default is a dry run that returns the full
  allocation plan. CSV mode needs no management API key and has no 30-day
  activity-endpoint horizon.
- **Synchronous reprice endpoint**: `POST /api/v1/cost/reprice` (permission
  `manage_budgets`) scans the requested window in-request — keyset-paginated,
  up to 92 days — and returns real examined/updated counters, avoiding the
  billing plugin's 7-day async cliff whose acknowledgement serialized as
  "examined 0 rows".

- **Flow execution duration in the console**: the executions table now shows a
  **Duration** column in place of the raw "End Time" (the start time already
  said when the run happened; the end time alone never said how long it took),
  and the same value is appended to the "Started …" line on the Flows and
  dashboard execution lists. Running executions display `Running · <elapsed>`,
  ticking every second on the execution detail page and recomputed on each
  render elsewhere; runs that ended without an `end_time` show `—` instead of
  claiming to still be running. Both timestamps were already returned by the
  API, so this is a console-only change.

- **Chat-style session transcript ("Conversation" view)**: the session observer
  now reconstructs a chat-shaped transcript from the captured gateway events
  and activity rows. Only top-level user prompts and final agent responses are
  expanded; tool calls, tool results, system prompts, injected harness segments
  (system reminders, compaction summaries, Preloop question notices) and
  intermediate agent output are collapsed into expandable step groups.
  Tool results are detected exactly from the raw request body structure when it
  was captured; otherwise the view discloses how many requests lacked structure
  instead of guessing.

- **Per-request and per-session prompt-cache accounting**: the session request
  timeline now reports each request's cache read/write/miss tokens (`null`
  means "not reported by the provider", never zero; misses are labelled
  `reported` or `derived`) and a whole-session rollup with hit ratio over
  covered requests, coverage disclosure, a per-model breakdown, and estimated
  cache savings computed only from exact catalog prices (`catalog_exact`, or
  `catalog_exact_partial` as a lower bound in mixed-model sessions; omitted
  with a stated reason otherwise). Replay-validation traffic is excluded.

- **Nginx route parity test**: `backend/tests/test_nginx_route_parity.py`
  asserts that every prerendered marketing route resolves to prerendered HTML
  in BOTH the docker nginx template and the production Helm ConfigMap by
  implementing nginx location-matching precedence, preventing the recurring
  "works locally, serves the SPA homepage in production" drift. Also adds the
  missing `/ai-act-readiness` route to the docker template.

- **Admin alert for unpriceable models**: the gateway now notifies admins the
  first time a `(model_alias, provider)` pair proves unpriceable, including the
  account and token volume, so missing pricing is noticed instead of silently
  surfacing as no spend. Deduplicated via a persisted `audit_log` marker with a
  24h cooldown (`UNPRICED_MODEL_ALERT_COOLDOWN_HOURS`), so it holds across
  replicas rather than firing once per process, and every failure path is
  swallowed so alerting can never break a user request.

- **`scripts/reprice_unpriced_usage.py`**: operator script to backfill costs for
  historical rows recorded while a model was unpriced. Dry run by default;
  requires `--apply` to persist.

- **`test:integration:cli-onboard` CI job** (manual): builds the CLI from the
  branch, onboards a planted Claude Code install in API-key mode against the
  deployed test environment, and asserts that the enrollment routes through the
  gateway and that a request made with the minted credential is metered. Shares
  its onboarding semantics with the recorded e2e rig module 08 via
  `scripts/e2e-rig/lib/cli_onboard.py`. Uses the existing `PRELOOP_TEST_API_KEY`
  variable; no new secrets.
- **`test:unit:scripts` CI job**: runs the install script's shell-helper tests
  and the e2e rig's pure-python unit tests, neither of which any existing job
  executed.

- **Agent Control for Claude Code (G1) and native session targeting (G2)**:
  `claude_code` is now a supported Agent Control kind. `control_enabled`
  still requires sidecar/capability flags, not a blanket true. When a
  command targets an existing session, the persisted outbound envelope
  includes that session's `session_source_id` and `session_reference`.
  Clients keep sending the Preloop `target_session_id` UUID. Those
  native fields are response-only: request models ignore any
  client-supplied value. `start_new_session` responses also return
  the minted history session's native identity.
- **Claude Code Agent Control sidecar** (`@preloop-ai/claude-plugin`,
  `runtime-plugins/claude-preloop`): steer sidecar-owned Claude Code sessions
  (send_message, resume, interrupt, takeover, release) over the
  `preloop.agent_control.v1` WebSocket via the Claude Agent SDK.
- **`preloop update`**: download the matching GitHub release asset for this
  OS/architecture and replace the current binary in place. `--check` prints
  the latest version and exits; `--yes` / `-y` skips the confirmation
  prompt. Version lookup honors `PRELOOP_DISABLE_TELEMETRY` the same way
  `preloop version --check` does. The daily update notice now asks
  "Update now? [y/N]" when stdin is a TTY and the running binary is
  writable. If the binary cannot be replaced, the CLI stays silent (no
  nag, no sudo hint).
- **Gateway overhead script**: `scripts/measure_gateway_overhead.py`
  (Python 3 stdlib) times streaming TTFB and time-to-close through the
  gateway versus an optional same-model direct upstream. Keys stay in
  the environment. See the script docstring for the env vars.
- **`preloop flow trigger`**: CI-native trigger for an existing flow by id
  or name. Posts to `POST /api/v1/flows/{flow_id}/trigger`, accepts
  `--payload JSON` or `--payload -` (stdin), and waits for a terminal
  status when stdin is not a TTY (override with `--wait=false`). Logs are
  polled from `GET /api/v1/flows/executions/{id}/logs` and printed to
  stdout. Non-zero exit on FAILED, STOPPED, or TIMEOUT. `--runner` pins
  the execution to a self-hosted runner id, name, or label. See
  `docs/guide/flows/ci-trigger.md`.
- **Self-hosted runners**: `preloop runner fg` registers with the account,
  keeps a durable WebSocket, heartbeats, leases matching flow jobs, and
  uploads logs (server republishes to `flow-updates.{id}`).
  `enable`/`disable`/`start`/`stop`/`restart`/`status` install a launchd
  plist (Darwin), systemd user unit (Linux), or scheduled task (Windows).
  Flows may set `runner_pool`; offline matching runners queue for 15
  minutes then FAIL with no hosted-compute fallback. Console
  `/console/settings/runners` lists this account's runners. This is the
  lease path, not a claim that every agent harness already runs
  identically on the CLI host.
- **Matched-rule context on approval requests**: the approval the human
  reviews now records which access rule gated the call (id, name, expression,
  priority, and any lower-priority rules that also matched), snapshotted at
  create time so later rule edits cannot rewrite history. The console shows a
  "Why this needs approval" block with the expression verbatim; list rows and
  push payloads show the rule name only. Rule-less gates (tool default,
  evaluation error, agent permission hook) say so plainly instead of
  inventing an expression. New nullable JSONB `rule_context` column; the
  API field is optional so historical rows stay blank.
- **Native scheduled (cron) flow triggers**: flows can now run on a schedule
  without an external cron caller hitting the webhook endpoint. Create or
  update a flow with `trigger_event_source: "schedule"` and
  `schedule_config: {"cron": "<5-field crontab>", "timezone": "<IANA name>"}`
  (sending a `schedule_config` alone implies the schedule source, mirroring
  the webhook default; a `schedule_config` on any other trigger source is
  rejected instead of stored inert). Cron expressions are validated against a
  5-minute minimum interval by simulating the schedule's own future fire
  times, so month/day-restricted expressions are checked too. Flow responses
  expose a read-only `schedule_state` (active, cron, timezone, next run).
  Ticks are reconciled by the existing sync scheduler daemon and dispatched
  as a new `run_scheduled_flow` NATS worker task; paused flows never fire,
  and a tick that lands while a previous execution is still running is
  skipped and recorded as a `flow_schedule_tick_skipped` audit event. New
  migration adds the nullable `flow.schedule_config` column.
- **Friendly schedule forms and schedule preview**: `schedule_config` is now
  a typed union — besides the raw cron form (`{"type": "cron", "expr": ...}`;
  the legacy `{"cron": ...}` shape is still accepted), flows can use
  `{"type": "interval", "every": N, "unit": "minutes"|"hours"|"days"}`,
  `{"type": "daily", "at": "HH:MM"}`, or
  `{"type": "weekly", "days": ["mon", ...], "at": "HH:MM"}` (all with an
  optional IANA `timezone`, default UTC). Intervals are bounded between the
  5-minute minimum and a 366-day maximum. A new
  `POST /api/v1/flows/schedule/preview` endpoint (permission-gated like flow
  reads) validates a config without saving and returns its `type`, a human
  `description`, and the next few run times; `schedule_state` on flow
  responses now carries the same `type`/`description` fields.
- **Schedules in the console** (#235): the flow editor gains a "Schedule"
  trigger type with friendly-first forms (interval / daily / weekly) and
  cron behind an Advanced toggle, a timezone picker defaulting to the
  browser timezone, and a live preview of the next 3 run times with backend
  validation errors surfaced inline. The flows list shows a next-run
  indicator on scheduled flow cards (with a warning badge when the flow is
  paused and the schedule suspended), and the flow detail page shows a
  schedule summary card with cadence description, active/paused state, the
  next 3 runs, and the last run status.
- **Provider-reported cost is ingested as authoritative**: when the upstream
  reports the request's actual cost inside the response usage payload
  (OpenRouter usage accounting: `usage.cost` and
  `usage.cost_details.upstream_inference_cost`; on BYOK requests the two are
  complementary and are summed), the gateway now records that figure as
  `estimated_cost` with the new `cost_source='provider'` marker, winning over
  catalog estimates. Explicit operator pricing (account overrides /
  model-config pricing) still outranks it. To make the provider figure
  present on every response, OpenRouter-bound requests (the `openrouter`
  provider or any model with an openrouter.ai base URL, both endpoint kinds,
  streaming included) now ask for usage accounting via
  `usage: {"include": true}` — strictly provider-scoped, config-gated by
  `OPENROUTER_USAGE_ACCOUNTING` (default on). This fixes models that have no
  catalog price at all — OpenRouter's Auto Router (`openrouter/auto-beta`)
  lists price `-1` by design, so its traffic was recorded as unpriced/$0 and
  a customer's real spend was understated ~1.5x against OpenRouter's ledger.
  The per-row repricing entry point also adopts a provider cost stored in a
  row's `usage_details`, so historical rows can be fixed retroactively.

### Security

- **Hash-pinned application installs**: Docker and GitHub CI install
  third-party Python deps from `uv pip compile --generate-hashes` locks,
  then `pip install --no-deps -e .` for the local package. ClawHub CLI
  and the Claude live e2e SDK install go through `npm ci` lockfiles
  instead of unpinned `npm i -g` / `@latest`.
- **image-size DoS advisories**: the console lockfile now resolves
  `image-size` to the `image-size-next@2.1.1` fork. Upstream never
  published `2.0.3`, which is the version GHSA-w3rx-r6r6-pgpr /
  GHSA-5p2g-fcmc-qvqq advertise as patched.
- **Hono pin**: `@preloop-ai/claude-plugin` installs `hono@4.13.3`
  instead of a floating `^4`.

### Changed

- **Model gateway stream close** (#263): the gateway yields the terminal
  SSE event (`message_stop` / `[DONE]`) and finishes the HTTP body
  before writing the usage row, so bookkeeping cannot hold the last
  event on the client-visible stream. A client that disconnects after
  that terminal event is recorded as 200 with captured usage, not
  499/partial. The Gemini `streamGenerateContent` route now uses the
  same `GatewayStreamingResponse`, so deferred success rows flush after
  the body instead of being dropped.
- **OSS TLS proxy and Helm ingress skip the console hop for the model
  gateway**: `/openai`, `/anthropic`, and `/gemini` now proxy straight to
  the gateway instead of hairpinning through console nginx. Helm does
  this with a second Ingress on the same host so SSE buffering can stay
  off on those prefixes without changing `/`. Usage accounting is
  unchanged: the gateway process still writes the request row. Re-run
  `scripts/measure_gateway_overhead.py` against a public install to
  confirm the TTFB delta.
- **Qwen / Model Studio catalog**: the keyless picker now lists current chat
  models (`qwen3.8-max` first) instead of `qwen-plus` / `qwen-turbo` /
  `qwen-max` / `qwq-32b-preview`. Live `/models` listing honors a
  user-supplied DashScope or Model Studio base URL (China Beijing default is
  unchanged so existing keys keep working) and drops dedicated image, video,
  audio, and NSFW ids. International list prices were added for the fallback
  ids. DeepSeek-V4 / GLM 5.2 / Kimi remain their own providers; a Model
  Studio key that also serves those SKUs will surface them via live listing.
- **PR Reviewer preset: token-optimised prompt**: the stock Pull Request
  Reviewer preset now bounds every open-ended read that previously let agents
  walk the repository. Project doc reads are capped (agent-instruction files in
  full, README/ARCHITECTURE/CONTRIBUTING heads only, CHANGELOG dropped,
  manifests/CI/linter configs only when the diff touches them); project-context
  discovery is limited to the diff plus at most 3 files outside it; Phase 2
  works hunk-first instead of opening whole changed files; each finding gets a
  verification budget (2 greps + 2 file reads, then phrase as a question); the
  documentation-impact pass runs only when the diff adds user-facing surface;
  previous-finding re-verification reads the ±40-line region instead of the
  whole file; the PR description is only rewritten when its content changed;
  persisting-issue stamps are replaced instead of stacked and unchanged-status
  comments are left alone; a single-fetch rule forbids re-calling
  `get_pull_request`; empty severity sections are omitted from the summary; and
  small first-time PRs (<~50 changed lines) take a fast path that skips the
  ceremony while keeping the full security/quality checks. New: incremental
  re-review — the summary comment now records the reviewed HEAD SHA in a
  `<!-- preloop-review:reviewed-sha:... -->` marker, and on
  `pull_request_updated` triggers the reviewer diffs against that SHA via git
  in the clone and reviews only the new hunks (with a full-review fallback on
  force-push/rebase or a missing marker), making per-push review cost
  proportional to the push delta instead of the whole PR.

- **"Halt" is now "Pause" throughout the console**, rendered as a play/pause
  toggle in amber/warning tones. Red/danger styling stays reserved for the
  genuinely destructive offboard and remove actions, matching the fact that
  pausing is now reversible.

- **`identity.*` tags are hidden from the default agent tag chips** and shown
  instead under a collapsed "Identity history" disclosure on the agent detail
  view. These tags are server-written bookkeeping from agent re-keying, not
  operator labels; they are preserved unchanged when an operator edits tags.

### Fixed

- **Edit and Delete on the AI model detail page** (#265): the header
  actions on `/console/ai-models/{id}` had no click handlers and the
  edit modal was not mounted, so Edit worked from the models list but
  did nothing on the detail page. Both now use the same dialog as the
  list; Delete confirms and returns to the list.
- **Webhook trigger returns `execution_id` and fails honestly** (#227): the
  public webhook endpoint validated the addressed flow (id, secret, enabled)
  but then routed through generic event matching that swallowed failures, so
  a flow whose trigger filters did not match (or any dispatch error) was
  silently dropped while the endpoint still answered
  `{"status": "triggered"}` with no execution reference. The endpoint now
  triggers the addressed flow directly and returns
  `execution_id`/`execution_status`/`execution_url` (plus a nested
  `execution` object aligned with `/flows/{id}/trigger`). Semantics are
  explicit: a redelivered payload for the same repo and commit returns 200
  with the existing `execution_id` and `deduplicated: true`; a
  `trigger_config` mismatch is a 422 with actionable detail; 500 is reserved
  for "no execution row was created"; and a post-commit dispatch failure
  returns 202 with the committed `execution_id` so callers poll instead of
  retrying into duplicates.
- **Flow deletion no longer orphans a running agent's logs** (#237):
  `DELETE /flows/{flow_id}` cascaded to executions (and their logs) with no
  guard for running agents, so an agent still streaming logs hit
  foreign-key-violating inserts and a spurious data-loss admin alert.
  Deleting a flow with executions in progress is now refused with a 409
  pointing at the stop command, the log persister drops entries for
  since-deleted executions with a single structured warning (persisting the
  rest of the batch, no alert for known orphans), and the residual drop
  alert reports the real attempt count and carries the captured exception.
- **OpenCode aborted long LLM requests at ~120s**: the generated
  `opencode.json` hardcoded a 120s whole-request timeout, far below the rest
  of the stack (gateway proxy 900s, MCP tools 600s), so reviewer runs with
  large prompts died with "The operation timed out." while the upstream call
  completed seconds later. The timeout is now 600s (aligned with the MCP
  tool budget, under the proxy's 900s so gateway failures still surface as
  retryable HTTP errors), the SSE inter-chunk timeout gets the same budget
  so a long silent reasoning gap is not treated as a dead stream, and
  operators can override via `OPENCODE_LLM_TIMEOUT_SEC` (malformed values
  are tolerated and logged, not fatal).
- **Credits-based OpenRouter provider cost was recorded at exactly 2x**
  (#224): credits-based responses return `usage.cost` AND an identical
  `usage.cost_details.upstream_inference_cost`; summing both doubled the
  real charge. The two are now summed only in the BYOK shape (where `cost`
  is OpenRouter's fee excluding the vendor charge); otherwise `cost` alone
  is the total. Retained precision widened from 10 to 12 decimal places so
  live micro-charges round-trip, and historical rows carrying the duplicated
  shape reprice correctly through the same helper.
- **Deploy rollouts killed in-flight gateway streams**: gateway and api pods
  ran with the Kubernetes default 30s termination grace period, so kubelet
  SIGKILLed uvicorn while it was still draining streaming connections and
  agents' flow executions failed during every deploy window.
  `terminationGracePeriodSeconds` is now pinned via values (default 900,
  aligned with the proxy read timeout). The grace period is a ceiling, not a
  delay: idle pods still terminate in about 10s.
- **Blog URLs served the SPA homepage in production**: the Helm nginx
  ConfigMap never received the `/blog` rules, so every blog URL returned
  homepage HTML, and the RSS feed was served with the wrong MIME type. Both
  are fixed and the route parity test now locks the docker and Helm configs
  together.
- **Access rules with a bare `true`/`false` condition failed closed** (#213):
  a literal `true` condition expression was normalised to `args.true`, which
  failed to parse, so allow rules configured with a catch-all condition fell
  back to require_approval. Boolean literals are now handled
  case-insensitively before normalisation.
- **`create_project` returned 500 on the duplicate check** (#214):
  `CRUDProject.get_by_identifier` did not accept the `organization_id`
  argument its callers passed (also breaking `create_issue` and project
  `test_connection`). It now takes the optional filter and the duplicate
  check is scoped to the target organization as intended.

- **OpenRouter Kimi slug is unpriced under provider `openai`**: traffic
  recorded as `moonshotai/kimi-k3` is the same SKU as bundled
  `moonshot/kimi-k3` ($3/$15 per million). Lookup now maps the OpenRouter
  org slug onto the Moonshot catalog key so those rows get a cost instead
  of `$0`. Reprice still-unpriced historical rows after deploy
  (`POST /api/v1/cost/reprice` with `only_unpriced=true`).
- **Reprice row selection**: `only_unpriced` repricing now also examines rows
  tagged `cost_source='unpriced'` that carry a stray stored cost (legacy $0
  writes), and the ledger backfill additionally admits legacy rows recorded
  before cost provenance existed (`cost_source IS NULL` with a NULL cost).
- **Estimates can no longer overwrite actuals**: repricing (bulk and
  single-row) refuses to touch `provider`, `reconciled`, and `imported`
  cost sources even with `only_unpriced=false` — provider-reported and
  ledger-reconciled figures are never replaced by catalog estimates.
- **Async reprice acknowledgements**: `RepriceResponse` counters are `null`
  (not `0`) when the run was dispatched to a background worker, so an async
  submission is no longer indistinguishable from "the window contained no
  rows".
- **Ledger CSV parser rejects non-finite totals**: `nan` / `inf` in
  `total_usage` are skipped like negatives, so they cannot land in
  `estimated_cost`.

- **GitLab CI against MCP Python SDK v2 and CLI telemetry**: integration
  jobs now pin `mcp>=1.0.0,<2` (`pip install mcp` was pulling v2, which
  removed `streamablehttp_client`). CLI unit tests disable adoption
  telemetry so `preloop login --token` does not POST `/api/v1/events/batch`
  at hermetic httptest servers. The frontend e2e seeder looks up the admin
  account through ``User`` CRUD; ``CRUDAccount.get_by_email`` is gone.

- **Unpriced-model admin alert on accounted $0 and empty completions**:
  when OpenRouter usage accounting was requested, an explicit `usage.cost`
  of `0` is now recorded as provider $0 (`cost_source=provider`) instead of
  treated as "not accounted". A response with `completion_tokens == 0` and
  no `cost` / `cost_details` fields may still land unpriced, but it no
  longer pages admins to add catalog pricing. `cost: -1` stays the catalog
  sentinel (not accounted). Prompt plus completion with no cost and no
  catalog price still alerts.

- **Per-execution cost rollup understated real gateway spend (#209)**:
  `flow_execution.estimated_cost` is written once when the run finishes, but
  most gateway usage rows are priced *later* — the live price lookup and the
  repricing backfill fill in `api_usage.estimated_cost` after the fact — so
  the stored rollup kept its `0.0` placeholder (or a stale partial sum) while
  the usage views showed the real cost (~14x understatement in production).
  Both repricing paths now re-derive the affected executions' rollups from
  the attributed usage rows (same rule the metrics endpoint uses:
  `action_type='model_gateway'` rows with a matching `flow_execution_id`,
  replay-validation traffic excluded), and a bulk reprice pass heals every
  rollup its window touches — including rollups left stale by earlier
  backfills. When nothing attributable is priced the rollup becomes `NULL`
  ("unknown"), never a `0.0` that reads as "free". Running a repricing
  backfill over the affected window (`only_unpriced=True` suffices) also
  repairs historical rows.
- **Unpriced-model alerts triple-fired for alias spellings of one model**:
  the alert dedup key used the raw recorded alias, so one model reachable as
  `openrouter/auto-beta`, `openai-compatible/openrouter/auto-beta` and
  `openrouter/openrouter/auto-beta` produced three admin alerts. The dedup
  key now canonicalises through the runtime resolver's alias candidates, so
  every spelling of a model shares one alert cooldown.

- **Preset updates never reached renamed flow clones**: preset propagation
  (`sync_preset_to_derived_flows`) only finds flows via `source_preset_id`,
  and the one-time linking migration only matched flows named
  "Copy of <preset name>". A flow cloned from a preset and then renamed —
  with a prompt still byte-identical to the preset — stayed unlinked forever
  and silently never received preset updates. A new content-hash linking pass
  (`link_unlinked_flows_by_content`, also run by
  `scripts/sync_flow_presets.py` before propagation) links unlinked,
  non-preset, account-owned flows whose prompt hash equals a preset's current
  prompt or a historical link-time version of it, regardless of name.
  Conservative by construction: only byte-identical prompts link (customized
  prompts can never match, so user edits can never be overwritten), hashes
  matching multiple presets are skipped and logged, and differing tools are
  marked customized and notified rather than replaced.

- **Unhelpful failure messages and no retry when an upstream model provider
  failed**: when the model provider in front of an agent returned a gateway
  timeout, the agent CLI exhausted its own internal retries hundreds of log
  lines before exiting, and the extractor that builds
  `FlowExecution.error_message` returned only the tail of the log. A user
  reviewing a failed run saw exactly
  `"  status: 504\n}\nAn unexpected critical error occurred:[object Object]"`
  — 69 characters that name no cause and suggest no action. Agent-log failure
  analysis now scans the whole log for the *meaningful* signal (an upstream
  HTTP status plus the agent's exhausted retry loop) instead of the last
  error-shaped line, and produces messages like `Upstream model provider timed
  out (HTTP 504) after 3 attempts.` Lines that carry no information
  (`[object Object]`, bare `status: NNN` fragments, proxy HTML error pages) are
  never surfaced as the cause when a real signal exists. Classification reuses
  the shared upstream-error taxonomy, so a hard quota exhaustion is still
  distinguished from a transient throttle.

  A transient upstream failure is also no longer terminal: a flow execution
  whose attempt failed on a retryable upstream error (timeout, bad gateway,
  overload, throttling, connection reset) is retried with exponential backoff
  (`FLOW_EXECUTION_MAX_ATTEMPTS`, default 2;
  `FLOW_EXECUTION_RETRY_BACKOFF_SECONDS`, default 15). Retries are never
  silent — each one is recorded as an `execution_retry_scheduled` milestone and
  surfaced on the execution timeline. Non-transient failures (bad credentials,
  denied permissions, exhausted quota, unknown model) are never retried. To
  rule out double-posting a review comment, push or pull request, an attempt is
  only retried when the agent process exited non-zero, which is the condition
  under which the container's post-execution git block does not run.

- **Streaming gateway requests killed in front of the gateway left no trace**:
  every streaming endpoint calls the upstream model provider *before* handing
  its SSE generator to the web layer, so that upstream failures surface as real
  HTTP errors instead of empty `200` streams. If the client was already gone
  when the first chunk was due — which is exactly what a proxy read-timeout in
  front of the gateway looks like — the generator body never ran, and neither
  did the usage accounting inside it (a Python generator closed before its
  first `next()` never executes, `finally` included). The provider had already
  been asked to generate and was billing for it, but Preloop recorded no usage
  row, no status code and no error class: the user's agent failed while the
  console reported a clean bill of health. Such requests are now recorded as
  status `499` with a new `stream_abandoned` error class, distinct from the
  `client_cancelled` class used when a client drops a stream it was actively
  reading. `ApiUsage.error_class` is also exposed on the per-request session
  timeline API, so failures that share a status code (a proxy timeout versus a
  user cancelling) can finally be told apart in the product. Spend semantics
  are unchanged: an abandoned stream streamed nothing, so no provider tokens
  are invented, and the already-working mid-stream disconnect path still
  records exactly one row.

- **Backfilled costs stayed $0 for models missing from the price snapshot**:
  `reprice_unpriced_usage.py` recomputed every row against the locally bundled
  price catalog only. A row is recorded `unpriced` precisely when the model was
  absent from that snapshot, so the backfill re-derived the same "unpriced"
  result and reported `updated=0` — those rows could never become priceable by
  repricing, and the account's dashboard kept showing ~$0 for real usage. The
  gateway already resolves this at record time via the live upstream price
  lookup; repricing now performs the same lookup (once per model, not per row,
  and never fatal when the upstream source is unavailable).

- **Tracker sync loop on out-of-scope repositories**: a webhook naming a
  project we never imported triggered a full forced tracker re-sync on *every*
  event, and logged a "Project ... not found. Triggering a sync" warning plus
  an admin notification each time. When the repository is outside the
  integration's scope (a GitHub App installed on *selected repositories*, or an
  `EXCLUDE` scope rule) the sync can never resolve it, so every subsequent
  webhook repeated the whole cycle — burning GitHub API calls and admin noise
  indefinitely. Unknown projects are now tracked per (tracker, project) with
  exponential backoff (5m doubling to a 1h cap) and are marked **degraded**
  after 5 failed attempts, at which point syncs stop entirely and the project
  is surfaced to the user via the new `degraded_projects` field on the tracker
  API response. The log line is now actionable (account, tracker, project,
  attempt count and the likely cause) and the per-event admin notification is
  gone. State clears automatically when the project later syncs successfully.
- **Database connection pool exhaustion and execution-log data loss**: a
  production gateway pod exhausted its SQLAlchemy pool
  (`QueuePool limit of size 3 overflow 7 reached`) under PR-reviewer load,
  which dropped a batch of NATS execution logs, failed the readiness probe,
  broke token validation, and ended in a pod restart. Four changes:
  - `_sync_batch_insert_logs` now retries transient failures
    (`TimeoutError`/`OperationalError`) up to 3 times with exponential backoff
    (0.5s, 1.0s) before dropping a batch, rolls back on failure so no dirty
    transaction is returned to the pool, and returns a success boolean.
    Background log persistence is additionally bounded by a semaphore so it
    cannot starve request-serving connections. Batches are still only dropped
    as a last resort, and admins are still notified when that happens.
  - Health checks use a dedicated single-connection engine with fast timeouts
    instead of a pooled request session, so readiness reports "can I reach
    Postgres" rather than "is the request pool momentarily full".
  - `/api/v1/ping` (the liveness probe) is now `async`, keeping it on the event
    loop. As a sync endpoint it ran in Starlette's bounded anyio threadpool and
    could queue behind blocked database calls, causing Kubernetes to SIGKILL a
    pod that was merely busy.
  - Gateway connection pool sizing raised from 3+7 to 6+14 per pod, api tuned
    to 8+12 and workers to 2+4. Chart comments now document that each pod
    creates two pools (sync + async engine) and reflect real production replica
    counts (api=2, gateway=5, workers=8).

- **Gateway log noise**: WebSocket broadcasts with no matching listeners logged
  at INFO on every event, accounting for ~69% of gateway log lines (8170 of
  11810 in a two-hour sample). These now log at DEBUG; broadcasts with actual
  listeners still log at INFO.
- **PR reviewer flows killed by a false "repeated MCP tool loop"**: removing a
  reaction that was already gone (the `eyes` "I'm looking at this" marker that
  PR-review presets clear when finishing) was reported by
  `update_pull_request` as `FAILED: remove reaction (eyes)`. Agents believed
  the call had failed and retried it verbatim; after four identical retries the
  orchestrator's loop guard stopped the run and marked the whole execution
  FAILED — even though the review had already been posted to the PR. Reaction
  removal is now idempotent: "already absent" is reported as success. This was
  the single largest source of PR-reviewer failures for daily users.

- **User-requested stops reported as "Execution timed out after 3600 seconds"**:
  the stop branch of the agent monitoring loop used `break`, falling through to
  the timeout handler at the end of the loop. Executions cancelled after a few
  seconds were persisted as FAILED with a bogus 3600-second timeout message.
  Stops now return status `STOPPED` with an accurate elapsed time.

- **Opaque git checkout failures**: every step of the checkout fallback chain
  discards stderr, so an unrecoverable failure produced only
  `FATAL ERROR: Could not checkout commit <sha>` with no cause. The failure
  path now re-runs the fetch/checkout with stderr attached and prints the
  remote plus available refs, so the log shows whether the commit was
  force-pushed away, the ref is missing, or credentials failed.

- **Unpriced usage no longer reports as $0.00**: gateway traffic routed through
  OpenRouter/`openai-compatible` endpoints was metered correctly (tokens
  captured) but could never be priced, so flows that cost real money displayed
  a confident `$0.00`. Three defects combined: the synthetic
  `openai-compatible/` prefix was carried into price-catalog lookups where it
  can never match; OpenRouter-routed models were not tried under litellm's
  `openrouter/vendor/model` keys; and a `sum()` over NULL costs was coalesced
  to `0.0` in `get_gateway_usage_for_execution`, with `FlowOrchestrator`
  defaulting `estimated_cost` to `0.0`. Cost now stays NULL when nothing could
  be priced, and the token volume is surfaced instead of a fake zero. Aggregates
  that mix priced and unpriced rows expose `cost_is_partial` plus the unpriced
  request/token counts so a subtotal is never presented as a complete bill.
  Subscription-covered traffic (`cost_source='subscription'`) is unchanged and
  still reports a legitimate `$0.00`.

- **OpenRouter model pricing**: models served from `openrouter.ai` are now
  priced from OpenRouter's own `/api/v1/models` endpoint when litellm's map
  does not carry them, cached and backed off like the existing price-map fetch.
  Date-stamped marketplace ids (e.g. `deepseek-v4-flash-0731`) are deliberately
  NOT aliased to their undated entry: they are separately priced SKUs, and the
  fallback would have overstated cost by ~55% for that model. Models that still
  cannot be priced stay explicitly unpriced rather than being given a guess.
- **Re-onboarding could reactivate an enrollment server-side and then refuse
  it locally**: when `preloop agents onboard` matched an existing enrollment by
  a v1 or legacy runtime-principal id, it PATCHed `lifecycle_action=reenroll`
  and printed "Reactivated ..." *before* deciding whether to re-attach — and
  the re-attach confirmation only ever ran for fuzzy ("fallback") matches. An
  interactive run without `-y` therefore failed with "declined re-attaching
  enrollment ..." without ever asking, leaving the account with a reactivated
  agent and the machine with no config written. The confirmation now runs for
  every non-v2 match (default yes) and happens before any server-side change;
  if the subsequent re-key fails, the enrollment is restored to its previous
  lifecycle state instead of being left reactivated.
- **Paused (suspended) enrollments are now resumed automatically on
  re-onboarding**: only decommissioned agents were revived, so re-onboarding a
  suspended agent left it suspended and every token issuance for it kept
  failing with 403. Onboarding now maps the lifecycle state to the correct
  revival action — `decommissioned` → `reenroll`, `suspended` → `resume`, per
  the backend's lifecycle map — and prints "Resuming paused enrollment ..."
  before doing it.
- **`preloop login` no longer re-authenticates when you are already signed
  in**: it prints the current identity and exits; pass `--force` to switch
  accounts. `--token` and non-interactive logins are unchanged. The install
  script does the same check before prompting, so re-running the installer on
  a machine that already has a valid session goes straight to onboarding
  instead of asking you to log in again.
- **Keychain service names in onboarding output are now quoted**, so the
  hyphenated macOS service `"Claude Code-credentials"` can no longer be
  misread as running into the surrounding prose.
- **Agent pause is now fully reversible** (#193): pausing an agent
  (`lifecycle_action=suspend`) deactivated *every* runtime API key the agent
  owned and closed its runtime session, but resume only flipped the lifecycle
  flag back to `active` — nothing reactivated the keys or reopened the session.
  A resumed agent therefore looked healthy in the console while every gateway
  request 401'd before a usage row could be written, so the agent silently
  logged nothing. Pause is now enforced purely as a lifecycle check on the
  read-through auth path (`authenticate_bearer_token`, API-key auth, and
  runtime token issuance already re-read `lifecycle_state` from the database on
  every request), so credentials are left untouched and resume is an exact
  inverse. Hard credential revocation is now reserved for the terminal states:
  decommission and delete. Resume and `reenroll` additionally heal agents
  bricked by the previous behavior — reactivating that agent's own unexpired
  keys and clearing `ended_at` — without ever reviving a credential an operator
  revoked on purpose.

- **Deterministic agent lookup by source**: `managed_agent.get_by_source()`
  returned an arbitrary row when several agents shared a session source, so a
  stale suspended or decommissioned sibling could shadow the live agent during
  token issuance. It now orders by lifecycle state (active, then suspended,
  then decommissioned) and falls back to most-recent-first.

- **Streaming model-gateway requests were cut off at 60s with a 504**: the
  `/openai`, `/anthropic` and `/gemini` routes are the only ones that relay
  streaming LLM responses, and they were the only proxied routes with no
  `proxy_read_timeout` override — so they inherited nginx's 60s default at
  *both* proxy layers (the console nginx and the ingress, which has its own
  independent default). Time-to-first-byte on a streaming completion is the
  model's thinking time, so this was deterministic on prompt size rather than
  intermittent: short prompts answered in seconds, while one large enough to
  make the model reason past a minute was killed by the proxy. The client saw
  a 504 that the gateway never observed and could not report, since the
  request was terminated in front of the application. All three routes now
  carry an explicit timeout (configurable via `gateway.proxy.*`, default
  900s), the ingress carries the matching annotations so a default install is
  correct without extra flags, and `proxy_buffering` is off so tokens are
  relayed as they arrive instead of being accumulated by nginx. A chart test
  asserts all of this so the override cannot be silently dropped again.

## [0.14.0] - 2026-08-07

Highlights: **Cursor usage import** brings bundled-model spend into Cost
analytics, **rate-limit intelligence** turns upstream 429s into a headroom
report, and **agent identity v2** gives managed agents a stable durable id
across renames and re-onboarding.

### Added

- **Auxiliary model fallback to system-wide default**: approval summaries and
  session/interaction titles now automatically retry with the system-wide
  default model when the account's primary model fails (auth error, provider
  error, or timeout). The fallback is subject to a per-account daily cap
  (default 50, configurable via `PRELOOP_AUX_FALLBACK_DAILY_CAP`) and emits a
  deduped warning per account per day when triggered. No fallback occurs if the
  system default is the same model that failed or if no system default is
  configured. The main gateway/completion path is unaffected and never falls
  back. Failures degrade gracefully (approval summary returns None, session
  titles use local fallback).

- **Cursor bundled-model usage import** (#123): Cursor's Composer/Auto models
  never traverse the model gateway, so their spend was invisible. Two new
  endpoints ingest it: `POST /api/v1/usage/import` for normalized events and
  `POST /api/v1/usage/import/csv` for the Cursor dashboard Usage CSV export
  (case-insensitive, order-independent headers, with an optional `column_map`
  for other export shapes). Imported events are attributed to a managed agent
  and land in the cost ledger as `action_type='imported_usage'` rows labeled
  `usage_source='imported'` / `cost_source='imported'`. Imports are idempotent:
  every event carries a dedupe fingerprint backed by a unique database index,
  so re-importing the same CSV reports `skipped_duplicates` instead of
  double-counting. Imported spend surfaces as a separate `imported_usage`
  block in `GET /api/v1/cost/summary` and never mixes into gateway
  `estimated_cost`, budgets, or spend caps. Cost analytics renders this as an
  "Imported usage" section showing imported events, tokens, and cost, plus a
  per-model table with the source and the last event time. The section carries a
  "Not gateway metered" badge and stays out of the spend metrics, budgets, and
  breakdowns, which continue to describe gateway-metered traffic only. It is
  hidden when the selected window holds no imported usage.
- **Rate-limit intelligence and subscription headroom** (#136): the gateway now
  captures upstream 429s and provider rate-limit headers (`Retry-After`,
  `anthropic-ratelimit-*`, `x-ratelimit-*`) as real observations, normalizes
  them into rate-limit snapshots, and persists them on the usage row.
  `GET /api/v1/account/gateway-usage/rate-limits` reports rate-limited request
  counts, blocked time, quota-exhausted vs transient breakdown, and per-model
  and per-session detail. Undocumented provider headers are preserved verbatim
  rather than presented as normalized facts.
- **Stable v2 managed-agent identity**: the CLI derives `session_source_id`
  from host + source type + config path, so an agent keeps one durable
  identity when its display name changes or it is re-onboarded. Use
  `--no-reuse` for a salted escape hatch. Adds `enrollment_hostname` and
  `identity_derivation` columns.
- **`POST /api/v1/agents/{id}/rekey`** and **`POST /api/v1/agents/{id}/merge`**:
  rewrite or consolidate durable principal ids across usage, sessions,
  budgets, and approvals, with dry-run support. Exposed as
  `preloop agents merge`.
- **`permission_prompt` builtin for Claude Code approvals** (#132): implements
  Claude Code's `--permission-prompt-tool` contract, resolving native tool
  permissions through Preloop policies and approvals.
  `PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS` (default 25) tunes the in-call wait
  before a retryable pending deny. Default-off, so accounts that do not opt in
  pay no context tax. Ships with a general per-agent tool-config scope
  (`ToolConfiguration.managed_agent_id`); null preserves account-wide
  semantics.
- **Per-tool context cost on the Tools page** (#128): every tool shows
  `~N tokens/request` computed from the schema as actually served (including
  injected justification parameters), plus a summary line totalling what
  enabled tools add to every agent request.
- **Optimizer recommends disabling unused builtins** (#146): a deterministic
  `disable-builtin-tools` suggestion for Preloop builtins unused in the session
  with zero account-wide invocations over 30 days, with a one-click apply.
  Savings are not double-counted against `scope-tools`, and agent-provided
  tools are never touched.
- **ask_user in-session delivery** (#130): pending `ask_user` /
  `request_approval` responses now include token-free deep links to the
  specific question (`approval_console_url`, `approval_mobile_link` /
  `preloop://approve/<id>`), and when the asking session's runtime has an
  active Agent Control connection (hermes-preloop / openclaw-preloop), the
  question is also delivered as an audited in-session prompt through the
  existing `send_message` channel. Answers still flow only through the
  governed approval surfaces; first answer wins and late answers get an
  already-resolved response.
- **Review newly unlocked tracker tools after connecting a tracker**:
  `POST /trackers` returns additive `unlocked_tool_names` (server-side
  before/after diff of tracker-gated builtins that are effectively enabled).
  The Trackers page opens an opt-out review dialog listing each unlocked
  tool with its `~N tokens/request` cost and the keep-enabled context-tax
  delta; deselected tools are persisted as builtin `ToolConfiguration`
  rows with `is_enabled: false`.
- **Idle prompt-cache expiry detection**: session context analysis now flags
  content-stable request pairs whose inter-request gap exceeds the provider
  cache TTL and whose ApiUsage rows show a `cache_read` collapse with a
  `cache_creation` spike. Optimize surfaces a measured write-vs-read premium
  (``reduce-idle-cache-expiry`` suggestion + aggregate line); Replay annotates
  the expiry turn. USD figures are catalog-priced or omitted, never invented
  from session averages.
- **Passkey (WebAuthn) sign-in and registration**: register passkeys in user
  settings and sign in from the login page with discoverable credentials (no
  username needed). Feature-flagged via `PASSKEYS_ENABLED` (default `true`);
  relying party and origin overridable with `WEBAUTHN_RP_ID` and
  `WEBAUTHN_ORIGIN`. Passkey logins are audit-logged and trigger the same
  inactivity notifications as password logins.
- **Approval email staggered behind push** (#119): for users with both channels
  enabled, push goes out immediately and email waits 60 seconds, sending only
  if the approval is still pending. Email-only users are unaffected, and any
  push failure falls back to immediate email so delivery never degrades.
  Per-user `stagger_email` toggle (default on) in notification preferences.
- **Security-screen scoring endpoint** (#155):
  `POST /api/v1/security-screen/score` implements QM's external
  security-screen proxy contract. Accepts `{text, hook, metadata}` with the
  operator token in `x-api-key` and returns
  `{score, threshold, primary_outcome}` from a deterministic rule-based
  scorer (prompt-injection markers, destructive commands, destructive SQL,
  secret-exfiltration patterns). Threshold configurable via
  `PRELOOP_SECURITY_SCREEN_THRESHOLD` (default 0.7). Screened text is never
  logged or persisted; no schema changes.
- **`preloop agents remove`**: permanently delete a managed-agent registry
  entry. Refuses when the agent has usage history unless `--force` is passed.
- **CLI install-runtime UX** (#113): an interactive managed-model picker before
  `agents onboard` / `install-runtime` (with `--model` for non-interactive
  use), an explicit gateway round-trip check at the end of install
  (`round-trip OK, model=..., latency=...s`) with an actionable failure
  message, and printed reconfigure/undo hints after mutating agents commands.
- **OpenRouter as a first-class provider in the add-model dialog**: the backend
  has routed OpenRouter since the gateway fix, but the console never listed it,
  so adding an OpenRouter model meant choosing "OpenAI-compatible" and knowing
  the base URL by heart. OpenRouter is now its own entry in the provider list
  with `https://openrouter.ai/api/v1` prefilled, so "Fetch Available Models"
  works without typing an endpoint. The model list comes from OpenRouter's own
  `GET /models` (300+ entries render in full), and the "Other..." escape hatch
  still accepts custom identifiers such as the Auto Router
  (`openrouter/auto-beta`).
- **Moonshot (Kimi), Z.ai (GLM) and Mistral as first-class providers**: three
  new entries in the add-model dialog, each with its base URL prefilled and a
  link to the provider's key page, so "Fetch Available Models" works without
  typing an endpoint. Moonshot ships with bundled pricing for `kimi-k3`,
  `kimi-k2.7-code`, `kimi-k2.7-code-highspeed` and `kimi-k2.6` taken from
  Moonshot's published price list, so Kimi traffic is cost attributed from the
  first request instead of landing as unpriced usage. `kimi-k3` leads the
  keyless Moonshot list. Mistral is a BYOK option that keeps model traffic with
  a European provider for teams that care where inference runs.
- **Model lists say where they came from**: the available-models endpoint now
  returns `{models, source, error}` instead of a bare array, and the dialog
  renders a short notice when a list is the bundled fallback rather than the
  provider's live catalog, naming the reason (request timed out, network error,
  provider returned nothing, no API endpoint configured). With no key entered
  the notice invites you to add one and fetch again instead of blaming the
  provider. The reason vocabulary is fixed and carries no provider text, so a
  failing provider cannot echo a URL or key material into the console.

### Changed

- **`preloop agents offboard` archives instead of deleting**: offboard now
  decommissions the managed-agent row (PATCH `lifecycle_action=decommission`)
  so usage history and audit trail remain. Re-onboarding reactivates an
  archived match; use `preloop agents remove` for permanent deletion.

### Fixed

- **Session tracking for all agents** (#190): agents that authenticate with a
  durable managed-agent credential share one machine-scoped runtime principal,
  so every conversation on a machine collapsed into a single runtime session
  that never ended. Codex (`Session-Id`/`Thread-Id`), OpenCode (`X-Session-Id`)
  and any client sending OpenAI's `prompt_cache_key` are now split per
  conversation. Agent-native headers are only trusted when the credential
  identifies that agent, since `Session-Id` and `X-Session-Id` are generic
  names an intermediary may stamp. `X-Preloop-Session-Id` still takes
  precedence over everything. The `preloop agents` OpenClaw provider now
  enables `supportsPromptCacheKey`, so OpenClaw stops stripping its own
  conversation key against the Preloop gateway (this also improves upstream
  prompt-cache hit rate). Session identity telemetry follows OpenTelemetry
  GenAI's `gen_ai.conversation.id` vocabulary.

- **Sessions from agents that send no conversation id are now bounded by
  inactivity** (#190): Gemini CLI, Hermes and OpenClaw's Anthropic transport
  put no session id on the wire at all, so their sessions previously grew
  forever. After an idle window (`RUNTIME_SESSION_IDLE_TIMEOUT_MINUTES`,
  default 720, set to `0` to disable) the stale session is closed at its own
  last activity, so history is never rewritten, and the next request starts a
  new one. This is a fallback only: an agent that does identify its
  conversation is never split by the clock.

- **Codex flows failed at their first model call** (#190): every Codex flow
  errored with `Missing required parameter: 'tools[N].name'` on OpenAI models
  or `unknown variant 'namespace'` on DeepSeek, because the Codex CLI sends
  tool shapes (freeform `custom` tools, `namespace` containers, host-executed
  search tools) that upstreams reject, and the gateway rewrote custom tools
  into a form that dropped their name for models routed to the Responses API.
  Tools are now translated into plain function tools, with namespaced tools
  flattened rather than dropped so an agent keeps its MCP toolset, and tool
  calls are rendered back in the shape Codex expects.

- **OpenClaw plugin manifest migrated to the OpenClaw 2026.7.2-beta.7 schema**
  (`@preloop-ai/openclaw-plugin` 0.2.1): the ClawHub listing showed a
  `manifest-unknown-fields` warning because `openclaw.plugin.json` declared 11
  top-level keys that are not part of OpenClaw's published `PluginManifest`
  type. The manifest now carries only `id`, `name`, `description`, `version`
  and a real JSON Schema `configSchema`; the packaging and runtime metadata
  (`before_tool_call` hook, `tool_approval` capability, permission strings,
  config path, and the `preloop-openclaw-plugin verify` command) moved into the
  `openclaw` object in `package.json`, which is where OpenClaw and ClawHub read
  package-level metadata. Plugin behaviour is unchanged: the hook is registered
  in code and the config is read from the same
  `plugins.entries.preloop-plugin.config` path as before. The package lockfile
  was also regenerated (it still claimed 0.1.0 while the package said 0.2.0).
  ClawHub validation against an OpenClaw 2026.7.2-beta.7 checkout now reports 0
  errors and 0 warnings.
- **Gateway no longer returns 502 when activity metadata contains binary
  content**: an agent that fetched a gzip or otherwise binary URL through the
  gateway could take down its own request. The response body was embedded into
  `runtime_session_activity.metadata` (JSONB), Postgres rejected the NUL byte
  it contained (`UntranslatableCharacter`), and because that insert shares the
  request's database session, the failed flush left the session in a
  pending-rollback state. A model call that had already succeeded upstream came
  back to the customer as a 502, and later operations on the same session
  failed too. Three changes: all activity and usage metadata is now sanitized
  of NUL, control characters and lone surrogates (tab, newline and carriage
  return are preserved) before any JSONB write; request and response bodies
  stored in activity metadata are capped (default 8192 characters per string,
  `MODEL_GATEWAY_ACTIVITY_MAX_BODY_CHARS`) with an explicit truncation marker,
  since one incident row reached 533,682 characters; and usage recording is now
  non-fatal, rolling the session back and logging the failure type so that
  bookkeeping can never fail a request whose model call succeeded.

- **Auxiliary model calls resolve credentials from the secret service**: nine
  internal sites (approval summaries, session/interaction titles, policy
  generation, agent name extraction, issue compliance/duplicates/dependencies)
  were reading the raw `api_key` column directly instead of resolving via the
  secret service, so accounts whose models use `credentials_secret_id` got
  silent 401s. All nine sites now route through a shared credential resolver
  that handles legacy plaintext keys, vault-backed secrets, OAuth, and ambient
  credentials identically to the main gateway path. The `os.getenv` fallback in
  issue compliance and duplicates endpoints is preserved.
  - The compliance improvement suggestion and duplicate resolution suggestion
    endpoints built their client with no credentials at all, so they used
    whatever ambient `OPENAI_API_KEY` the process happened to have (and failed
    outright when it had none) regardless of the account's configured model.
    Both now resolve the account model's credentials and honor its custom
    endpoint.
  - Dependency detection now forwards the model's custom endpoint as
    `base_url`; previously it resolved the key but dropped the endpoint,
    sending traffic for custom-endpoint models to the default provider.

- **DeepSeek and Qwen model pickers show the models the provider actually
  serves**: both providers were queried with a valid API key and the response
  was thrown away, the key being validated and nothing more, so the picker only
  ever offered a catalog hardcoded in early 2025. Newer models such as
  `deepseek-v4-flash` and `deepseek-v4-pro` were invisible in the console even
  though the bundled price table already prices them. The live list is now
  returned (sorted and de-duplicated) whenever a key is supplied. An invalid
  key still surfaces as an authentication error; a network or listing failure
  falls back to the bundled catalog instead of emptying the picker. The
  keyless fallback catalog now includes the DeepSeek v4 models.

- **Every provider now attempts a live model list**: DeepSeek and Qwen were
  fixed earlier, but the same fetch-and-discard pattern survived elsewhere.
  Anthropic returned a list hardcoded in early 2025 after spending a paid
  `messages.create` call purely to check the key; it now lists models through
  the Anthropic models endpoint and costs nothing to refresh. Google spent a
  paid `generate_content` call for the same reason and silently returned its
  hardcoded list when the listing came back empty; the paid ping is gone and an
  empty listing is reported rather than hidden. OpenAI truncated the account's
  catalog to the first ten ids and filtered to `gpt-*`, which hid the entire
  o-series and would have hidden every future family; the cap is removed and
  non-chat ids (embeddings, whisper, tts, image, moderation) are excluded
  instead. No provider returns a bundled list without saying so.

- **Failed model tests said nothing useful**: testing a model that the upstream
  provider rejected showed only "Failed to run model request" while the real
  reason, for example "No allowed providers are available for the selected
  model", was visible only in the gateway log. The provider's own message is now
  lifted out of the upstream error and shown, with a short hint naming the
  provider. The surfaced text is scrubbed for credentials and capped in length,
  and stack traces and provider metadata blobs are not included.

- **Editing a model with a stored key failed**: opening any saved model and
  changing a field posted the whole form back, including the credential fields
  belonging to the stored secret, and the API rejected it with
  `credential_type/credential_payload cannot be combined with external
  credential fields`. Editing was effectively impossible without deleting and
  recreating the model. The update now sends only the fields the form manages,
  and credential fields only when a new API key is actually typed.

- **Commit statuses post to the repository that triggered the flow** (#175): a
  flow watching several projects always posted its GitHub check to
  `trigger_project_ids[0]`, so a push or pull request in any other watched
  repository targeted the wrong repository and the provider rejected the call
  with `422 No commit found for SHA`. The failure was swallowed, so the run
  still looked healthy while no check ever appeared. The project is now
  resolved from the repository that actually triggered the execution. When the
  triggering repository cannot be matched to a Preloop project, Preloop refuses
  to guess and skips the status instead of posting to an unrelated repository,
  and every skip or provider failure is surfaced as a warning on the execution
  timeline rather than only in the server log.
- **Dashboard Recent Flow Executions dismiss control stays reachable** (#174):
  a long error message, typically a git clone failure containing an unbreakable
  repository URL, widened the text column past the card and pushed the dismiss
  button outside it, so a failed run could not be cleared from the dashboard.
  The text column can now shrink, long URLs and paths wrap, the message is
  capped at three lines with the full text available on hover, and the status
  tag, links, and dismiss button keep their size at every viewport width.
- **Managed agents report their real product kind** (#123): Cursor, Windsurf,
  VS Code, Antigravity, and Devin agents all recorded `agent_kind` as
  `desktop_agent` (or `custom` when created via `POST /api/v1/agents`), because
  the kind was derived from the connection's `session_source_type`. As a
  result they showed as generic agents in the console, and the default
  attribution target for `POST /api/v1/usage/import` could never be resolved
  (a bare import returned HTTP 422 for every account). `agent_kind` is now
  decoupled from `session_source_type`: `POST /api/v1/agents` accepts an
  optional `agent_kind`, and the CLI reports the product it is onboarding when
  minting a runtime-session token. `session_source_type` is deliberately
  unchanged, since it is part of the durable v2 principal-id fingerprint:
  existing enrollments keep their identity, spend history, and credentials,
  and are refined in place rather than re-keyed. An older CLI that does not
  send `agent_kind` can no longer reset a known kind back to the generic one.
- **Gateway upstream provider errors are classified** (#116, #117, #118): a
  shared `classify_upstream_error` taxonomy (`network`,
  `upstream_overloaded`, `upstream_rate_limited`, `upstream_quota_exhausted`,
  `upstream_auth`, `upstream_disconnect`, `upstream_error`,
  `client_cancelled`) covers streaming and non-streaming paths. Connection
  refused and transport failures now return a clear **503** instead of an
  opaque 500, mid-stream provider disconnects emit an SSE
  `upstream_disconnect` event followed by `[DONE]`, and quota-exhausted 429s
  are marked terminal with `Retry-After` / `X-Preloop-Retry-Terminal` so
  runtimes fail fast. The failure class is persisted on the usage row
  (`ApiUsage.error_class`) so cost and session views can separate
  provider-side failures.
- **ask_user approve→execute handoff**: replaying an approved `ask_user`
  through `get_approval_status` now returns the approver's comment (the
  human's answer) as the tool result instead of losing it; async-workflow
  pending payloads pass through to the agent instead of being misreported
  as "No answer provided".
- **Sessions no longer expire aggressively**: refresh failures caused by
  transient errors (5xx, network) no longer clear tokens and force re-login;
  only definitive 401/403 does. OAuth logins now store refresh tokens.
  Active sessions slide up to a 30-day cap.
- **CLI build repair** (#144): restore `recoverDeferredGatewayValidationFailure`
  in `cli/internal/cmd`, which a bad merge left uncompilable and which broke
  the Windows CLI test job on every open PR.
- **Code Quality / Scorecard hygiene**: clear GitHub Code Quality
  maintainability warnings (implicit string concat in gateway tests;
  unused-export false positives), pin GitHub Actions and Docker base images by
  digest, bump the CLI Go toolchain to 1.26.5 and
  `golang.org/x/{text,crypto,sys}` for Scorecard vulnerability findings,
  override frontend `basic-ftp`/`yaml` advisories, harden refresh-token error
  responses, and document/wire `REFRESH_TOKEN_EXPIRE_DAYS` / `MAX_SESSION_DAYS`
  in Helm.
- **Single Alembic head restored** (#162, #163): parallel feature merges left
  the migration graph with multiple heads, breaking `alembic upgrade head` on
  self-hosted upgrades. The heads are collapsed into one mergepoint
  (`20260801_stagger_email`) with a regression guard.
- **Hermes plugin verify crash** #165: AgentControlConfig in preloop 0.13.x
  does not expose a runtime attribute. The Hermes plugin reads config.runtime,
  but that field is only present in the raw YAML config block, not the parsed
  dataclass.
- **OpenRouter models routed to the wrong vendor** (#172): a model id
  containing a slash was treated as `provider/model` before the stored
  provider and endpoint were consulted, so an "OpenAI-compatible" model on
  `https://openrouter.ai/api/v1` with the id
  `deepseek/deepseek-v4-flash-0731` was sent to api.deepseek.com with the
  vendor prefix stripped, producing upstream `502 Invalid URL` errors. The
  Auto Router (`openrouter/auto-beta`) failed for the same reason. The stored
  `provider_name` and `api_endpoint` now take precedence over the prefix
  heuristic: concrete OpenRouter ids, the `openrouter/`-prefixed workaround
  form, and the Auto Router all route to OpenRouter with the model id intact.
  Users who added the `openrouter/` prefix by hand are not broken by the fix.
- **Model picker was empty for OpenRouter** (#171):
  `available-models` returned `[]` for every openai-compatible provider,
  because only the built-in providers had a discovery path. The configured
  endpoint's OpenAI-compatible `GET /models` is now queried, so OpenRouter,
  vLLM, LM Studio, and similar endpoints populate the picker. The request
  takes an `api_endpoint`, which the picker sends from the form.

### Security

- **Provider API keys no longer travel in the URL**: the
  `/api/v1/ai-models/providers/{provider}/available-models` endpoint accepted
  `api_key` as a query parameter, so live provider keys were written to
  server access logs in plaintext. The key now travels in the POST body (or
  the `X-Provider-Api-Key` header on the deprecated GET form) and the query
  parameter has been removed rather than deprecated. These endpoints also now
  require authentication, and the endpoint they fetch is validated so it
  cannot be aimed at loopback or link-local addresses. **Operators should
  rotate any provider key entered through the model picker before this
  release**, and check access logs for `api_key=`.

## [0.13.1] - 2026-07-28

### Added

- **SignPath code signing policy** on the README and release notes (Windows
  binary section), required for SignPath Foundation attribution
  (`docs/code-signing-policy.md`).

- **Windows PowerShell CLI installer** (`install-cli.ps1`) with
  `irm https://preloop.ai/install/cli.ps1 | iex`, release `SHA256SUMS`, and
  docs for Defender false-positive recovery (`docs/windows-cli.md`).
- **Optional SignPath Authenticode signing** for Windows CLI release
  binaries, plus PE version metadata via `go-winres`, and optional
  VirusTotal upload when `VIRUSTOTAL_API_KEY` is set
  (`docs/windows-code-signing.md`).

### Fixed

- **CLI installer on 32-bit Git Bash / MSYS**: `detect_arch` now prefers
  `PROCESSOR_ARCHITEW6432` / `PROCESSOR_ARCHITECTURE` so 64-bit Windows no
  longer fails with `Unsupported architecture: i686`.

## [0.13.0] - 2026-07-26

### Added

- **Account-wide governance defaults for native tool approvals.** New
  `GET/PUT /api/v1/account/governance-defaults` endpoints store account-level
  defaults that every managed agent inherits, with per-agent
  inherit/override controls in the Console (Tools view account panel and the
  agent detail view). Resolution is fail-closed: explicit per-agent value →
  account default → enforce.

- **Claude Code model-family fidelity.** Onboarding imports one gateway
  model per selectable Claude family (opus/fable/sonnet/haiku) sharing a
  single credential secret, so `/model` switching, background fast-path
  requests, and subagents keep native UX while routing through Preloop. The
  gateway lazily auto-registers unknown `claude-*` identifiers requested
  over a subscription-OAuth credential (e.g. new dated snapshots after a
  Claude Code update) against the same credential
  (`MODEL_GATEWAY_CLAUDE_FAMILY_AUTOREGISTER_ENABLED`, default on). Fable is
  now a first-class family, and Fable-defaulted Max accounts (including
  `[1m]` context-window variants) route correctly.

- **Session History redesign.** The transcript now defaults to newest-first
  (messages within each turn follow the turn sort), partially cached
  requests collapse their re-sent prompt-cached prefix behind a labeled
  strip, and the session list hands its column to the transcript once a
  session is selected — collapsing into a compact picker bar with an
  animated hand-off. Plus: keyboard navigation (`j`/`k`/arrows, `Home`/`End`,
  `Enter`/`o` to expand), clickable summary-bar stats (Cost jumps to the most
  expensive turn, Outcome to the first failure), relative turn timestamps
  with the absolute time on hover, and a deep-linkable replay mode
  (`?replay=` alongside `?sessionId=`). All motion respects
  `prefers-reduced-motion`.

- **Onboarding UX hardening (CLI).** Batch onboarding runs verified-model
  agents first, uninstalled runtimes left behind as config-only are
  detected and skipped, interactive onboarding asks for the agent name
  exactly once, failures point at the troubleshooting docs, and OpenClaw's
  plugin trust gate is satisfied with guidance for unboarded installs.
  Claude Desktop onboarding writes a stdio `mcp-remote` bridge, and
  non-Anthropic managed models map all Claude Code model selectors so
  background/fast-path requests resolve too.

- **User hard-delete.** User/account hard-delete CRUD that preserves
  audit/usage history; Claude Code custom API key fingerprints are
  pre-approved on onboard. Permanent delete stays out of the OSS console
  (site-admin/billing paths own Stripe cleanup when the billing plugin is
  present).

### Changed

- **Native `Write`/`Edit` mirroring for Claude Code asks by default.** The
  permission hook now mirrors stock Claude Code — which prompts for
  workspace edits in default permission mode — instead of silently
  auto-allowing them. Approval-timeout denials now carry a `timed_out`
  marker so hook adapters with a native "ask" verdict hand the prompt back
  to the agent's local UI instead of hard-denying.

### Fixed

- **Windows: slash-rooted paths in the workspace-edit check.**
  `filepath.IsAbs("/etc/passwd")` is false on Windows, which routed
  slash-rooted paths down the workspace-local branch and auto-allowed them
  on Windows only. Slash- and backslash-prefixed paths are now treated as
  rooted on every host OS.

- **Claude family auto-registration is savepoint-scoped.** A registration
  failure now rolls back only its own writes instead of discarding
  unrelated pending state from the request pipeline.

## [0.12.8] - 2026-07-19

### Fixed

- **Models imported from custom OpenAI-compatible providers failed at the
  gateway.** Hermes configs can declare arbitrary provider names for
  OpenAI-compatible endpoints (`model.provider: custom`, e.g. a
  `kimi-for-coding/k3` entry); the gateway forwarded the name to litellm as a
  provider prefix, which litellm rejects ("LLM Provider NOT provided") even
  with `api_base` set — so onboarding live-validation and all model traffic
  for such agents failed. Unknown providers with their own endpoint now route
  through litellm's generic OpenAI-compatible adapter. All litellm
  model-string building is unified in one shared module, fixing the same
  latent break in policy generation, approval summaries, session-explorer
  analysis, and agent-name extraction when the account default model is a
  custom-provider one.

## [0.12.7] - 2026-07-19

### Added

- **Bootstrap setup token for the first registration.** On a fresh (zero-user)
  instance with `PRELOOP_BOOTSTRAP_TOKEN` configured, `/register` requires the
  token: the installer generates one, persists it to the instance `.env`, and
  prints a `/register#bootstrap=<token>` setup link to the terminal only. This
  closes the race where a stranger could claim a freshly installed public
  instance before its operator. First signup is serialized with a database
  advisory lock, and account+user+role now commit in a single transaction.
- **Async session-optimization jobs.** `POST /account/runtime-sessions/{id}/optimizations/jobs`
  runs the analysis in a bounded background worker and returns `202` with a
  pollable job; the console Optimize tab shows analyzing / failed+retry /
  no-waste states instead of a spinnerless multi-minute wait. The synchronous
  endpoint is unchanged.
- **Activation telemetry markers.** Self-hosted instances report a one-time
  `install_completed` marker on the existing daily version check-in, and the
  CLI reports a one-time `cli_first_run` marker — both suppressed by
  `PRELOOP_DISABLE_TELEMETRY`. A new in-instance `first_session_seen` hook
  registry lets plugins observe first agent activity; the event never leaves
  the instance. The full contract is documented in SECURITY.md.

### Fixed

- **Per-principal model authorization at the gateway.** Model listing,
  requested-model resolution (exact and suffix), and default-model selection
  now all consume one authorized-model computation: principal-bound
  subscription-OAuth models are visible only to their bound managed agent, and
  credentials with no bound models fail closed instead of seeing everything.
  Rejections return `model_not_authorized` with the usable model ids.
- CLI first-run telemetry read `first_run=false` on the very first run.

## [0.12.6] - 2026-07-19

### Fixed

-  Hero title rendering: escaped gradient span shown as literal text

## [0.12.5] - 2026-07-19

### Fixed

- **The free/trial hosted-model spend cap could be bypassed by cheap traffic.**
  The cap summed gateway usage from a query that orders models by *request
  count* and then truncates to 20 rows, so an account making thousands of cheap
  BYOK calls pushed its low-volume, high-cost hosted-model usage past the
  cutoff. That spend was never summed and the account counted as $0 against
  `billing_trial_hosted_model_hard_cap_usd` — the hard cap silently stopped
  enforcing, and founder-paid hosted inference ran unmetered for exactly the
  accounts spending the most. The cap now filters to hosted models in SQL and
  reads every matching row, since truncating a SUM by request count can never
  produce a correct spend total.
- **A per-subject `allowed_models` policy only governed one spelling of a
  model.** The gateway resolver accepts both a model's canonical alias
  (`anthropic/claude-opus-4-1`) and its bare provider-suffix form
  (`claude-opus-4-1`), but the budget preflight compared the raw client wire
  string, so the two spellings were separate policy keys and an admin who
  listed one had not listed the other. The check now keys off the resolved
  model and matches any spelling that reaches it — canonical alias, configured
  alias, bare identifier, or the raw request string — so one allowlist entry
  covers the model however a client names it. Relatedly, a request naming no
  model at all skipped the allowlist entirely; enforcement now runs whenever an
  allowlist exists and fails closed. Accounts with no `allowed_models`
  configured are unaffected.
### Added

- **One provider key can now back several models.** After a provider key
  validates, the add-model dialog offers the rest of that provider's models
  under "Also add", creating an `AIModel` row per selection that reuses the
  single stored credential. Deleting one of them leaves the key in place for
  the others; deleting the last one removes it.

### Fixed

- **Model resolution was nondeterministic when several models shared an
  identifier suffix.** The gateway matched a requested model against an
  unordered query and returned on the first suffix match, so a bare
  `claude-sonnet-4-5` could resolve to `anthropic/…` on one request and
  `bedrock/…` on the next — a different `ai_model_id`, and therefore different
  pricing, between otherwise identical requests. A suffix match on an earlier
  row could also beat an exact match on a later one. Exact alias matches now
  always win, and the candidate list is ordered deterministically
  (account-owned models before system defaults, then oldest first). This was
  latent while accounts held one model each; multi-model keys make it
  reachable.

## [0.12.4] - 2026-07-18

### Fixed

- **Push notifications were failing for every Android device.** Three defects
  composed: the app registered a literal `fcm_unavailable_<millis>` placeholder
  when the Firebase token fetch failed (non-blank, so it passed every backend
  check before FCM rejected it); error classification matched substrings that
  miss `INVALID_ARGUMENT`, so the bad token was never pruned and was retried on
  every approval; and the token-refresh endpoint 404'd inside a log-only catch,
  so it could never be replaced. FCM errors are now classified by type, only
  client-side faults prune (a credential outage must not wipe every user's
  token), the Firebase `project_id` is logged on failure, and placeholder-shaped
  tokens are rejected at registration.
- **The Hermes plugin gated nothing.** `pre_tool_call` was registered as `async
  def`, but Hermes invokes plugin hooks synchronously and discards non-dict
  results, so every tool call proceeded ungated. A synchronous bridge now spans
  the async decision path. Unreadable configuration and non-mapping response
  bodies were two further silent-allow paths and now block.
- **Estimated savings could exceed the analyzed scope** (131% observed). Schema
  tokens were already resend-aware and were then multiplied by `resend_count`
  again, making `scope-tools` savings quadratic. Savings now roll up through a
  deduped profile-level total, clamped to analyzed scope with a logged warning.
- Principal-bound OAuth models are no longer auto-selected as the default. They
  cannot serve server-side generation, so a user whose only credential was a
  Claude Code or Codex subscription hit a server-side failure on their first
  optimization run. The first BYOK model wins instead.
- `release.py` now restamps `openapi.yaml`, which previously went stale on every
  version bump and failed the lint job on each release.
- The installer no longer breaks under Git Bash: MSYS rewrote the certbot `-w`
  path into the Git install directory.

### Added

- Bundled example session on the Optimize tab, shown when an analysis yields no
  savings. It runs the production analyzers over an in-memory transcript with
  zero database writes, so it cannot contaminate cost or savings aggregates, and
  is labelled as an example rather than the user's own data.
- Admin-only push test-send that exercises the real provider path and surfaces
  the verbatim provider error. The synthetic approval is persisted nowhere, so it
  cannot appear in approval lists, feeds, or metrics.
- Windows documentation: the OSS stack already ran under Docker Desktop with the
  WSL2 backend and Windows CLI binaries already shipped on every release, but
  neither was documented. Native Windows support is explicitly not claimed.
- Claude Desktop discovery now resolves `%APPDATA%` on Windows via
  `UserConfigDir`, which also picks up `~/Library/Application Support` on macOS.
- Non-gating `windows-latest` CI job for the CLI.
- PyPI metadata (keywords, classifiers, license, project URLs), which was
  entirely absent, and a refreshed Helm chart description and keywords.

### Changed

- OpenClaw and Hermes runtime plugins to 0.2.0. ClawHub publishing is automated
  alongside npm and guarded by a post-publish digest comparison — the two
  registries had shipped different artifacts under the same version.

## [0.12.3] - 2026-07-18

### Fixed

- Console nginx no longer 504s long-running API requests: the `/api/` proxy
  timeouts (console image and helm chart nginx configmap) were raised from 60s
  to 300s. LLM-powered cost optimization suggestions
  (`POST /api/v1/billing/cost/runtime-sessions/{id}/optimizations`) and replay
  verification legitimately take ~90s on slower BYOK models; the browser got a
  504 while the backend finished and cached the result, so a retry succeeded
  instantly and the feature read as broken. Static-asset serving is unchanged.
  The durable fix — running these analyses as async jobs with polling/SSE — is
  tracked as a follow-up.

## [0.12.2] - 2026-07-18

## [0.12.1] - 2026-07-17

## [0.12.0] - 2026-07-17

### Added

- Recorded end-to-end lifecycle rig (`scripts/e2e-rig/`): drives the full
  offboard → teardown → reinstall → onboard → verify → offboard cycle of an
  OSS instance on a real VM, records every browser and terminal step, and
  asserts each agent's model/MCP config is restored after offboarding. The
  deep, recorded complement to CI's release smoke test
  (`scripts/release_smoke_test.sh`); see `scripts/e2e-rig/README.md`.
- **Session optimization, one-click apply, and replay verification are now
  open source.** The full value loop moved from the proprietary billing plugin
  into the core backend: evidence-grounded waste findings for a runtime
  session (`POST /api/v1/billing/cost/runtime-sessions/{id}/optimizations`),
  one-click apply of suggested governance/budget actions (`.../optimizations/apply`,
  `GET .../optimizations/actions`), and consent-gated replay verification of a
  candidate's savings (`.../replay`) — all powered by your own model keys
  (BYOK). New service modules: `preloop.services.session_optimization`,
  `preloop.services.context_analysis`, `preloop.services.replay_savings_service`,
  `preloop.services.replay_harness`, `preloop.services.savings_measurement`,
  and `preloop.services.budget_headroom` (account hard-cap headroom for the
  replay feasibility precheck).
- **Analysis-model authorizer extension point**
  (`preloop.services.optimization_gating`): deployments that meter built-in
  hosted models (operator-paid compute) can register an authorizer consulted
  before any LLM-powered analysis runs. The open-source default allows all
  models; deterministic analysis and BYOK models are never gated.
- The `optimization_result_viewed` audit event is now emitted by the core
  optimize endpoint in every edition, so deployments can measure when users
  first see their own waste number.

### Fixed

- **OSS installer trust repairs** (`scripts/install-oss.sh`):
  - **Admin email is validated at the prompt.** The installer previously
    accepted an empty admin email and only failed at the very end of the
    install (`create_first_user.py` requires an email), leaving the operator
    with an account that does not exist and signups silently open. The prompt
    now loops until a plausible address is given (or first-user creation is
    explicitly skipped), and unattended runs (`PRELOOP_ADMIN_*`) fail fast
    before any work when the email is missing or malformed. If first-user
    creation still fails at runtime, the installer now ends with a loud `!!!`
    banner — what failed, that signups are still open, and the exact retry
    commands — and exits non-zero, instead of a warning that scrolled away.
  - **`curl | sh` stdin theft fixed.** `docker compose exec`/`run` inherited
    the pipe sh was still reading the script from, consuming unparsed script
    bytes and crashing the installer mid-run ("Syntax error: Unterminated
    quoted string"). Every docker invocation now redirects stdin from
    `/dev/null`, and the whole script is wrapped in a `main()` invoked on the
    last line, so a partial download or stdin consumption can never execute a
    half-parsed script.
  - **Docker daemon preflight.** Before doing anything, the installer verifies
    the docker CLI exists AND the daemon answers within 10 seconds
    (`timeout 10 docker info`, with a fallback when `timeout` is absent), and
    that Docker Compose v2 is available — with distinct, actionable messages
    for "not installed", "daemon not running", and "daemon wedged — restart
    Docker Desktop". Previously a hung Docker Desktop passed the binary check
    and the install stalled forever at the first pull with no message.
  - **Quiet, logged docker output.** Image pulls and `compose up` chatter
    (~3,500 lines of layer-progress redraws) now go to
    `~/.preloop-oss/install.log`; the terminal gets a few curated status lines
    and the log path. Failures print the last log lines inline.

## [0.11.1] - 2026-07-14

### Fixed

Add missing create_first_user.py script

## [0.11.0] - 2026-07-13

### Overview — 0.11.0 since 0.10.0

Where 0.10.0 turned Preloop into an agent control plane, **0.11.0 makes it
trustworthy to run**: the money is counted correctly, the control channel stays
up, agents can ask you questions instead of only asking permission, and the
self-hosted install is something you can actually put on the public internet.
This rolls up everything in 0.11.0-rc.0 and 0.11.0-rc.1; the highlights:

- **Token and cost accounting you can audit.** Streaming requests recorded zero
  tokens unless the client happened to opt in — the gateway now always requests
  usage from upstream, estimates when a provider withholds it, and still records
  a row when the client disconnects mid-stream. Prices come from a vendored,
  versioned catalog (`scripts/update_model_prices.py`) instead of whatever
  litellm version happened to be installed, with live lookup for models it has
  never seen. Overrides are resolved through one code path (with currency and
  FX support), cache-read and reasoning tokens are first-class columns, and
  historical rows can be repriced retroactively. Unpriced usage is now visible
  rather than silently summing to zero.
- **Agent questions, not just approvals.** The new `ask_user` tool lets an agent
  ask you a real question — multiple choice, free text, or both — routed through
  the same approval, notification, and audit pipeline. It is answerable from the
  Console, the iPhone, and the Apple Watch (standalone, with dictation and
  spoken summaries, so an answer never requires reaching for your phone).
- **Agent Control that stays connected.** Durable managed-agent credentials were
  rejected by the control WebSocket, and the CLI wired the control channel with
  a token that expired after two hours — together these took OpenClaw and Hermes
  offline shortly after every onboard. Both are fixed, and a rejected control
  connection now logs why instead of a bare 403.
- **A self-hosted install that survives contact with the internet.** The OSS
  installer now asks for the instance's public URL, provisions a Let's Encrypt
  certificate, configures SMTP, creates the first user, closes public signup,
  and upgrades an existing instance in place (with a database backup taken
  first) instead of half-reconfiguring it.
- **Hardening.** A dozen security fixes, including refresh tokens being accepted
  as access tokens, an unauthenticated debug endpoint that echoed credentials,
  MCP firewall and approval checks that failed *open* on error, and tracker
  credentials stored in plaintext.

**Upgrade notes:** PostgreSQL **15+ is now required** (see 0.11.0-rc.0). Run
`alembic upgrade head`; the budget spend-bucket migration deduplicates existing
rows automatically.

### Fixed

- **Agent Control died two hours after every onboard**: the CLI wrote the
  short-lived runtime *session* token (120-minute expiry) into the runtime
  plugin's control config, while every other integration got the 365-day durable
  managed-agent credential. The control channel has no token refresh, so OpenClaw
  and Hermes silently dropped offline once it expired and only came back after a
  re-onboard. The control config now carries the durable credential, and the
  helper takes the credential rather than a bare token so a short-lived one
  cannot be wired in again. A rejected control WebSocket also logs the reason —
  previously a pre-accept close surfaced as a bare `403` with no explanation
  anywhere.
- **Self-hosted console could not reach its own API**: the released compose file
  never set `API_URL` on the console container, so it fell back to the image
  default `http://localhost:8000` — which inside that container is the console
  itself. Every `/api` call returned 502 and nobody could log in to a fresh OSS
  install. The nginx template also proxies through a variable without declaring a
  resolver, which fails for *any* hostname; both are fixed, and the release smoke
  test now exercises the console → API path a browser actually uses instead of
  only hitting the API directly.
- **Installer attempted impossible certificates**: hostnames under
  `*.googleusercontent.com` (and similar cloud-provider names) publish a CAA
  record that forbids Let's Encrypt from ever issuing for them. The installer now
  detects this before running certbot, explains that it is permanent rather than
  a DNS or firewall problem, and continues over plain HTTP at the given hostname
  instead of leaving a broken `https://` URL behind. The CAA check works on a
  stock cloud image (no `dig` required).
- **Installer wrote a mangled `.env`**: an unquoted heredoc executed the
  backticks in a comment, which both corrupted the comment and printed a stray
  `no configuration file provided: not found` error during install.

### Added

- **Install-time first user and signup lockdown**: the OSS installer offers to
  create the operator's account and disable public registration, so a freshly
  exposed instance is never reachable-and-open to whoever finds it first. Driven
  interactively or unattended via `PRELOOP_ADMIN_USERNAME` / `PRELOOP_ADMIN_EMAIL`
  / `PRELOOP_ADMIN_PASSWORD` (`PRELOOP_SKIP_ADMIN=1` opts out). The new
  `scripts/create_first_user.py` performs the same account setup as signup —
  owner role, default approval workflow — with the email pre-verified, since a
  fresh install has no SMTP to send a verification mail. The user is created
  *before* registration is closed, so a failure leaves signup open rather than
  locking the operator out.
- **Watch agent status stays fresh**: the watch fetched Agent Control state once
  per launch, so an agent that came back online still showed "plugin offline"
  indefinitely (`onAppear` does not re-fire across wrist raises). It now refreshes
  when the app becomes active, refreshes stale data on appear, polls while the
  agent list is on screen, and offers an explicit Refresh control with a
  last-updated line. A failed refresh keeps the last known agents instead of
  blanking the list.

## [0.11.0-rc.1] - 2026-07-13

- **Answer agent questions from the web console**: `ask_user` requests now render as questions in the Console approvals list and on the single-approval page — one button per offered option plus a free-text answer box when the agent allows it (Dismiss declines the question). Previously the web UI could only approve or decline them.

## [0.11.0-rc.0] - 2026-07-13

**Breaking / upgrade notes:** PostgreSQL **15 or newer is now required** — the
budget spend-bucket migration recreates a unique constraint with
`NULLS NOT DISTINCT` (PG 15+ syntax) so account-level buckets accumulate
instead of inserting one row per request. Deployments on PG 13/14 must upgrade
Postgres before running `alembic upgrade head` (the failed migration rolls
back cleanly, but the upgrade will not proceed). The stack has shipped
`pgvector/pgvector:pg16` since 0.9.x; this only affects external/managed
databases pinned to older majors. The same migration also deduplicates
existing spend rows (staging observed ~69k → ~4.5k) and requires no manual
action.

### Added

- **OSS installer upgrades in place**: re-running the install command now upgrades an existing instance instead of half-reconfiguring it. Previously a bare `curl … | sh` re-run reset a public instance's `PRELOOP_URL` back to `localhost` (wiping the configured origin and CORS), left the TLS proxy/certbot containers orphaned while compose managed only the plain stack, and kept applying a `docker-compose.override.yaml` that compose loads implicitly. The installer now loads the existing `.env` as the baseline (URL, SMTP, TLS state, secrets all preserved), announces the version change, dumps the database to `~/.preloop-oss/backups/` before migrations run, pulls images before recreating containers, and passes `--remove-orphans` so services dropped by a new version are cleaned up. Certificate issuance stays idempotent (an existing certificate is never re-requested, avoiding Let's Encrypt rate limits).
- **OSS installer: public URL, automatic HTTPS and SMTP setup**: `install-oss.sh` now asks for (or takes from the environment) the instance's public URL and SMTP credentials. A public `https://` URL provisions a Let's Encrypt certificate with certbot — an nginx proxy terminates TLS in front of the stack, HTTP is served first so ACME can complete, and a sidecar renews every 12 hours. Certificates are only requested for public DNS names (`localhost`, bare IPs and `.local` are skipped); `PRELOOP_TLS_STAGING=1`, `PRELOOP_SKIP_TLS=1` and `PRELOOP_SKIP_SMTP=1` cover rehearsals, external TLS termination and unattended installs. `PRELOOP_URL`/`ALLOWED_ORIGINS` and the `SMTP_*` variables are now actually passed to the API and worker containers (previously they were unreachable from compose, so self-hosted instances could not send approval emails at all).
- **Question-aware push notifications**: `ask_user` requests are now pushed as questions rather than approvals — the payload carries `is_question`, `question`, `question_options`, and `allow_free_text`, the title reads "Agent question", and the APNs category is set per option count (`QUESTION_2_OPTIONS` … `QUESTION_4_OPTIONS`, or `QUESTION_REQUEST` for free-text-only / more than four options, since iOS notification categories are static and cap at four actions). Mobile clients use this to offer one-tap option buttons and a dictated inline answer straight from the notification. Approval payloads are unchanged.
- **Flow orchestration on sync workers**: Optional `FLOW_EXECUTION_WORKER_ENABLED` runs `FlowExecutionOrchestrator` on a dedicated JetStream worker pool (`execute_flow` / `resume_flow_execution`) with DB claim/heartbeat leases, ack-after-claim, periodic stale-claim reclaim, SIGTERM drain/redispatch, and API-side recovery gated when the flag is on. Helm pool `flow-execution` and compose `flow-worker` service included.
- **Durable Agent Control command persistence**: Operator commands are stored before delivery, with ack/delivery scoped to the target managed agent, batched redelivery marks, and enum CHECK constraints for command status / cost provenance markers.
- **Per-agent native-tool approval workflow**: Operators can pin an approval workflow on a managed agent from the Console agent detail view (Tools & Governance → Native tool approvals). The pin is stored in subject governance as `approval_workflow_id` and takes precedence over the account default when `POST /api/v1/agents/permission-check` resolves a workflow. Governance updates reject workflow IDs that are invalid or not in the account.
- **Default approval-workflow backfill**: The API startup repair pass now also seeds the account-default workflow (owner as approver) for active accounts that have none, covering signup-seed background tasks lost to restarts or transient failures.
- **Interactive approvals opt-in**: Discover-driven agent onboarding prompts for native tool-approval hooks on supported agents (default yes), matching `preloop agents onboard --approvals`. README documents the interactive path.
- **`ask_user` built-in tool**: Agents can ask the operator a question with multiple-choice `options` and/or a free-text answer and get the answer back, routed through the same approval workflow, notification, and audit pipeline as approvals. The question rides in the request's `tool_args` (surfaced as `is_question`/`question`/`question_options`/`allow_free_text`); the operator's reply is submitted via the existing decision endpoints, which now accept `selected_option`/`answer_text` (precedence `answer_text` > `selected_option` > `comment`). iOS and Android render options as buttons plus an answer field.
- **Deterministic default model pricing**: A vendored litellm price snapshot (`services/data/model_prices.json`, regenerated with `scripts/update_model_prices.py`) is loaded at startup so default per-model cost estimates are fixed per release instead of depending on the installed litellm version.
- **Multi-currency model price overrides**: Account model price overrides accept a `currency` and `fx_rate_to_usd`; non-USD overrides are converted to USD for all stored costs, preserving the original currency and unconverted prices (`original_currency`/`original_prices`) for display and audit.
- **Historical usage repricing**: A repricing service recomputes `ApiUsage.estimated_cost` from each row's stored token counts using the current price catalog and account overrides — filling rows recorded unpriced and applying a new/edited override retroactively (analytics-only; budget-spend buckets are not rewritten, and `subscription`-priced $0 rows are skipped).
- **Finer usage accounting**: `ApiUsage` gained `cache_read_tokens`, `cache_creation_tokens`, `reasoning_tokens`, `currency`, `cost_source`, `usage_source`, and `is_retry` columns for more accurate cost/token attribution, with streaming token-accuracy coverage.
- **Provider billing reconciliation (data model)**: `ProviderBillingConnection`/`ProviderBillingSnapshot` tables store a per-account link to a provider's billing/usage API and persist fetched actuals so estimated `ApiUsage` spend can be reconciled against what the provider actually billed. The tables ship in the OSS models package; the fetchers and endpoints live in the Enterprise billing plugin.
- **`preloop agents discover --json`**: The discover command's documented `--json` flag is now registered, emitting the discovered agents as JSON for scripting.

### Changed

- **Gateway summary opt-in for light cards**: Console Overview/Agents pass
  `include_breakdown=false` on `GET /api/v1/account/gateway-usage/summary` for
  faster first paint. The API default remains `true` so external consumers keep
  the historical full-breakdown response when the query param is omitted.
- **Default workflow owner resolution**: Seeding the account-default approval workflow prefers `Account.primary_user_id` over the oldest user in the account.
- **Live gateway validation throttling**: Upstream HTTP 429 during live validation is treated as proof the gateway credential and wiring work; onboarding no longer rolls back gateway config for throttled probes (hard `failed` still does).
- **CLI approvals list**: `preloop approvals list` table output now shows type, mode, default flag, approver summary, and timeout instead of the outdated tool-pattern / auto-approve / active columns.

### Fixed

- **Sync workers crash-looped when the dedicated flow pool was enabled**: the `tasks` JetStream stream uses WORKQUEUE retention, where consumer subject filters must not overlap — but the default worker subscribed to the `preloop.sync.tasks.*` wildcard while the new flow-execution pool filtered `execute_flow` / `resume_flow_execution`, so NATS rejected every flow-worker subscription (`filtered consumer not unique on workqueue stream`), the worker ended up with no subscriptions, and the container exited 0 into a restart loop (caught by the 0.11.0-rc.0 release smoke test). Worker pools now partition the stream: `preloop-sync worker --exclude-tasks <names>` enumerates the remaining subjects instead of using the wildcard (compose and the Helm default pool both set it), the worker refuses to start with zero subscriptions instead of exiting silently, and on upgrade it deletes the stale durable wildcard consumer that would otherwise keep blocking the filtered ones.
- **Agent Control WebSocket rejected durable credentials (endless 403 reconnect loop)**: managed-agent credentials are minted without a runtime-session binding, but both API-key auth layers hard-required a live bound session — every runtime plugin (OpenClaw, Hermes) enrolled after sessions became lazy was rejected on connect and the Console/mobile showed the agents offline forever. Runtime bearer auth now resolves — and reopens if ended — the agent's identity session (`allow_stale_runtime_session` on the shared API-key validator), so control connections survive re-onboarding, operator "end session", and session expiry.
- **Native-tool permission checks 500ed on the per-agent workflow pin**: the pin lookup bound the JSON path as `VARCHAR` (`json #>> character varying` has no operator), so `POST /api/v1/agents/permission-check` failed for every account and the client hook fail-closed denied all native tool calls. Rewritten with `json_extract_path_text` and covered by a real-database regression test (the previous tests mocked the DB and never executed the SQL).
- **`preloop agents onboard --yes` silently skipped native-tool approvals**: `-y` now accepts the approvals prompt's default (Yes) for supported agents (Claude Code, Codex CLI, Cursor) instead of onboarding without the hook.
- **Gateway cost summary on zero traffic**: Aggregations use `one_or_none()` with zero defaults so empty windows no longer 500 the cost summary / accounting health APIs.
- **Repricing commit batching**: Historical usage repricing commits in page-sized batches instead of once per row, avoiding partial multi-commit windows on crash.
- **Tracker credential backfill isolation**: Each tracker migrates in its own DB session so a single failure cannot poison later candidates.
- **Execution timeframe usage counts**: The fallback count path filters to `model_gateway` rows only.
- **Gemini gateway budget enforcement**: The Gemini-compatible gateway endpoints now inject the budget enforcer, so account/flow budget policies apply to Gemini traffic instead of being bypassable via that endpoint.
- **Streaming usage on client disconnect**: The Anthropic, chat-completions, and responses streaming paths now record a best-effort usage row when the client disconnects mid-stream (`GeneratorExit`), so already-consumed upstream tokens are still accounted and budgets don't drift.

### Security

- **Removed unauthenticated tracker debug endpoint**: `POST /api/v1/trackers/debug` echoed raw request bodies (including credentials) to the response and stdout.
- **Agent Control payloads sanitized**: Inbound agent event payloads are redacted and truncated before event-bus emit and activity persist.
- **OAuth refresh errors no longer store provider bodies**: `last_refresh_error` persists a status/code summary only; raw provider response bodies stay out of the DB.
- **Refresh tokens rejected as access tokens**: The refresh-token guard in the auth dependencies read a dict field that is never a dict (`decode_token` returns a model), so a 7-day refresh token was accepted anywhere an access token was expected. It now reads the flag correctly on both the REST and WebSocket/gateway paths.
- **MCP firewall & approval gate fail closed**: An exception during central policy evaluation or the approval check previously fell through to executing the tool. Both now block on error, matching the documented per-rule fail-closed posture.
- **Numeric access-rule bypass fixed**: A numeric rule such as `args.amount > 300` could be defeated by sending the value as a string; ordering comparisons now coerce numeric-looking operands.
- **Approval double-decide race & stale-approval expiry**: `approve`/`decline` now re-check, under the row lock, that a request is still pending and not past its deadline — preventing a resolved request from being flipped and an expired request from being approved via its token.
- **MCP-server OAuth authorize no longer exposes a reusable token**: The browser authorize redirect now uses a short-lived, server-scoped token minted by `POST /api/v1/mcp-servers/{id}/oauth/authorize-token` instead of the reusable access token in the URL (which could land in history, logs, and Referer).
- **Tracker credentials encrypted at rest**: Issue-tracker API keys and Jira webhook secrets are now stored via the Secret Service (`credentials_secret_id`/`webhook_secret_id` → `SecretReference`) instead of plaintext columns; a startup backfill migrates existing rows.
- **CLI credential files tightened to 0600**: Managed agent config files embedding the runtime bearer token, and the CLI token file, are no longer written world-readable.
- **Console XSS hardening**: Issue descriptions and the embedding-viewer tooltip (external tracker content) are now sanitized/escaped before rendering.
- **Removed a debug endpoint** that returned plaintext API keys for an arbitrary username with no scoping.

## [0.10.0] - 2026-07-10

### Overview

Version 0.10.0 evolves Preloop from an approval-and-gateway layer into a full **AI agent control plane**. It rolls up everything shipped in 0.10.0-rc.0 and 0.10.0-rc.1; the highlights across the release cycle:

- **Agent Control.** Talk to your live agents. A durable WebSocket control channel (`WS /api/v1/agents/control/ws`), operator command/prompt/voice endpoints, web console Talk composer with browser-native and server STT/TTS, and mobile/watch voice scaffolds turn managed agents into contactable, audited teammates. New standalone runtime plugins — `@preloop-ai/openclaw-plugin` (npm) and `preloop-hermes-plugin` (PyPI) — keep OpenClaw and Hermes connected from inside the agent process.
- **Native agent tool approvals.** Approval governance now reaches beyond MCP tools: `POST /api/v1/agents/permission-check` plus `preloop agents onboard --approvals` route Claude Code `Bash`/`Edit`, Codex CLI, and Cursor native tool calls to your phone, watch, or Slack before they run — with the requesting agent's identity on every approval card.
- **Cost analytics and session optimization.** A dedicated Console **Cost** area with Agents/Tools/Sessions/Users drill-downs and budget-health alerts in the open-source core; runtime session replay with a per-request timeline; and (Preloop Cloud / Preloop Enterprise) evidence-grounded session optimization with one-click applied actions, replay-measured savings, AI session titles, per-user budgets, and budget notification recipients.
- **A leaner context for every agent.** MCP tool output filters strip wasteful fields on the proxy hot path, gateway context optimization deduplicates repeated prompt prefixes and caps tool results before upstream dispatch, and per-tool usage stats expose which tool schemas are burning tokens.
- **Simpler ways in.** The landing page and README now offer two clear paths — Preloop Cloud or the self-hosted open-source stack — with a tabbed install widget, an installer that asks which instance to connect to (`PRELOOP_URL` supported throughout), a new self-hosting installation guide, and Antigravity and Devin onboarding adapters alongside the existing agents.
- **A release you can trust.** The OSS install crash loop from issue #53 (a NATS healthcheck that lame-ducked the server every 10 seconds) is fixed, and every release is now gated by an automated smoke test that boots the release compose stack, signs up a user, and fails on any restart loop before anything is published. CLI update notifications also work for the first time.

**Upgrade notes:** run `alembic upgrade head` (the approval-workflow name-uniqueness migration deduplicates existing rows automatically); review the raised `DATABASE_POOL_SIZE`/`DATABASE_MAX_OVERFLOW` defaults (20/40) if your PostgreSQL `max_connections` is small; `MODEL_GATEWAY_MAX_PREVIEW_CHARS` now defaults to 32768; and `PRELOOP_SERVICE_ROLE` (`all`/`api`/`gateway`) lets you split API and gateway deployments — the default remains combined.

## [0.10.0-rc.1] - 2026-07-10

### Added

- **CLI installer instance selection**: `install-cli.sh` now explains that the CLI connects to a control plane (Preloop Cloud at `https://preloop.ai` by default, or a self-hosted instance), honors a pre-set `PRELOOP_URL`, and interactively prompts for the instance URL before sign-in. Login, signup, and agent onboarding launched by the installer all target the chosen instance.
- **Landing page self-host path**: The hero install widget is now tabbed — "Install the CLI" (default) and "Install the full stack" (the OSS Docker Compose one-liner) — with the caption swapping per tab. The get-started card stays focused on agent onboarding: CLI-only, and on non-preloop.ai hosts its snippet targets the current instance via `PRELOOP_URL=<origin>`.
- **CLI identification**: The CLI now sends `User-Agent: preloop-cli/<version> (<os>; <arch>)` and `X-Client-Version` on requests to Preloop servers via `SetClientIdentityHeaders`, covering the API client, MCP client, auth token exchange, agent permission-check hooks, and version-check pings. Enables adoption metrics and better support diagnostics; no data beyond version and platform is transmitted.
- **CLI activity analytics**: When `INSTALLER_AUDIT_ACCOUNT_ID` is configured (hosted instances), daily CLI update-check pings are recorded as `cli_activity` audit events, and `GET /api/v1/admin/installer-downloads/stats` now reports active CLIs (24h/window), total check-ins, last-seen, and top CLI versions.
- **Updated default RBAC roles**: System roles now cover agents, runtime sessions, policies, approvals, cost/budgets, AI models, and audit. `GET /api/v1/auth/users/me` returns the caller's permission allow-list when RBAC is active; the Console hides inaccessible nav items and shows a permission-denied empty state instead of blank pages.
- **Free-tier hosted-model cap**: Card-free accounts with no subscription are subject to a calendar-month hard cap on built-in hosted model spend (`BILLING_FREE_HOSTED_MODEL_HARD_CAP_USD`, default `$1`) when entitlement enforcement is on, with a clear BYOK/upgrade denial message.
- **In-product upgrade UX**: Console `fetchWithAuth` surfaces HTTP 402 `upgrade_required` responses in an upgrade modal (feature-aware copy + checkout CTA). Shared `startCheckout` helper and Sessions title upsell hint support the card-free signup → upgrade-in-product flow when billing is present.

### Changed

- **Edition naming**: User-facing copy now consistently uses **Preloop** (the open-source edition), **Preloop Cloud** (the hosted service at preloop.ai; Teams is a Preloop Cloud plan), and **Preloop Enterprise** (the self-hosted commercial edition) across the README, architecture docs, landing/pricing pages, and the documentation guide.
- **README quickstart**: Restructured around the two-part model — control plane (Preloop Cloud or self-hosted OSS) plus CLI — with explicit Cloud and self-host paths, including how to point the CLI at your own instance (`preloop login --url` / `PRELOOP_URL`).
- **OSS installer next steps**: `install-oss.sh` now prints how to create the first user, install the CLI, connect it to the local instance, and onboard agents.
- **RBAC permission vocabulary**: Endpoint checks and seeded roles now share one `verb_resource` vocabulary (`create_projects`, `view_cost`, `decide_approvals`, …). Re-run `python scripts/init_system_roles.py` after upgrade to reconcile existing deployments.
- **Console Audit navigation**: Sessions and Approvals nest under an **Audit** sidebar section (All events / Sessions / Approvals). Cost stays top-level. The Audit section appears when any child is allowed for the user/edition; All events still requires the `audit_logs` feature flag.
- **Card-free signup path**: Landing, pricing, register, and header CTAs no longer force Stripe checkout at signup. New accounts register first; Teams upgrades happen in-product (logged-in pricing checkout or the upgrade modal).

### Fixed

- **CLI update notifications**: `GET /api/v1/version` now returns the `latest_version`/`min_version`/`download_url` keys the CLI update check parses. The CLI compared against a field the server never sent, so update prompts never fired.
- **Replay usage isolation**: `get_gateway_usage_for_execution` now applies the same `exclude_replay_usage_condition()` filter as the other gateway aggregations.
- **Permission decorator fail-closed**: `require_permission` now returns HTTP 500 when `current_user` or `db` is missing from the endpoint kwargs instead of silently skipping the RBAC check.
- **Code quality hardening**: Removed the unused `push_notifications.py` stub; tightened `retry_async` exhaustion handling; cleaned schema `__all__` / `model_config` merge; and fixed related dead assigns and string-concat style in policy generation and tracker helpers.

## [0.10.0-rc.0] - 2026-07-07

### Added

- **Native agent tool approvals**: Onboarded agents can route built-in tool calls (e.g. Claude Code `Bash`/`Edit`, Codex CLI, Cursor) through Preloop human approvals via `POST /api/v1/agents/permission-check`, authenticated with the agent's managed-runtime credential. The endpoint reuses the existing approval pipeline (create → notify mobile/watch → wait → allow/deny) and records `managed_agent_id`, `runtime_session_id`, and `managed_agent_name` on each request so operator surfaces show which agent is asking.
- **CLI approval hooks**: `preloop agents onboard --approvals` installs local permission hooks for Claude Code (PreToolUse), Codex CLI, and Cursor that call the permission-check API before mutating native tools. OpenClaw and Hermes runtime plugins ship matching tool-approval adapters with tests.
- **MCP tool output filters**: Account-scoped rules strip named top-level fields from MCP tool JSON results on the proxy hot path before they reach the calling agent, trimming wasted context tokens. Core model, CRUD, and proxy application live in OSS; Enterprise billing exposes `/api/v1/billing/cost/output-filters` CRUD and the Console tools editor includes a filter dialog.
- **Budget notification recipients**: Budget policies accept optional `notification_user_ids` and `notification_team_ids` so threshold alerts can target specific users and teams instead of only the policy owner.
- **Tool usage stats**: `GET /api/v1/tools/stats` aggregates per-tool call counts, schema-injection token estimates, and spend attribution across managed agents for the Console tools view.
- **Agent Control backend**: WebSocket control channel (`WS /api/v1/agents/control/ws`), operator command/prompt/voice-transcript endpoints, runtime adapter scaffolding, and mobile/web Talk UI foundations for audited operator messages to managed agents.
- **Audio endpoints**: `POST /api/v1/audio/transcriptions` (speech-to-text) and `POST /api/v1/audio/speech` (text-to-speech) backed by speech-capable `AIModel` rows, used as the server fallback for web/mobile Talk surfaces.
- **Manual tracker sync**: `POST /api/v1/trackers/{tracker_id}/sync` triggers an on-demand tracker scan without waiting for the scheduler.
- **Cost analytics (OSS)**: Dedicated Console Cost view with spend overview, grouped usage drill-downs, and budget-health alerts backed by `/api/v1/cost/*` endpoints. Enterprise billing plugin owns budget policy CRUD and enforcement.
- **Runtime session observer**: Shared session replay, timeline/chat views, gateway event inspection, and opt-in session summaries in the Console.
- **Runtime session request timeline**: `GET /account/runtime-sessions/{id}/requests` reads per-request `ApiUsage` rows (tokens, cost, status, tool schema attribution) to power a unified replay with turn/delta deduplication, sortable chat, cache-token visibility, and inline operator activity turns.
- **Runtime session titles**: Session list scheduling for background LLM-generated titles via the plugin service registry, with Enterprise billing providing the generator and a configurable daily spend cap (`billing_session_title_daily_cap_usd`).
- **Session optimization actions**: Core schemas, CRUD, and gateway averages for applied optimization actions; Enterprise billing exposes apply/list endpoints for scope_tools, set_budget, enable_compression, and cap_tool_results with measured outcomes.
- **Gateway context optimization**: Subject-scoped dedupe, noise stripping, and tool-result caps on the gateway hot path before upstream dispatch.
- **Standalone Agent Control runtime plugins**: New open-source runtime plugins under `runtime-plugins/` — `@preloop-ai/openclaw-plugin` (npm) and `preloop-hermes-plugin` (PyPI) — keep the Agent Control WebSocket connected from inside the agent process, advertise capabilities and presence, deliver operator/voice messages into the active session, and gate native tool calls through Preloop approvals (fail-closed by default). `PUBLISHING.md` documents lockstep versioning and marketplace submission.
- **CLI runtime installers**: `preloop agents install-plugin <agent>` delegates runtime-plugin installation to the agent's own marketplace installer, and `preloop agents install-runtime <hermes|openclaw>` installs the runtime locally and onboards it through Preloop in one step. `preloop agents validate --live` runs a live gateway probe on demand.
- **CLI agent adapters**: Antigravity (Google Gemini MCP tree) and Devin (Cognition) MCP-only onboarding adapters alongside existing managed runtimes.
- **Release compose migrate job**: `docker-compose.release.yaml` now runs schema migrations in a dedicated one-shot `migrate` service (`init_db.py --force`) that app services wait on, instead of migrating inside the API container's start script.
- **Helm health monitor**: Optional in-cluster health-monitor deployment (`healthMonitor.*`, enabled by default) polls `/api/v1/health` and logs alert lines after consecutive failures. New `computeBackend` values (KubeVirt/AWS/GCP) and CNPG lifecycle tuning values were added alongside it.
- **Automated release verification**: `scripts/release_smoke_test.sh` boots the release compose file with the tagged images, checks API/gateway/console health, exercises first-user sign-up and login, and fails on any container restart loop. The release workflow runs it as a `verify-oss-install` gate before the GitHub release and PyPI publish are created.
- **Deploy wizard**: Expanded console deploy wizard for guided agent onboarding.
- **Test coverage expansion**: Substantial backend endpoint, service, integration (gateway e2e), and frontend component test suites across the OSS core and Enterprise plugins.

### Changed

- **Approvals and session console UX**: Approval lists and detail views show managed-agent identity; budget policy editor adds recipient pickers and richer health cards; session replay, optimization panel, and agent detail views were refreshed for clearer operator workflows.
- **Enterprise cost features**: Moved model price override CRUD and runtime-session optimization recommendations into the billing plugin (`/api/v1/billing/cost/*`) with `model_price_overrides` and `session_optimization` feature flags gating the shared frontend.
- **Service role deployment modes**: API startup and route registration now respect `PRELOOP_SERVICE_ROLE` so API-only, gateway-only, and combined trial deployments can run the right surface area.
- **Release changelog generation**: AI-authored changelog drafting is now opt-in via `--generate-changelog-ai`, keeping deterministic release prep from depending on a local AI CLI.
- **README**: Restructured hero, quick-start, and capability messaging for the control-plane positioning.
- **Gateway runtime attribution**: Plugin-agent gateway traffic now attributes to the principal's latest open per-run session when available, improving per-run ROI for Hermes, OpenClaw, and similar runtimes without changing custom-agent `X-Preloop-Session-Id` behavior.
- **Gateway usage accounting**: Preserves prompt-cache token breakdown (`cached_tokens`, `cache_read_input_tokens`) for cache-aware cost estimates and session replay UI.
- **Database pool defaults**: `DATABASE_POOL_SIZE` default raised from 5 to 20 and `DATABASE_MAX_OVERFLOW` from 10 to 40 (up to 60 connections per worker). Deployments with many workers or a small PostgreSQL `max_connections` should set these explicitly.
- **Gateway preview size**: `MODEL_GATEWAY_MAX_PREVIEW_CHARS` default raised from 4096 to 32768 so session replay and optimization analysis see fuller conversation previews (increases stored payload size).
- **Approval workflow names**: Workflow names are now unique per account. The migration renames pre-existing duplicates in place (the oldest keeps its name; later duplicates get a short-id suffix) before creating the unique index.

### Fixed

- **OSS install NATS crash loop** ([#53](https://github.com/preloop/preloop/issues/53)): The release compose file's NATS healthcheck ran `nats-server --signal ldm`, which sent the lame-duck shutdown signal (SIGUSR2) to the server on every probe — gracefully stopping NATS every 10 seconds and leaving the stack in a restart loop after `curl … /install/oss | sh`. The healthcheck now probes the NATS monitoring endpoint (`wget --spider http://127.0.0.1:8222/healthz`) instead of signalling the process.
- **CNPG redeploy hangs**: Helm upgrades of multi-instance CloudNativePG clusters now use `switchover` for primary updates and only enable the PodDisruptionBudget when `instances > 1`, fixing redeploys that hung waiting on a primary restart.
- **OSS install failure reporting**: The OSS installer now exits non-zero when `docker compose up` fails and prints the log-inspection command instead of reporting success.
- **Gateway governance lookup performance**: Short-lived negative cache skips per-request account DB fetches when subject governance is unconfigured.

## [0.9.3] - 2026-05-19

### Fixed

- **List users N+1 query performance**: The `GET /api/v1/users` endpoint now batch-loads roles, team memberships, team roles, and teams with 4 strategic queries instead of per-user queries, eliminating N+1 overhead for user listings with team memberships.
- **Managed agent onboarding compatibility**: OpenClaw onboarding now writes and validates the `streamable-http` MCP transport expected by newer OpenClaw releases, and Hermes onboarding resolves provider-specific API key environment variables such as `DEEPSEEK_API_KEY` before falling back to generic OpenAI-style keys.
- **Gateway tool calls for agent execution**: OpenAI-compatible chat completions now preserve tool calls in both streaming and non-streaming responses, preventing OpenCode and other tool-capable clients from receiving `finish_reason="tool_calls"` without the tool-call payload they need to continue.
- **Gateway runtime-session stability**: Runtime-session activity touches are throttled and handled best-effort after gateway usage is recorded, reducing hot-row contention and preventing statement timeouts from failing otherwise-successful model requests.
- **Database connection cleanup**: Restored SQLAlchemy's default pool reset behavior so timed-out or rolled-back transactions are cleaned up before pooled PostgreSQL connections are reused.
- **OpenCode execution logging**: Fixed the generated OpenCode JSON log filter so newline splitting is escaped correctly inside the generated JavaScript, keeping the filter alive long enough for success sentinel detection.
- **Dynamic MCP tool wrappers**: Generated FastMCP wrapper signatures now keep required parameters before optional parameters, avoiding invalid Python function signatures for tools with mixed required and optional inputs.
- **GitLab review environments**: Review-app hostnames and Helm release names now use `CI_COMMIT_REF_SLUG`, keeping branch names with slashes or other DNS-unsafe characters from producing invalid deployment names.

### Security

- **SECRET_KEY hardening in tokens module**: `utils/tokens.py` now imports `SECRET_KEY` from `preloop.config.settings` (matching the `jwt.py` pattern) instead of using `os.getenv` with a hardcoded development fallback. This ensures email verification, password reset, and onboarding tokens are signed with a properly validated secret key in production.
- **Production SECRET_KEY validation**: Production configuration now rejects the development fallback secret instead of silently accepting it, and JWT helper paths use explicit `JWTError` handling with logging instead of broad exception swallowing.

## [0.9.2] - 2026-05-09

### Changed

- **Flow execution listings**: Lightened flow execution list responses to improve performance and reduce payload size for console views that do not need full execution detail.
- **Codex gateway routing**: Routed Codex-backed gateway traffic through the service endpoint so managed Codex model calls use the intended backend path.

### Fixed

- **MCP and gateway hardening**: Hardened production MCP and model-gateway paths for more reliable request handling and safer control-plane behavior.
- **Budget enforcement reliability**: Addressed security and reliability issues in budget CRUD paths, improving guardrail consistency for gateway budget checks.
- **Realtime events**: Improved NATS realtime event handling reliability.
- **CLI parsing**: Fixed CLI parsing edge cases that could break automation or managed-agent workflows.
- **OpenCode onboarding**: Captured OpenCode JSON output for sentinel detection so onboarding and validation can identify completion markers reliably.
- **OpenCode execution logs**: Switched the OpenCode JSON output filter to Node.js so flow execution sentinel detection works in the OpenCode container image without requiring Python.
- **Database pool cleanup**: Hardened SQLAlchemy pool/session cleanup so closed SSL sockets are invalidated quietly instead of surfacing noisy pool reset errors.
- **MCP client cleanup**: Reworked external MCP client pooling to avoid keeping streamable HTTP async generators open across request tasks, preventing cancel-scope cleanup errors.
- **Test stability**: Switched date-sensitive tests to relative dates to avoid failures when 30-day window filters move over time.

## [0.9.1] - 2026-04-30

### Fixed
- **CLI**: Registered the missing `--no-onboard-prompt` flag in `preloop agents discover` to prevent `unknown flag` errors during headless installation.
- **Testing**: Fixed a session filtering issue in `test_account_agent_detail_endpoint_returns_one_agent` that caused test assertions to fail.
- **Frontend**: Added explicit `uuid` dependency to resolve `package.json` resolutions.
## [0.9.0] - 2026-04-30

### Overview
Version 0.9.0 introduces major enhancements to Preloop's agent control plane. The most significant additions include the **AI model gateway**, robust support for **onboarding existing agents** (such as OpenClaw, Codex CLI, Hermes, OpenCode, Claude Code, and Gemini CLI), and comprehensive **cost tracking and budget governance**. These features allow organizations to securely route, monitor, and enforce policies on their AI traffic across diverse agent ecosystems.

### Added (since 0.9.0-rc.3)
- **API Key Details View**: Added a dedicated API key details view to manage subject-scoped governance.
- **Budget Controls**: Modernized the budget governance dashboard with clear spend alignment metrics.

### Fixed (since 0.9.0-rc.3)
- **Auth Session Refactoring**: Refactored authentication API routes to strictly use FastAPI dependency injection (`Depends(get_db_session)`), replacing legacy session iterators.
- **DynamicFastMCP Security**: Resolved an authorization bypass vulnerability for proxied MCP tool calls by enforcing strict internal re-entry checks.
- **Dashboard Stability**: Fixed budget spend alignment, gateway usage principal filtering, and applied proper time window filters to active agents and sessions.
- **UI Polish**: Persisted dismissed flow executions and prevented the budget dialog from unexpectedly closing upon selection changes.
- **Test Suite**: Resolved failing frontend UI tests for DashboardView, ToolsView, and RuntimeSessionsView.

## [0.9.0-rc.3] - 2026-04-21

### Changed

- **CLI Live Validation Now Runs By Default**: `preloop agents onboard` (and the discover-driven onboarding prompt) now runs an end-to-end live validation through the Preloop model gateway whenever the agent kind supports it (currently OpenClaw and Codex CLI). Previously `--live-validate` was opt-in *and* the interactive "Run live validation now?" prompt was suppressed for `--yes` / `--force` / `--all` / `PRELOOP_CONFIRM` and the entire discover-driven path, so any scripted re-onboard left supported agents stuck on **"Live check not run"** in the UI. The flag now defaults to `true` and a new `--skip-live-validate` flag (also exposed on `agents discover`) is the supported opt-out for automation that should never make a real model gateway request after onboarding. Live validation no longer depends on `SkipConfirmation` / `AutoApprove`, so `--all` batch onboards and discover-driven onboards now validate by default.
- **CLI Live Validation Now Covers Every Managed Agent Kind**: `preloop agents onboard` now ships an end-to-end live-validate probe for every kind of agent the CLI knows how to onboard, not just OpenClaw and Codex CLI. New runners send a real, account-bound model request through the Preloop gateway for **Hermes** (chat-completions via `/openai/v1/chat/completions`), **OpenCode** (chat-completions, with `preloop/<alias>` normalised back to the canonical model alias), **Claude Code** (Anthropic `/anthropic/v1/messages`, with token + alias resolved from either the new `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` env vars or the legacy `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_DEFAULT_*_MODEL` variants), and **Gemini CLI** (`/gemini/v1beta/models/<model>:generateContent`, with the qualified `google/<name>` alias recorded for the audit trail). This eliminates the misleading **"Live check not run / unsupported"** badges users were seeing for every kind except OpenClaw and Codex CLI after onboarding. The shared `runGatewayLiveValidation` helper unifies the per-agent boilerplate (base URL resolution, agent detail fetch, validation-token probe, gateway-usage search wait, canonical result map) so future kinds only need to declare their gateway endpoint and payload shape.
- **CLI Live Validation Runs in Parallel After Onboarding**: When onboarding multiple agents in one invocation (`preloop agents onboard --all`, the implicit "no args, multiple candidates" path, and the discover-driven onboarding prompt), live validation is now deferred to a single post-onboarding parallel phase instead of running serially after each agent. Onboarding itself stays strictly sequential — so state-mutating steps (config rewrites, backups, durable-credential creation) remain deterministic — but the live-validate wall clock collapses from O(N) to roughly the slowest single check. A clear summary is printed per agent (`✓ Codex CLI: live validation passed (450ms)` / `✗ OpenCode: live validation failed (210ms): ...`) and each outcome is persisted back to the corresponding managed enrollment so the UI surfaces the new status immediately. The interim "Live validation: pending" line in the per-agent onboard output communicates that the real check is in flight.

### Added

- **Audit Timeline — Full Approval Story**: The audit view now tells the complete lifecycle story for every approval-gated tool call in a single, expandable group. New audit event types `approval_notification_sent` and `approval_tool_executed` are persisted to `audit_log` and chained into the timeline via `correlation_id` / `approval_id`. Each notification fan-out records the channel (email, mobile push, webhook), the resolved recipient `user_ids`, and per-channel `sent_count` / `failed_count` / `skipped_count` (with a dedicated `no_devices` status when there are no registered mobile devices). Human approve/decline events now record the approver and reason. Post-approval tool executions in the async-poll path log status, duration, a result preview, and any error — and the group's overall outcome is promoted to that final execution status (e.g. `executed` / `failed`) so the timeline row reflects what actually happened, not just that an approval was requested.
- **Audit Timeline — Live Updates**: The audit page now subscribes to the per-account websocket topic and refreshes in real time as new entries land. A small "LIVE" pill in the header pulses on every incoming `audit_event` so users see immediate feedback as approvers act on requests, notifications fan out across channels, and tools execute. Refreshes are debounced (400 ms) so a burst of related events (notification fan-out + decision + execution) results in a single refetch, and live-refresh is suppressed when the user has paged back through history so the view doesn't shift under them.

- **Marketing & Positioning**: Positioned Preloop as an open-source AI agent control plane, added a native installation `curl | sh` command widget in the hero section, and added JSON-LD schemas for improved SEO.
- **CLI Onboarding Automation**: Enhanced `preloop agents onboard` and `preloop agents offboard` to support robust non-interactive automation via new `-y`, `--yes`, `-f`, `--force` flags and the `PRELOOP_CONFIRM` environment variable.
- **CLI Batch Operations**: The agent `onboard` and `offboard` CLI commands now support discovering and iterating through all matching agents when no arguments are provided. A new `--all` flag allows grouped confirmation prompts.

### Fixed

- **Claude Code OAuth Onboarding Regression**: Claude Code installs authenticated with Claude Code's native OAuth/subscription credentials are no longer rewritten to send model traffic through Preloop's generic Anthropic Messages gateway. Anthropic's public `/v1/messages` API explicitly rejects those OAuth tokens for third-party gateway use (`OAuth authentication is currently not supported` when sent as a bearer token, and `invalid x-api-key` when sent as an API key), so treating them like normal `sk-ant-api...` API keys broke Claude Code after onboarding with HTTP 401s. The CLI now only enables Claude Code model-gateway routing when it finds a real Anthropic API key (`sk-ant-api...`). OAuth-backed Claude Code still onboards managed MCP/tool traffic through Preloop, while model traffic remains on Claude Code's native direct OAuth path.
- **CLI Live Validation Prerequisite Skips**: Live validation now skips cleanly when an agent's managed model gateway is not configured (missing provider/base URL/token prerequisites) instead of attempting a request that can only fail. The parallel summary prints the skip reason, and the persisted validation result records `live_validation_status="not_run"` plus `live_validation_skip_reason`.
- **Hermes Onboarding Classification for Older CLI Records**: The account agents backend now recognizes Hermes' managed gateway config shape directly (`model.provider=custom`, `model.base_url` containing `/openai/v1`, durable key, and model alias) instead of relying solely on newer CLI validation flags. This keeps Hermes agents written by older CLI binaries from appearing incomplete when their local config and live check are already valid.
- **Authentication Flows**: Gracefully handle missing MCP servers during agent onboarding to prevent API 400 errors, and resolved an OAuth consent 401 and redirect flow loop.
- **Install Scripts**: Updated the CLI installation scripts with default `Y/n` prompt behavior and ensured proper standard input redirection for deeply nested interactive scripts.
- **OpenAI Gateway / Codex OAuth Models**: Routed Codex OAuth-backed models through the Codex backend on `/openai/v1/chat/completions` (both streaming and non-streaming). Previously the chat-completions paths only worked for the (non-streaming) responses-API endpoint, and any OpenAI-compatible client (e.g. Hermes via `provider: custom`) bound to a Codex OAuth model failed with `HTTP 400: Model credentials are not configured`. Codex Responses-API payloads are now transcoded into chat-completion shape (and faked-streamed as SSE chunks) so external clients receive the assistant text and tool calls correctly.
- **Proxied MCP Tool Access**: Fixed `Access denied: Tool '<name>' is not available` for every proxied MCP tool that has an access rule (e.g. `require_approval`). After the first call resolved the user-facing tool name and policy, FastMCP's dispatcher re-entered our `call_tool` override with the internal `account_<id>_<tool>` name, which `list_tools` strips out of the user-visible catalog. The override now short-circuits straight to the FastMCP base implementation on internal-name re-entry, so approvals and policy checks fire correctly and the tool actually runs against the upstream MCP server.
- **Hermes Onboarding Status**: Hermes agents that finish CLI onboarding successfully are now reported as `fully_onboarded` instead of `mcp_proxy_only`. The backend's onboarding flag derivation only matched the bespoke nested config shapes used by Codex, OpenCode, Claude, and Gemini; Hermes' `model.{provider,base_url,api_key,default}` layout slipped through. The detector now trusts the canonical `gateway_provider_ok` + `gateway_base_url_ok` validation flags emitted by every CLI adapter, so future agents are recognised automatically.
- **Live Validation Status Wording**: Replaced the misleading "Live check pending" badge for agents that were never run with `--live-validate` (a manually-triggered, opt-in step) with a neutral "Live check not run" indicator on both the agents list and the agent detail view.
- **Silent Approval Bypass**: Fixed a critical issue where a `require_approval` access rule with no `approval_workflow_id` (and no workflow on the tool config) caused the policy evaluator to return `(require_approval, None)` and the dynamic MCP wrapper to silently auto-approve the call. Calls that the user explicitly gated on approval would run without a workflow being created, no approval audit event, and no UI prompt — and the agent would then claim success even though no human ever approved. The policy evaluator now falls back to the account's default approval workflow whenever a `require_approval` rule does not pin a specific workflow, and the FastMCP override fails closed if no workflow can be resolved at all instead of silently allowing the tool through.
- **Default Approval Workflow Initialization**: Fixed two related bugs that left newly-created accounts with an unusable default workflow. (1) The seeded `Default Approval Workflow` was created with `approval_type="manual"` — a legacy synonym the dialog dropdown can no longer render — so the *Type* field appeared blank when the account owner opened the workflow editor. The seed now uses the canonical `"standard"` value, matching the dropdown's "Standard Human Approval" option. (2) When `complete_new_account_setup` was invoked without an explicit `user_id`, the default workflow was created with no approvers, making any default-routed approval request impossible to act on (the agent would receive `"Tool requires approval but no approval workflow is configured"` instead of triggering the human-approval flow). The service now falls back to looking up the account's first user (the owner) and seeds them as the default approver. A boot-time repair pass walks accounts whose existing default workflow still carries the legacy `manual` type and/or empty approver list, and heals them in place — so already-deployed accounts (e.g. `rearclaw` on staging) recover automatically on the next backend restart.
- **Approval Workflow Approver Selection**: Fixed a UI bug in `approval-workflow-dialog.ts` where clicking a user (or team) in the *Approvers* multiselect appeared to do nothing. The Shoelace `<sl-select>` `.value` was bound to bare UUIDs while its `<sl-option>` values were prefixed with `user:` / `team:`, so the controlled value never matched any option after a round-trip and selections never stuck. The dialog now renders the controlled value with the same prefixed form the options use, restoring multi-approver editing.
- **CLI Claude Code Live Validation — Opus / Sonnet / Haiku Families**: Fixed `preloop agents onboard` (and `preloop agents validate --live`) failing for every Claude Code agent bound to a model in the `claude-opus`, `claude-sonnet`, or `claude-haiku` family with HTTP 404 `{"type":"error","error":{"type":"not_found_error","message":"Requested model not found"}}` from the Preloop Anthropic gateway. `applyClaudeManagedGateway` writes the LITERAL Claude Code selection key (e.g. the bare string `"opus"`) into both `env.ANTHROPIC_MODEL` and the root `model` field whenever the model maps onto one of those three families — Claude Code's CLI then resolves that selection key through `ANTHROPIC_DEFAULT_OPUS_MODEL` / `_SONNET_MODEL` / `_HAIKU_MODEL` (the real gateway alias). The live-validate builder used to read `ANTHROPIC_MODEL` first, which sent the gateway the literal `"opus"` — a value that is correctly absent from the account's model registry, so `_resolve_requested_model` returned the catch-all 404. The builder now reads from `ANTHROPIC_CUSTOM_MODEL_OPTION` first (always populated unconditionally with the real alias by the apply path), falling back through `ANTHROPIC_DEFAULT_OPUS_MODEL` → `_SONNET_MODEL` → `_HAIKU_MODEL` → `ANTHROPIC_MODEL` → root `model` as defensive fallbacks for older / hand-edited configs. The optional `preloop/` provider prefix is also stripped on the way out — without it the gateway resolver's `alias.endswith("/" + requested)` rule never matches when the account stored the bare `anthropic/<model>` form, producing the same 404 from a different code path. Three new regression tests pin this down: `TestBuildClaudeCodeLiveValidationSpec_OpusFamily_PrefersCustomModelOptionOverSelectionKey` faithfully mimics the env block the apply path emits and asserts the builder picks the real alias instead of the selection key, `TestBuildClaudeCodeLiveValidationSpec_StripsPreloopPrefix` covers the prefix strip, and the existing `_ReadsTokenAndModelFromEnv` / `_FallsBackToAuthTokenAndPinnedModel` tests were updated to use the new canonical `ANTHROPIC_CUSTOM_MODEL_OPTION` field and to assert the normalised (prefix-stripped) alias shape.
- **CLI Live Validation for Hermes & Claude Code**: Fixed the two remaining live-validation regressions exposed once `preloop agents onboard` started exercising every kind end-to-end. (1) **Hermes** consistently failed with HTTP 400 `{"detail":"Unsupported parameter: temperature"}` because Hermes is bound to the Codex OAuth model `openai/gpt-5.4`, and the Preloop gateway routes Codex-backed chat-completions through the upstream Codex Responses backend — which rejects `temperature` / `max_tokens` / `max_output_tokens` outright (the same family of "Unsupported parameter" 400s already documented for `max_output_tokens` on the Responses path). The shared `buildChatCompletionsLiveValidationPayload` helper now sends only the canonical `model` + `messages` fields so the same probe works against both vanilla OpenAI-compatible upstreams (Google Gemini, ZAI, etc.) and the more restrictive Codex Responses backend without a per-model branch. (2) **Claude Code** consistently failed with HTTP 400 `{"type":"error","error":{"type":"invalid_request_error","message":"Missing anthropic-version header"}}` because the Preloop Anthropic gateway endpoint validates the upstream contract and *requires* an `anthropic-version` header on every request — but the CLI's `api.Client` had no way to attach extra headers, so every Claude Code probe fell out the bottom and timed out waiting for the gateway-usage search to index the validation token. A new `Client.PostWithHeaders` entry point now allows per-call extra headers (with the standard `Authorization` / `Content-Type` / `Accept` set always winning on conflict so callers cannot accidentally clobber auth or content negotiation), the `gatewayLiveValidationSpec` carries optional `Headers`, and the Claude Code builder pins `anthropic-version: 2023-06-01` (the long-standing GA value Anthropic recommends as the default for new integrations). New unit tests cover both regressions: `TestBuildChatCompletionsLiveValidationPayload_OmitsCodexIncompatibleFields` asserts the chat-completions probe never carries Codex-incompatible knobs, and `TestBuildClaudeCodeLiveValidationSpec_SetsAnthropicVersionHeader` plus `TestPostWithHeaders_AppliesExtraHeaders` / `TestPostWithHeaders_StandardHeadersWinOverExtras` cover the header plumbing end-to-end.
- **CLI Codex Live Validation Payload**: Fixed `preloop agents onboard` (and `preloop agents validate --live`) for managed Codex CLI agents failing with two consecutive HTTP 400s from the upstream Codex Responses backend: first `{"detail":"Instructions are required"}`, then (after the first fix landed) `{"detail":"Unsupported parameter: max_output_tokens"}` — both followed by `timed out waiting for gateway usage search to index validation token …`. The CLI was POSTing the Responses-API short-form `{"input": "...string..."}` body to `/openai/v1/responses`, which the Preloop gateway forwards almost verbatim to the upstream Codex Responses backend — and Codex (unlike vanilla OpenAI) strictly requires a non-empty `instructions` string, `store: false`, and `input` as an array of Responses-API items with `input_text` content, while *additionally* rejecting `max_output_tokens` outright (it is a valid OpenAI Responses-API field but Codex' chatgpt.com backend refuses it). The CLI now builds the validation payload in the shape Codex accepts (extracted into `buildCodexLiveValidationPayload` and covered by regression tests asserting both the required-field shape *and* the absence of `max_output_tokens` / `max_completion_tokens`), so live validation succeeds end-to-end against any Preloop-managed Codex CLI bound to a Codex OAuth model. Live-validate failures during `preloop agents onboard` are also no longer fatal — the failure is logged, surfaced in the UI as `Live check failed`, and the CLI continues onboarding subsequent agents (so a single Codex live-validate timeout no longer aborts the rest of `--all`); use `preloop agents validate <agent> --live` for the dedicated "exit non-zero on validation failure" semantics.
- **Codex Chat-Completions for Hermes**: Fixed Codex OAuth-backed models (e.g. `openai/gpt-5.4`) returning `HTTP 400: Instructions are required`, `HTTP 400: Store must be set to false`, `HTTP 400: Stream must be set to true`, `HTTP 400: Missing required parameter: 'tools[0].name'`, unknown-model errors, and *empty assistant turns on tool-call requests* when accessed via `/openai/v1/chat/completions` (the path Hermes uses). The Codex Responses backend now rejects every non-streaming request, rejects requests without an `instructions` field or with `store != false`, expects the upstream provider model identifier (e.g. `gpt-5-codex`) rather than the gateway alias, requires assistant text to use the `output_text` content type, expects tool calls/results to be encoded as `function_call` / `function_call_output` items rather than `role: assistant` / `role: tool` messages, and expects tool definitions in the flattened Responses-API shape (`{"type": "function", "name": ..., "parameters": ...}`) rather than the chat-completions nested shape (`{"type": "function", "function": {"name": ..., "parameters": ...}}`). The chat-to-Codex translator now lifts `system` messages into `instructions` (with a sane default), pins `store: false`, substitutes the bound model identifier, encodes the multi-turn tool history in the Responses-API shape, and flattens both `tools` entries and forced `tool_choice` selectors. The upstream call always sets `stream: true` and the gateway aggregates the resulting SSE event stream into a single response object by *incrementally rebuilding* it from `response.output_item.added/done`, `response.output_text.delta/done` and `response.function_call_arguments.delta/done` events (mirroring the official Codex CLI strategy) instead of trusting the giant `response.completed` event — which fixes silent empty responses on tool-only turns (e.g. Hermes asking ``pay $6 to Joe``) and also tolerates truncated `response.completed` events (cf. vercel/ai#14473). `response.failed` events now surface as `ModelGatewayAPIError` instead of being silently swallowed.

## [0.9.0-rc.2] - 2026-04-14

### Fixed

- **CLI OAuth Flow**: Fixed missing authorization header in the SPA consent submit request preventing a 401 Unauthorized error during authorization, and corrected the post-login routing context so the consent flow resumes automatically after a required sign-in or sign-up.
- **OAuth consent tests**: Updated test suite to validate the new SPA 307 temporary redirect flow for `GET /mcp/authorize/consent`, replacing obsolete Jinja template assertions.

## [0.9.0-rc.1] - 2026-04-14

### Added

- **Landing page UX**: Deployed SVG animation scrolltraps with a 20-second auto-scroll cycle to improve visual engagement.
- **CLI Onboarding**: Unified the terminal installation copy (`curl | sh`) and refined the CLI setup tabs to enhance the onboarding experience.

### Security

- **Dependabot**: Bumped `golang.org/x/crypto` in the CLI module to address upstream vulnerabilities.

## [0.9.0-rc.0] - 2026-04-13

### Added

- **Managed agent enrollment lifecycle**: Added durable enrollment validate/restore control-plane actions plus richer enrollment snapshots so CLI-driven onboarding can persist apply, validation, and rollback state per managed agent.
- **CLI agent enrollment workflow**: `preloop agents discover` is now inventory-first while `preloop agents enroll`, `status`, and `restore` handle backup-aware local MCP rewiring, durable credential bootstrap, and restore reporting for supported desktop/CLI agents.
- **OpenClaw managed enrollment adapter**: OpenClaw onboarding now uses an explicit adapter for `mcp.servers.preloop` config writes and validation, matching the documented `transport: "http"` plus bearer-header integration shape.
- **Subject-scoped governance**: Managed-agent and API-key subjects can now carry their own `allowed_models`, tool rules, and tool enable/disable overrides, with API-key scope taking precedence over the enrolled agent when both are present.
- **CLI release version reporting**: The `preloop version` command now reports the same release version as the rest of the shipped components by default instead of falling back to `dev` in local builds.
- **Responsive console sidebar**: Sidebar is now fully responsive with distinct behavior per breakpoint. On large screens (≥768px): sidebar is visible by default and stays visible while working in the main panel; hamburger toggle hides or shows it. On small screens: overlay behavior with backdrop; hamburger opens/closes the slide-in menu. Removed collapsed icon-only state in favor of fully visible or fully hidden.
- **AI Model Gateway foundations**: Flow executions now resolve models through explicit runtime transport settings and can hand gateway-enabled agents a Preloop gateway URL, short-lived bearer token, model alias, and provider adapter instead of raw provider credentials.
- **Preloop OpenAI-compatible gateway**: Added `/openai/v1/models`, `/openai/v1/chat/completions`, and `/openai/v1/responses` backed by LiteLLM, with bearer-token auth that preserves runtime API key context for attribution.
- **Anthropic-compatible gateway ingress**: Added `POST /anthropic/v1/messages` so Anthropic-format clients can route through the same Preloop gateway control plane, including a first-pass text-only streaming/SSE path.
- **Gateway streaming support**: Added SSE streaming support for `/openai/v1/chat/completions` and `/openai/v1/responses` so OpenAI-compatible clients can use streamed model output through the Preloop gateway.
- **Gateway usage ledger**: Model gateway requests are now recorded in `api_usage` with account, API key, flow, flow execution, model alias, provider, token usage, estimated cost, and runtime principal attribution.
- **Gateway budget controls**: Added preflight account-level and flow-level model gateway budget checks with soft-limit annotations and hard-limit denials.
- **Gateway reporting endpoints**: Added `GET /api/v1/account/gateway-usage/summary` and `GET /api/v1/flows/{flow_id}/gateway-usage/summary` to expose spend and token summaries from the gateway usage ledger.
- **Provider-agnostic secret references**: Added `SecretReference` plus a `SecretService` abstraction for AI model credentials, with a built-in `local_encrypted` backend.
- **Gateway runtime events**: Added normalized `model_gateway_call` execution events with redaction-aware request/response payload capture and flow execution log persistence.
- **Gateway event endpoint**: Added `GET /api/v1/flows/executions/{execution_id}/gateway-events` for execution-scoped inspection of normalized model gateway events.
- **Gateway events UI**: Flow execution detail now includes a dedicated Gateway Events tab that renders normalized model-call events, key spend/token metadata, and sanitized payload previews.
- **Gateway usage summaries UI**: The API usage page now renders real account-level gateway usage summaries with date filtering, budget state, and model/flow activity breakdowns.
- **Gateway session explorer UI**: The API usage page now includes a session/execution-oriented view so operators can inspect which flow executions and agent sessions have been using AI models.
- **AI model observability views**: AI model settings now expose per-model usage summaries, runtime-session drill-downs, and searchable captured interactions so operators can inspect one configured model in detail.
- **AI model fleet overview**: The AI model list now doubles as a fleet overview with 30-day spend, traffic, failure, and active-session signals for each configured model.
- **Gateway conversation previews**: `model_gateway_call` events now include a provider-neutral conversation preview plus capture-policy metadata describing redaction/truncation state.
- **Gateway search corpus foundation**: Added a dedicated `GatewayUsageSearchDocument` corpus keyed to `ApiUsage`, with normalized searchable text, content hashing, and a placeholder vector column for future semantic indexing.
- **Opt-in gateway interaction indexing**: Successful gateway requests, and failed requests when separately enabled, can now be automatically indexed into the `GatewayUsageSearchDocument` corpus. When content capture is disabled, indexing stays metadata-only.
- **Runtime session identity foundation**: Added a new `RuntimeSession` layer and `ApiUsage.runtime_session_id` so session browsing/search can evolve beyond flow-only execution identities while keeping current flow-backed paths intact.
- **Runtime session explorer APIs and UI**: Added account-scoped runtime session list/detail endpoints plus a dedicated console view for drilling into one managed session's model usage, model breakdowns, and captured gateway interactions.
- **Dashboard telemetry endpoint**: Added `GET /api/v1/account/telemetry/dashboard` to aggregate active runtime sessions, recent tool-call volume, daily spend, and success rate for the global operator dashboard.
- **Audit timeline session enrichment**: The grouped Audit timeline now includes runtime session lifecycle events, richer expandable metadata, and API token attribution on tool-policy activity so operators can trace session onboarding and guarded tool execution from the real Audit page.
- **Runtime session operator actions**: Operators can now end managed runtime sessions explicitly, with account events and managed-agent refreshes emitted from the same control-plane action.
- **Starter policy diff review**: MCP server onboarding now includes generated starter-policy diff previews and explicit review-before-apply flows in both the console and CLI.
- **Hash-only runtime API tokens**: Flow runtime API keys can now be stored and authenticated via hash/prefix fields without persisting the plaintext token.
- **Managed agent registry**: Added a durable `ManagedAgent` registry plus `GET /api/v1/agents` and `GET /api/v1/agents/{agent_id}` so onboarded external agents can be browsed independently from one runtime session.
- **Agents console surfaces**: Added `/console/agents` and `/console/agents/:agentId` so operators can inspect enrolled agents, linked MCP servers, session history, and recent runtime activity using the existing session drill-down surfaces.
- **Runtime session activity ledger**: Added normalized `RuntimeSessionActivity` records for MCP tool calls so runtime-session and managed-agent activity can be persisted beyond flow-backed execution logs.
- **Managed agent tool activity views**: Agent detail now includes historical model usage plus MCP server and tool activity breakdowns across all sessions owned by the same durable runtime principal.
- **ANSI log rendering**: Console execution logs now correctly parse and render ANSI color codes.

### Changed

- **Flow gateway usage summary**: `GET /api/v1/flows/{flow_id}/gateway-usage/summary` now loads the account through the account CRUD layer instead of an ad-hoc SQLAlchemy query.
- **Codex and OpenCode model transport**: Gateway-enabled executions now prefer Preloop gateway settings over direct-provider model credentials, while retaining compatibility fallbacks during rollout.
- **AI model credential storage**: New AI model credentials are stored via `SecretReference` instead of directly returning persisted plaintext API keys from the model record.
- **External secret backends**: AI models can now reference optional Vault/OpenBao-compatible KV v2 secrets through `credentials_backend_type` and `credentials_external_ref`.
- **Gateway client compatibility**: OpenAI-compatible and Anthropic-compatible ingress now return provider-native error envelopes for auth failures, validation errors, budget denials, and surfaced upstream gateway errors.
- **Agent identity model**: External-agent onboarding now separates durable `runtime_principal_id` from per-session `session_source_id`, allowing one enrolled agent to accumulate multiple runtime sessions over time.
- **Runtime session tenancy**: `RuntimeSession` source identity is now scoped by account so independently onboarded agents cannot collide across tenants.

### Security

- **Runtime token hardening**: Temporary flow runtime credentials are now revocable hash-only tokens rather than plaintext-only database entries.
- **Credential custody groundwork**: AI model secrets are now encrypted behind the secret-service abstraction, creating a clear path for external secret-manager backends without changing gateway callers.
- **Gemini fail-closed gateway behavior**: Gateway-enabled Gemini flows now error explicitly instead of falling back to direct provider traffic, preserving the requirement that managed model traffic must pass through Preloop.
- **Sensitive data redaction**: Centralized redaction of secrets and sensitive fields before logging, persisting to audit surfaces, or sending notifications. Tool arguments, approval payloads, and configuration changes are redacted in MCP execution logs, approval flows, flow execution logs, audit trail, and approval emails. See `preloop.utils.redaction` and ARCHITECTURE.md Redaction Policy.
- **Runtime session token scope validation**: Runtime-session token issuance now rejects caller-supplied scope escalation and only accepts account-authorized MCP server/tool restrictions.
- **Vault/OpenBao secret path hardening**: Secret reference validation now rejects traversal segments, encoded paths, and malformed external references before resolving secrets from Vault-compatible backends.

### Fixed

- **OpenClaw + Gemini onboarding**: Preloop AI models imported from OpenClaw now enable `meta_data.gateway` only when upstream provider credentials are actually stored (or already present on an existing model). This prevents gateway test calls from failing with “Model credentials are not configured” while the UI still showed gateway routing as enabled. OpenClaw `auth.profiles` entries with `mode: api_key` can now resolve inline or `${ENV}` API keys when the provider block does not expose `apiKey`.
- **AI model gateway controls in the console**: Adding or editing an AI model includes an explicit “route through Preloop gateway” option, and the model detail page can enable gateway routing when upstream credentials exist—addressing cases where Gemini (and other) models were configured with credentials but never received `meta_data.gateway.enabled`.
- **Dashboard telemetry query**: The account dashboard telemetry endpoint now filters gateway usage by `ApiUsage.timestamp`, restoring the intended active-session and daily-spend aggregation path.
- **Trial hosted-model denials**: Trial hosted-model hard-cap checks now use a consistent enforcement reason so direct budget-service callers return the intended BYOK guidance instead of a generic budget-exceeded error.
- **Runtime-session gateway inspection scoping**: When a `runtime_session_id` filter is present, gateway interaction search and per-model gateway totals now require matching `ApiUsage.runtime_session_id` rows only. Legacy rows attributed only to `flow_execution_id` with a null runtime session are no longer folded into session-scoped views (avoids mixing traffic across sessions that share execution lineage).
- **OpenCode gateway provider registry**: OpenCode `provider.*.models` keys now use a provider-local model id (with a single optional leading `{gateway_provider}/` stripped) so lookups stay aligned with the top-level `model` field after the gateway/provider refactor.
- **Gateway search performance**: Account interaction search now uses PostgreSQL full-text search plus a GIN index instead of broad `%...%` `ilike` scans on `GatewayUsageSearchDocument.searchable_text`.
- **AI model secret cleanup**: Deleting an AI model now removes its credential secret reference when no other model still depends on it.
- **Global default AI model seeding**: `scripts/init_db.py --force` can seed system-wide default AI models again by allowing global `SecretReference` rows without an account owner.
- **Gateway tool-call logging**: Anthropic payload normalization no longer emits raw LiteLLM tool-call argument payloads to debug logs, keeping the parsing fallback while aligning better with the branch's redaction posture.
- **Execution cancellation**: Restored the missing Cancel button for running executions.

## [0.8.0] - 2026-03-08

### Added

- **Async Approvals**: Tool calls can now return immediately with a `pending_approval` status when async approvals are enabled on a policy. Agents poll `get_approval_status` for the result instead of blocking, avoiding timeouts in CLI clients (Claude Code, Codex CLI). Approved tool results are cached for idempotent retrieval.
- **Per-Tool Justification Settings**: Configure `justification_mode` (`disabled`, `optional`, `required`) per tool via `ToolConfiguration`. When enabled, a `justification` parameter is injected into the tool schema and enforced server-side.
- **OpenCode Agent Support**: Added OpenCode as a supported agent type for flow execution alongside Codex, Gemini CLI, Aider, and OpenHands.

### Fixed

- **Async approval double-execution**: Concurrent poll requests could both execute an approved tool when `tool_result` was `None`. Fixed with `SELECT ... FOR UPDATE` row locking.
- **Approval remaining_seconds TypeError**: Subtracting a timezone-aware `datetime.now(timezone.utc)` from a naive `expires_at` column raised `TypeError`. Fixed to use consistent naive UTC datetimes.
- **Event timestamp serialization**: `event.timestamp.isoformat() + "Z"` produced invalid RFC 3339 when the timestamp already included a timezone offset. Fixed by stripping tzinfo before serialization.
- **Justification bypass**: `justification_mode=required` was only enforced via schema injection. Clients skipping schema validation could call tools without justification. Added server-side enforcement in `_call_tool`.
- **OSS 404 errors**: Frontend components (`approval-workflow-dialog`, settings views) unconditionally fetched `/api/v1/users`, `/api/v1/teams`, `/api/v1/roles` which don't exist in the open-source edition. Gated behind `advanced_approvals` and `user_management` feature flags.
- **Flow edit form empty values**: When editing an existing flow, select fields (model, tracker, tools) appeared empty until reference data loaded. Added loading spinners and parallelized API calls.

- **OAuth Sign-in/Sign-up**: Authenticate users via external OAuth providers (GitHub, Google, GitLab)
  - Plugin-based architecture: `plugins/oauth_signin/` with per-provider implementations
  - Auto-links OAuth identity to existing accounts by verified email
  - GitHub/GitLab sign-ups prompt for tracker installation after sign-in
  - Stripe checkout integration for new users when billing is enabled
  - Gated by `mcpOauth.enabled=true` Helm value; configure via `GOOGLE_OAUTH_CLIENT_ID/SECRET`, `GITLAB_OAUTH_CLIENT_ID/SECRET`, `GITHUB_APP_*` env vars
- **MCP OAuth 2.1 Authorization Server**: Full OAuth 2.1 server for MCP client authentication
  - Dynamic Client Registration (RFC 7591) at `POST /oauth/register`
  - Authorization Code + PKCE flow for MCP clients (Claude Desktop, etc.)
  - JWT token flow for CLI authentication (no PKCE)
  - Token revocation at `POST /oauth/revoke`
  - Discovery via `/.well-known/oauth-authorization-server` and `/.well-known/oauth-protected-resource`

### Security

- **OAuth consent validation**: Validate `client_id` exists and `redirect_uri` is registered before issuing authorization codes
- **XSS prevention**: HTML-escape all user-controlled values in OAuth consent page template
- **PKCE enforcement**: Require `code_verifier` when authorization code was created with `code_challenge`
- **Token delivery**: Use URL fragments instead of query parameters for OAuth callback tokens to prevent leakage via browser history, server logs, and Referrer headers
- **Redirect URI validation**: Verify `redirect_uri` at token exchange matches the original authorization request

### Fixed

- **OAuth refresh tokens**: MCP clients can now refresh opaque OAuth tokens (previously only JWT refresh worked)
- **Codex custom models**: Properly generate `~/.codex/config.toml` with `model_provider`, `base_url`, `env_key`, and `wire_api` for non-OpenAI models

- **Policy-as-Code**: Define and manage policies declaratively via YAML files
  - `POST /api/v1/policies/import`: Import policy from YAML with validation and diff preview
  - `GET /api/v1/policies/export`: Export current configuration as YAML
  - `POST /api/v1/policies/validate`: Validate policy syntax without applying
  - `POST /api/v1/policies/diff`: Compare policy document against current state
  - Supports MCP servers, approval workflows, tool configurations, and access rules
- **Policy Versioning & Rollback**: Version control for policy configurations
  - `GET /api/v1/policies/versions`: List all policy versions
  - `POST /api/v1/policies/versions`: Create a snapshot of current policy state
  - `PUT /api/v1/policies/versions/{id}/tag`: Tag versions for identification (e.g., "production", "v1.0")
  - `POST /api/v1/policies/versions/{id}/rollback`: Rollback to a previous version with diff preview
  - `DELETE /api/v1/policies/versions/{id}`: Delete old versions (supports pruning by age)
  - Credential-safe rollbacks: MCP server credentials are preserved during rollback
- **AI-Driven Approvals**: New approval type where an AI model evaluates tool call requests
  - Configure approval workflows with `approval_mode: "ai_driven"`
  - Set AI model, custom guidelines, confidence threshold (0.0-1.0)
  - Fallback behavior when AI is uncertain: escalate to human, auto-approve, or auto-deny
  - Full audit logging of AI decisions with reasoning and confidence scores
- **Tool Access Rules**: Fine-grained access control for tools beyond approvals
  - Define multiple rules per tool with `allow`, `deny`, or `require_approval` actions
  - Priority-based rule evaluation (higher priority rules are checked first)
  - Condition expressions for parameter-based rules (e.g., `args.amount > 500`)
  - Replaces the simpler `tool_approval_conditions` table
- **Policy Analysis**: Analyze policies for potential issues
  - `POST /api/v1/policies/analyze`: Detect always-match, never-match, unreachable, or conflicting rules
  - Natural language policy authoring assistance via configured AI model
- **CLI Tool**: Go-based command-line interface for policy management (`preloop/cli/`)
  - `preloop auth login/logout/status`: Authentication management
  - `preloop policy import/export/validate/diff`: Policy operations
  - `preloop tools list/configure`: Tool management
  - Daily version check with update prompts
- **Flow Execution Retry**: Failed, stopped, timed out, or cancelled flow executions can now be retried via `POST /api/v1/flows/executions/{id}/retry`. The new execution is linked to the original via `retry_of_execution_id` and uses the same trigger event data. UI retry button available in the execution detail view.
- **update_comment Issue Comment Support**: The `update_comment` tool now supports PR conversation comments (issue comments) in addition to inline review comments. Use the optional `comment_type` parameter to specify the type, or let the tool auto-detect by trying review_comment first then issue_comment.
- **Pull Request/Merge Request MCP Tools**: New built-in tools for PR/MR management:
  - `get_pull_request`: Fetch PR/MR details including comments and diff
  - `update_pull_request`: Update PR/MR state, submit reviews (approve, request changes, comment), add/remove reactions
  - `add_comment`: Add comments to PRs/MRs (general, inline code comments, threaded replies)
  - `update_comment`: Update or resolve existing PR/MR comments
  - `create_pull_request`: Create new PRs/MRs with full metadata support
  - Works with both GitHub Pull Requests and GitLab Merge Requests
- **PR/MR Reactions**: `update_pull_request` now supports adding and removing emoji reactions (GitHub: +1, -1, laugh, confused, heart, hooray, rocket, eyes; GitLab: thumbsup, thumbsdown, smile, eyes, rocket, etc.)
- **Commit Status Updates**: Flow executions now appear as commit status checks in GitHub/GitLab, showing "pending" while running and "success"/"failure" on completion
- **Bot Event Filtering**: Flow trigger service now detects and ignores events triggered by Preloop's own actions to prevent infinite loops
- **Android Push Notifications (FCM)**: Native Firebase Cloud Messaging support for Android mobile app push notifications
- **Push Proxy**: Proxy endpoint allowing OSS instances to send push notifications via production infrastructure
- **Message-based WebSocket Authentication**: Secure WebSocket auth via message after connection (tokens no longer in URLs)
- **Periodic Version Checker**: Automatic daily version check against preloop.ai (configurable interval, opt-out available)
- **Admin Activity Monitor**: Click-to-navigate from session to user/account details

### Changed

- **Tool Access Control**: Replaced `tool_approval_conditions` table with `tool_access_rules` supporting multiple rules per tool with allow/deny/require_approval actions and priority-based evaluation
- **Approval Workflow Schema**: Added AI-driven approval fields (`approval_mode`, `ai_model`, `ai_guidelines`, `ai_context`, `ai_confidence_threshold`, `ai_fallback_behavior`, `escalation_workflow_id`)
- **[BREAKING CHANGE] Policy & Configuration Rename**: `approval_policies` and `approval_policy_id` properties in policy definition files and SDK API models have been renamed to `approval_workflows` and `approval_workflow_id` respectively. Ensure you update any exported/custom YAML policies and API client integrations. Backward compatibility responses are provided where applicable.
- **FCM Service**: Moved Firebase SDK calls to thread pool executor to avoid blocking the event loop
- **Session Manager**: Database writes now run in thread pool to prevent event loop blocking during connection spikes
- **WebSocket Endpoints**: Updated to support message-based authentication for browsers

### Deprecated

- **`get_merge_request` MCP Tool**: Use `get_pull_request` instead. Works with both GitHub PRs and GitLab MRs.
- **`update_merge_request` MCP Tool**: Use `update_pull_request` instead. Works with both GitHub PRs and GitLab MRs.

### Fixed

- **GitHub Assignees/Reviewers Clearing**: `update_pull_request` with `assignees=[]` or `reviewers=[]` now correctly clears all assignees/reviewers on GitHub (previously it did nothing because GitHub's POST endpoints only add). Consistent behavior with GitLab.
- **GitHub App Reaction Removal**: `remove_issue_reaction` now safely handles GitHub App installation tokens by checking for `app_slug` in connection_details. Previously it attempted to call GET /app which fails with installation tokens.
- **GitHub Inline Comment ID**: `add_comment` now returns the actual comment ID instead of the review ID for GitHub inline comments, enabling proper follow-up updates via `update_comment`
- **Thread Resolution Validation**: `update_comment` now properly validates that `thread_id` is required for resolving threads. GitHub requires a thread ID (format: `PRRT_...`), not a comment ID. Automatic GraphQL lookup added for GitHub.
- **Inline Comment Side Parameter**: `add_comment` no longer validates the `side` parameter for non-inline comments, fixing errors when `side` was passed for regular comments
- **GitLab Inline Comments**: Now properly returns 501 error explaining that inline diff comments require position data not available in this API, instead of creating non-anchored discussions
- **GitLab Assignees/Reviewers**: `update_pull_request` and `create_pull_request` now correctly look up user IDs from usernames for GitLab, with clear warnings when lookups fail
- **Review Comments Validation**: `update_pull_request` now validates that each item in `review_comments` has required fields (path, line, body), returning 400 with clear error instead of 500
- **Git Clone Fallback**: When `git_clone_config.enabled = true` but `repositories` is empty, now falls back to using the trigger project for cloning
- **Self-hosted GitLab URLs**: Fixed URL parsing for self-hosted GitLab instances (no longer requires "gitlab" in hostname)
- **Milestone Pagination**: GitHub milestone lookup now paginates through all milestones instead of only checking the first page
- **HTTPException Wrapping**: Fixed exception handlers that were incorrectly wrapping HTTPException in 502 errors
- **Event Loop Blocking**: FCM notifications and session DB writes no longer block the FastAPI event loop
- **WebSocket Middleware Paths**: Middleware now handles `/api/v1/ws` prefixed paths correctly
- **Telemetry Env Var**: Both `PRELOOP_DISABLE_TELEMETRY` and `DISABLE_VERSION_CHECK` now work to disable telemetry
- **Session Manager Thread Safety**: DB writes now use thread-local sessions to avoid SQLAlchemy thread-safety issues
- **WebSocket Auth Upgrade**: Anonymous users upgrading to authenticated are now properly registered for broadcast messages
- **OpenAI API Errors**: Issue duplicates endpoint now returns 503 for API auth/rate limit errors instead of 500

### Configuration

New environment variables (see `.env.example`):
- `FCM_CREDENTIALS_JSON` / `FCM_CREDENTIALS_PATH`: Firebase service account credentials
- `PUSH_PROXY_URL` / `PUSH_PROXY_API_KEY`: Push proxy configuration for OSS instances
- `PRELOOP_DISABLE_TELEMETRY`: Disable version check telemetry
- `VERSION_CHECK_INTERVAL`: Seconds between version checks (default: 86400 = 24h)

### Database

New migration `20260201_policy_engine_enhancements`:
- Creates `tool_access_rules` table (replaces `tool_approval_conditions`)
- Creates `policy_snapshot` table for policy versioning
- Adds AI approval columns to `approval_workflow` table
- Migrates existing `tool_approval_conditions` data to new schema
- Run `alembic upgrade head` after updating

### Flow publication integration preview

- Select repository PR templates and validate agent-authored title/body metadata;
  add execution attribution regardless of metadata fallback source.
- Add an opt-in trusted publisher with scoped GitHub App credentials, clean Git
  object import, concurrent-update protection and idempotent PR provenance.
  Controller verification integration and private runner publication are pending;
  unsupported isolated executions fail closed before publication.
