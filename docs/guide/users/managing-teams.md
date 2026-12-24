# Manage teams

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise.

Create teams and assign members in Preloop (open source), where any user of the account can manage them. Preloop Cloud and Preloop Enterprise also support inherited team roles, permission checks and team-based approval routing.

!!! info "Editions"
    Basic team creation, editing, deletion and membership are included in Preloop (open source). Team role inheritance, team budgets and advanced approval routing require Preloop Cloud or Preloop Enterprise.

---

## What Teams Do

Teams organize users in every edition. Preloop Cloud and Preloop Enterprise also use them in two places:

- **Approval routing**: approval routes reference teams via `approver_teams` (and `escalation_teams`), so any member can vote on a request
- **Permissions**: roles assigned to a team apply to all its members, combined as a union with each member's individual roles

Teams are intentionally lightweight: a name, a description, members, and roles. There are no team leads, team notification channels, on-call rotations, hierarchies, statuses, or per-team quorums. Notification preferences are per-user, and quorum is the single route-level `approvals_required` integer.

---

## Creating a Team

1. Go to **Settings > Teams** (`/console/settings/teams`).
2. Click **Create team**.
3. Enter a **Team name** and an optional **Description**.
4. Click **Create team** in the dialog.

![Settings > Teams with two teams and their team roles](../../assets/screenshots/guide/teams.png)

Pick names that match real approval or permission boundaries (`SRE`, `Finance`, `Security`). They stay meaningful when reused across approval routes.

To change the name or description later, open the team's action menu and choose **Edit team**. The same menu has **Delete team**.

---

## Managing Members

1. Go to **Settings > Teams** and open the team's action menu.
2. Choose **Members** to open the **Team members** dialog.
3. Add users from the account's user list, or remove a member with **Remove from team**.

Removing a member takes away the team's role permissions and stops team-routed approval notifications for them; their individual roles are untouched.

---

## Assigning Team Roles

Team roles need Preloop Cloud or Preloop Enterprise. In open-source Preloop, **Manage roles** shows an upgrade prompt.

1. Go to **Settings > Teams** and open the team's action menu.
2. Choose **Manage roles** to open the **Manage team roles** dialog.
3. Assign one or more roles (for example, Editor).

All current and future members get the assigned roles' permissions, as a **union** with their individual roles. See [Roles & Permissions](roles.md) for what each role grants.

---

<a id="using-teams-in-approval-workflows"></a>

## Using Teams in Approval Routes

Reference the team by name in a route's `approver_teams`. Quorum is the route's `approvals_required`:

```yaml
approval_workflows:
  - name: deploy-review
    approvals_required: 2
    approver_teams: [sre-team]
    escalation_teams: [platform-leads]
    timeout_seconds: 600
```

Every member of `sre-team` is notified; the request resolves after any 2 of them approve. On timeout, it escalates to `platform-leads`.

[Teams in Approval Routes](../approvals/teams.md) is the full deep-dive: data model, quorum behavior, invitation flow, and recommended patterns.

---
