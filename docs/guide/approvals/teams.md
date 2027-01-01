<a id="teams-in-approval-workflows"></a>

# Teams In Approval Routes

Editions: Preloop (open source) for team membership; Preloop Cloud and Preloop Enterprise for team approval routing.

Teams in Preloop are reusable groups of users. They matter in three places:

- **membership and organization** inside your account
- **inherited RBAC roles** for users
- **approval routes** when a route should notify a group instead of a single person

Preloop (open source) includes teams and membership management. Team role inheritance, team-based approval routing, multi-approver quorum and escalations require Preloop Cloud or Preloop Enterprise. In open-source Preloop, a basic route has one approver and **Approvals Required** stays at 1.


## How The Data Model Fits Together

Use this mental model when configuring teams:

```mermaid
flowchart LR
    Users[Users] --> Teams[Teams]
    Teams --> TeamRoles[Team Roles]
    Users --> DirectRoles[Direct Roles]
    Teams --> ApprovalWorkflows[Approval Routes]
    Users --> ApprovalWorkflows
    ApprovalWorkflows --> Policies[Tool Access Rules]
```

Key points:

- Users can have **direct roles**.
- Users can also inherit permissions through **team roles**.
- Invitations can automatically add a new user to one or more teams.
- Approval routes can include **users**, **teams**, or both as approvers.
- The **quorum** belongs to the approval route, not to the team.

---

## Creating And Managing Teams

Go to **Settings > Teams**.

The current team UI supports:

- creating a team with **Team name** and **Description**
- editing that basic metadata later
- opening **Members** from the team's actions menu to add or remove members
- opening **Manage roles** from the same menu to assign RBAC roles to the team

<figure>
  <img src="../../../assets/screenshots/settings/teams-overview.png" alt="Teams page in Preloop" style="width: 100%; border-radius: 12px;">
  <figcaption>The Teams page is a lightweight management surface for team metadata, members, and team roles.</figcaption>
</figure>

That means teams are intentionally lightweight. They do **not** currently have their own:

- notification channel settings
- team-level quorum settings
- team hierarchy
- on-call rotation
- analytics dashboard
- route stages or delegation rules

### Recommended Team Structure

Create teams that match real approval or permission boundaries, for example:

- `Support`
- `Finance`
- `SRE`
- `Security`
- `Platform`

Keep team names stable so they remain meaningful when reused in multiple approval routes.

---

## Members, Roles, And Invitations

### Team Members

Members are managed after the team is created.

From **Members** you can:

- review the current member list
- add a user to the team
- remove a user from the team

<figure>
  <img src="../../../assets/screenshots/settings/teams-members-modal.png" alt="Team members modal in Preloop" style="width: 100%; border-radius: 12px;">
  <figcaption>Members are managed from the Team members modal after the team already exists.</figcaption>
</figure>

### Team Roles

Team roles are RBAC roles assigned to the team itself. Every user on that team inherits those permissions.

This is why the **Users** page lists, for each user:

- **Roles**: the roles assigned to the user directly and the roles inherited through their teams
- **Teams**: the teams the user belongs to

Use team roles when you want a permission change to apply to a group instead of managing each user individually.

<figure>
  <img src="../../../assets/screenshots/settings/teams-roles-modal.png" alt="Manage team roles modal in Preloop" style="width: 100%; border-radius: 12px;">
  <figcaption>Team roles are RBAC roles assigned to the team, then inherited by each member.</figcaption>
</figure>

<figure>
  <img src="../../../assets/screenshots/settings/users-overview.png" alt="Users page showing roles and team membership" style="width: 100%; border-radius: 12px;">
  <figcaption>The Users page shows each user's roles, including those inherited through teams, and their team membership.</figcaption>
</figure>

### Invitations

Choose **Invite people** on **Users** or **Invitations** under **People & access**.
Enter one or more email addresses and select the teams to join on acceptance.
With role-based access enabled, choose a [role](../users/roles.md) in the same
form. Each person gets that role plus any permissions inherited from the teams.

<figure>
  <img src="../../../assets/screenshots/settings/invitations-send-modal.png" alt="Invite people with Member (Executor) selected and Support as the optional team" style="width: 100%; border-radius: 12px;">
  <figcaption>Expand Can / cannot to check a role before sending invitations.</figcaption>
</figure>

---

<a id="using-teams-in-approval-workflows"></a>

## Using Teams In Approval Routes

Teams earn their keep as approver groups.

An approval route can include:

- specific users
- one or more teams
- or a mix of both

### Example: Single Team Approver

If a route uses the `Support` team with **Approvals Required = 1**, any one eligible member of that team can approve the request.

### Example: Team Plus Quorum

If a route uses the `Finance` team with **Approvals Required = 2**, the request is routed to the route's approver pool and two approvals are needed before execution continues.

### Example: Mixed Approvers

A route can combine:

- the `Finance` team
- one named CFO user
- one named legal approver

Preloop then counts approvals across that configured approver set.

---

## How Quorum Actually Works

Quorum in Preloop is a **single route-level integer**: **Approvals Required**.

That means:

- quorum is defined on the route
- quorum is counted across the route's approver pool
- the team itself does not carry its own quorum rule
- **Allow for this session** and **Always allow** need everyone who was required: if one approver allowed the call once, it is approved once, and the later approvers are not offered the wider choices. If the route later requires more approvers, an earlier standing approval no longer covers it

For example:

- Approvers: `Finance Team` + `cto@company.com`
- Approvals Required: `2`

This means any two valid approvals across that combined set satisfy the route.

---

## Notifications: User-Level, Not Team-Level

Notification delivery is configured primarily per user.

That means:

- users receive email and mobile notifications based on their own settings
- route-level Slack / Mattermost / webhook integrations belong to the route configuration
- teams themselves do not have a dedicated notification-settings page

So the right mental model is:

- **team** = who belongs together
- **route** = who should be asked
- **user notification preferences** = how each person gets notified

For notification-channel details, see [Multi-Channel Notifications](notifications.md).

---

## Good Patterns

### Pattern 1: Functional Approver Group

Use a team like `Support` or `Finance` as the approver group for a route that many tools share.

<a id="pattern-2-group-permissions-plus-workflow-routing"></a>

### Pattern 2: Group Permissions Plus Route Routing

Assign the team a role for the permissions they need in the console, then reuse the same team inside approval routes.

<a id="pattern-3-multiple-teams-one-workflow"></a>

### Pattern 3: Multiple Teams, One Route

Use multiple teams in a single route when more than one group is allowed to respond and a shared quorum is sufficient.

---

## Related Pages

- [Roles & Permissions](../users/roles.md)
- [Managing Teams](../users/managing-teams.md)
- [Multi-Channel Notifications](notifications.md)
- [Conditional Approval (CEL)](cel-expressions.md)
- [Native Tool Approvals](ai-approvals.md#native-tool-approvals): route agents' shell and file operations to the same team-based routes
