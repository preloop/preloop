# Roles & Permissions

Editions: Preloop Cloud, Preloop Enterprise.

Assign roles to users and teams to control what they can do in your Preloop account. Roles and every other access control between users of an account are part of Preloop Cloud and Preloop Enterprise.

!!! info "Editions"
    Preloop (open source) includes multiple users, invitations, teams and team membership, with no roles and no access controls between users: every user of an account can do everything in that account. Accounts stay isolated from each other. Roles, role assignment, owner protection and RBAC/ABAC require Preloop Cloud or Preloop Enterprise; in Preloop (open source) the console offers an upgrade instead of role controls.

---

To check your own permissions, open [My access](../accounts-and-profiles.md#my-access).
You can use it without permission to manage users.

## Overview

**Preloop uses Role-Based Access Control (RBAC)** to manage what users can do in your account. Every user is assigned one or more roles, and each role grants a specific set of permissions.

**Key concepts:**

- **Permissions** - Atomic units of access (e.g., "manage_users", "create_flows")
- **Roles** - Collections of permissions (e.g., "Admin" has many permissions)
- **Users** - Assigned roles that determine their access level
- **Teams** - Groups of users that can inherit roles

**Benefits:**

- Fine-grained access control
- Principle of least privilege
- Easy permission management
- Audit trail of role changes

---

## Create a custom role

An account owner or admin can open **Settings → Roles** or follow **Roles**
from **Users**. Choose **Create role**, enter a name and select permissions
by capability. Use the search field to find a permission. **Role preview**
shows what this role alone allows and withholds. Check the person's other
roles and teams too, since their permissions add up.

Choose **Save role**, then select it when inviting someone or use **Manage
roles** on an existing user or team. You can only grant permissions you
hold. Editing the role affects everyone who has it. Before deleting it,
remove assignments, clear pending invitations that use it and update any
single sign-on (SSO) references. Change SSO defaults and group mappings
before renaming a role they reference.

### Let developers manage their own resources

| Capability | Permissions to select |
| --- | --- |
| Create and manage their own agents | `view_agents`, `manage_own_agents` |
| Connect a new MCP server | `view_mcp_servers`, `create_mcp_servers` |
| Edit, connect, rescan or delete servers they created | `manage_own_mcp_servers` |
| Read rules and see approval routes | `view_tools`, `view_policies`, `view_approvals` |

To let someone edit routes, grant both `view_approvals` and **Manage approval routes** (`manage_approval_routes`) in **Approvals**.

Leave account-wide server and agent management permissions unchecked.
Servers created before ownership was recorded, or whose creator has left,
require account-wide rights. A developer must have attached rules removed
through review before deleting a protected resource.

### Request a rule change

Selecting **Propose rule changes** (`propose_rule_changes`) in the role editor
adds **View rules** and **View tools**. Removing either read permission also
removes **Propose rule changes**. Include **View requests** to choose
approval routes. Leave **Change rules** unchecked to require review.
The **Applies to** picker offers all callers or one account member, connected
MCP client or agent. The role can see the names of those callers and their
tool rules. It grants no ability to manage the callers or apply proposals.

Without the new grant, rule readers keep their existing proposal options.
A personal restriction still requires approval by a different account owner.

In **Rules**, choose
**Propose rule** or **Propose change** on an existing rule. Check the
proposed edits in the rule editor and submit them. Use **Propose removal**
to request deletion. Tool management alone does not grant direct rule writes.

To propose several new rules at once in either console, choose **Propose rule**.
In **Scope**, choose the caller once. Filter by tool or server and select
individual tools or all matches. Selections survive filter changes. Select up
to 100 tools, then choose one condition, decision and approval destination
for the whole selection. Under **Check**, expand the tool list and choose
**Propose** with the rule count. Only the listed tools are included.

The Inbox receives one proposal with a diff for every tool. A different
reviewer must apply or decline the whole batch. If any tool is invalid,
correct the selection before submitting again. A failed review or write
leaves every rule in the batch unchanged.

A policy manager opens the proposal in the **Inbox** and reviews the diff.
Approval applies the reviewed change if the policy is still current.
Declining leaves the policy unchanged. The audit log records who submitted
the proposal and who decided it.

If a caller rule proposal shows **Conflict**, choose **Compare** to check
the current rules. Choose **Request an update** to tell the proposer what
to check and ask them to resubmit.

As the proposer, open the proposal in **Rules** and check any feedback.
If someone edited the same caller rule, choose **Reopen the rule**. Check
the prefilled change against the current rule and submit it for review.
For a new rule, choose **Resubmit for review** if the change still fits.
A different reviewer must approve the new proposal.

## System Roles

Preloop Cloud and Preloop Enterprise provide the following system roles. System roles cannot be modified.

### 1. Owner

**Full account access including billing and account management.**

**Permissions:**

- All permissions from Admin role
- Manage billing and subscription
- Close/delete account
- Transfer account ownership
- View all audit logs

**Use cases:**

- Account creator (automatically assigned)
- Primary decision maker
- Billing contact

**Who should have this:**

- Company founder or C-level executive
- Person responsible for payment
- **Limit to 1-2 users** for security


---

### 2. Admin

**Full access except billing and account closure.**

**Permissions:**

- Manage users (invite, remove, change roles)
- Manage teams
- Manage all tools and MCP servers
- Create and manage approval routes
- Create and manage flows
- Manage trackers (GitHub, GitLab, Jira)
- View all projects and activity
- Approve any approval request
- View audit logs

**Cannot:**

- Manage billing/subscription
- Close/delete account
- Transfer ownership

**Use cases:**

- Engineering managers
- DevOps leads
- Platform administrators

**Who should have this:**

- Technical leaders who need full control
- Users managing the platform day-to-day
- **Typically 2-5 users**

---

### 3. Editor

**Configure the control plane: agents, tools, policies, models, flows, and trackers.**

**Permissions:**

- Create and edit flows, tools, rules, and approval routes
- Manage MCP servers and AI models
- Manage agents and runtime sessions
- Connect trackers and projects
- View cost analytics
- Decide approval requests and control managed agents
- Run session optimization analysis and share saved session searches

**Cannot:**

- Manage users, teams, or invitations
- Manage billing or close the account
- Manage budget policies

**Use cases:**

- Senior engineers
- Technical product managers
- Automation / platform engineers

**Who should have this:**

- Users building and governing automations
- Users configuring MCP firewall policies
- **Typically 5-15 users**

---

### 4. Executor

**Member (Executor) uses tools, runs flows, decides approvals and controls managed agents.**

**Permissions:**

- Execute existing flows and use tools
- View and decide approval requests
- View agents, sessions, models, and cost
- Control managed agents
- Create/comment issues
- Run session optimization analysis and share saved session searches

**Cannot:**

- Create or edit flows, tools, policies, or models
- Add MCP servers or trackers
- Manage users, teams, or billing

**Use cases:**

- Junior engineers
- Operations team members
- Support engineers

**Who should have this:**

- Users who run existing automations and handle approvals
- Users who talk to managed agents without changing config
- **Most common role - typically 20-50% of users**

---

### 5. Tracker Manager

**Manage issue trackers and sync data.**

**Permissions:**

- Add and remove trackers (GitHub, GitLab, Jira)
- Configure tracker settings
- Force sync tracker data
- View tracker connection status
- View issues and projects

**Cannot:**

- Create flows
- Manage tools
- Manage users
- Access approval routes

**Use cases:**

- Engineering managers (focused on project management)
- Scrum masters
- Project managers

**Who should have this:**

- Users responsible for issue tracking
- Users managing project data
- **Typically 2-5 users**

---

### 6. Analyst

**Read-only access plus compliance, cost, and audit insights.**

**Permissions:**

- View flows, tools, policies, MCP servers, agents, sessions, and models
- View cost analytics and audit logs
- Run compliance checks
- Detect duplicate issues and manage dependencies
- Create, edit and delete personal saved session searches

**Cannot:**

- Create or modify control-plane configuration
- Execute flows or decide approvals
- Control managed agents
- Manage users, teams, or billing
- Submit session optimization analysis or share saved session searches

**Use cases:**

- Compliance officers
- Security auditors
- Business analysts
- Stakeholders who need visibility

**Who should have this:**

- Users who need to monitor and analyze
- Non-technical stakeholders
- **Typically 5-10 users**

---

### 7. Viewer

**Read-only access to core control-plane resources.**

**Permissions:**

- View flows, tools, policies, MCP servers, trackers, projects, issues
- View models, agents, sessions, and compliance results
- Create, edit and delete personal saved session searches

**Cannot:**

- View users, teams, cost, audit logs, or approvals
- Execute, configure, or decide anything
- Submit session optimization analysis or share saved session searches

**Use cases:**

- External consultants
- Temporary contractors
- Demo accounts

**Who should have this:**

- Users who just need visibility
- External parties with limited access
- **Use sparingly - prefer Analyst for internal users**

---

### 8. Developer

**Onboard and manage your own agents and devices; nothing account-wide.**

**Permissions:**

- Onboard agents (`preloop agents onboard` or **Add agent** in the console)
  and manage the agents they own: credentials, enrollments, rekey, model
  bindings, governance, suspend and remove (`manage_own_agents`)
- Label the devices they report from and ignore discovered agents on them
- Report agent discovery from their machines (`report_discovery`)
- See the account's extension decisions and approval requests, and request
  approvals through their agents
- Read the account's core resources, like Viewer

**Cannot:**

- Act on agents or devices owned by someone else, or change an agent's owner
- Decide extensions, agent approvals or extension policy account-wide
- Change account settings, users, teams, roles, flows, tools, policies,
  models or MCP servers
- Decide approval requests

**Who should have this:**

- Engineers who run their own coding agents under the account's governance

Ownership is enforced by the server, not only hidden in the console. An agent
belongs to the member in its `owner_user_id` (the person who onboarded it); a
device belongs to the member whose credential sent its latest discovery
report. `manage_agents` still means every agent in the account, and every role
that holds it also holds `manage_own_agents`.

Onboarding steps that change account-wide configuration still need the
permission for it: routing an agent's model through the gateway creates an AI
model (`create_ai_models`), adding a discovered remote MCP server creates an
MCP server (`create_mcp_servers`), and enabling headless approvals adds a tool
configuration (`manage_tools`). The CLI reports the headless-approvals step as
a warning and carries on. Grant those permissions with a custom role when
developers should do them too.

---

## Seeing other people's sessions and flow executions

Account settings has a switch, **Members can view other people's sessions and
flow executions**. It is on by default, which keeps the behaviour of earlier
releases. When an owner or admin turns it off, a member sees only:

- sessions of agents they own, and
- runs of flows they created.

This covers session and execution lists, detail pages, logs, interactions and
activity, session search, similar sessions and the sessions-first home.
Anything else answers 404, so the existence of a private session is not
disclosed. Live updates follow the same rule: the console receives no events
about a session or run that the member cannot open. Agent status and approval
requests the member may see still arrive. Owners, admins and roles carrying `view_others_work` (Analyst does)
always see everything. Read or change the switch with
`GET`/`PUT /api/v1/account/member-visibility`; changing it needs
`manage_account` and is audited.

---

## Role Comparison Matrix

| Capability | Owner | Admin | Editor | Executor | Tracker Mgr | Analyst | Viewer | Developer |
|-----------|-------|-------|--------|----------|-------------|---------|--------|-----------|
| Manage users / teams / invites | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Manage billing / close account | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Configure agents / tools / policies / models | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Control managed agents | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| Execute flows / decide approvals | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| View cost analytics | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ | ❌ | ❌ |
| Run session optimization analysis | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| Share saved session searches | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| Manage personal saved session searches | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ | ✅ | ✅ |
| Manage budgets | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Manage trackers / projects / issues | ✅ | ✅ | ✅ | limited | ✅ | ❌ | ❌ | ❌ |
| Run compliance / duplicates / deps | ✅ | ✅ | ✅ | ❌ | ❌ | ✅ | ❌ | ❌ |
| View audit logs | ✅ | ✅ | ❌ | ❌ | ❌ | ✅ | ❌ | ❌ |
| Read-only core resources | ✅ | ✅ | ✅ | ✅ | partial | ✅ | ✅ | ✅ |
| Onboard and manage own agents / devices | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | ✅ |
| Manage other people's agents | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| See others' work with the visibility switch off | ✅ | ✅ | ❌ | ❌ | ❌ | ✅ | ❌ | ❌ |

Permission names use `verb_resource` underscores (for example `view_cost`,
`decide_approvals`, `create_projects`). Session analysis uses
`run_session_optimizations`; sharing saved searches uses `share_session_searches`.
The system-role initializer reconciles the catalogue and grants. An Alembic data
migration also installs these two permissions and their grants automatically
when upgrading existing deployments. The migration grants them to the system roles
only. A custom role that should keep sharing saved searches or running session
analysis needs an explicit `share_session_searches` or `run_session_optimizations`
grant after the upgrade.

**Notes:**

- Owner bypasses explicit permission rows and is treated as having every permission.
- Executor can create/comment issues, view sessions/cost, submit optimization analysis and share saved searches, but cannot change tool/policy/model configuration.
- Tracker Manager is specialized for tracker/project/org/issue data and does not manage the agent control plane.
- Analyst is read-heavy plus compliance/cost/audit analysis; it can keep personal saved searches but cannot submit optimization analysis, share saved searches, mutate control-plane config or decide approvals.
---

## Managing User Roles

![Users with Invite people, member roles and team membership](../../assets/screenshots/settings/users-overview.png)

### Invite people

1. Open **People & access > Users** and select **Invite people**.
2. Enter one or more email addresses, separated by commas, spaces or new lines.
3. Choose a role. Expand **Can / cannot** to check the permissions it grants.
   Add a team if needed. All addresses in this invitation get the same choices.
4. Select **Send invitations**. Track delivery, resend or cancel under
   **People & access > Invitations**, which opens the same invite form.

Each person follows their own email link and chooses a username and password.
If the account has [single sign-on](single-sign-on.md) configured for their
verified domain, they can accept and continue to the identity provider without
adding a password. Acceptance applies the selected roles and teams. People with
an existing linked identity keep their sign-in credentials.

#### Invite someone when the server cannot send email

In the new console, **Invite a person** still works. Its last step shows
**Copy invitation link** instead of sending an email. Whoever opens the link joins with the
role, tools and teams of the invitation, so send it only to that person. The
link works once and stops when the invitation expires or is cancelled.
You need permission to invite people and to give that access. Showing a
link is recorded in the audit log. On a server that sends email, only the
invited address receives the link.

Or choose **create the account for them** and share a password. The person
gets the access of their invitation. If the invitation was cancelled, accepted
or expired in the meantime, no account is created and you choose their tools.

In Classic, an administrator can expand **Set up a user without
email delivery** on the Users page and choose **Create user directly**. The
administrator must set and securely share the initial credentials.

### Compare roles

Open **Roles and permissions** below the Users list. The console starts with
three choices.

- **Admin** manages people, account settings and tool rules.
- **Member (Executor)** uses tools, decides approval requests and runs flows.
  This is the existing `executor` role. It can also control managed agents and
  view costs. It cannot change rules, servers or tool sets.
- **Viewer** can inspect tools, flows and agents without running them.

Custom roles appear alongside these choices. Expand **More roles** for the
other built-in roles, including Developer for people onboarding their own
agents. Each comparison describes one role in isolation. Direct and inherited
permissions add together, and tool rules and approval routes still apply.

In open-source Preloop the same email invitation and team selection are
available. Every member has full account access and there is no role picker.

---

### Change a user's roles

1. Go to **Settings > Users** (`/console/settings/users`).
2. Open the user's action menu and choose **Manage roles**.
3. Tick or clear roles in the **Manage roles** dialog. Each change is saved
   when you click the checkbox. You need the `assign_roles` permission.
4. Click **Close**.


**Important notes:**

- Changes take effect immediately
- User doesn't need to log out/in
- Previous permissions removed
- New permissions granted
- Role change logged in audit trail

**Who can change roles:**

- Members with `assign_roles` can assign roles within their own permissions.
- Only a direct owner can grant or remove ownership.
- Only direct owners and admins can grant the Admin role.

---

### Remove a user

1. Go to **Settings > Users**.
2. Open the user's action menu and choose **Deactivate account membership**.
3. Confirm with **Deactivate**.

The user loses access to this account and gets no more approval emails or push
notifications. Check that the routes they decided on have another approver. Their memberships in other accounts
are kept. See [Removing members](../removing-members.md) for exactly what is
revoked.

**Who can remove users:**

- Owner can remove anyone
- Admin can remove anyone except Owner
- No one else can remove users

---

## Team Roles

Teams can be assigned roles, granting all team members those permissions.

### How Team Roles Work

**Scenario:**

- Team: "SRE Team"
- Members: Alice, Bob, Charlie
- Team Role: Editor

**Result:**

- Alice has Editor permissions
- Bob has Editor permissions
- Charlie has Editor permissions

**If Bob is also individually assigned Admin:**

- Bob has the union of Admin and Editor permissions (in practice, Admin's, it is a superset)

### Assigning a Role to a Team

1. Go to **Settings > Teams**.
2. Open the team's action menu and choose **Manage roles**.
3. Assign the role (for example, Editor).


All team members immediately get Editor permissions. See [Manage teams](managing-teams.md) for the rest of team management.

---

## Permission Hierarchies

### Permission Combination

**Rule:** A user gets the **union** of all permissions from all their roles, individual and team-inherited. There is no "highest role wins"; every permission granted by any assigned role applies.

**Example:**

- Individual role: Executor
- Team role: Editor
- **Effective permissions:** everything Executor grants plus everything Editor grants

---

## Approval Permissions

### Who Can Approve Requests?

**Any role can approve IF:**

1. They're listed as approver in the tool's approval route
2. OR they're in a team that's listed as approver
3. OR the policy says "Any Admin/Owner"

**Example:**

```yaml
approval_routes:
  - name: deploy-review
    approvals_required: 1
    approver_teams: [sre-team]
    approver_users: [cto]

tools:
  - name: deploy_production
    source: deploy-server
    approval_route: deploy-review
    conditions:
      - expression: "true"
        action: require_approval
        condition_type: cel
```

Can approve:
- ✅ Members of sre-team (any role)
- ✅ cto (any role)
- ❌ Other users (even if Admin)

**Exception:**

- Owner and Admin can override and approve any request in emergency situations

---

## Audit Trail

With the audit plugin, a request refused for a missing permission is recorded
with the user and the permission. **Audit > All events** does not have a
separate filter for role or membership changes.

---

## API Access with Roles

### API Keys Inherit User Role

When you create an API key:
- API key inherits YOUR role
- API calls have same permissions as you
- Subject to same approval routes

**Example:**


If you're an Executor:
- API key can execute flows ✅
- API key cannot create flows ❌
- API key cannot add MCP servers ❌

---
