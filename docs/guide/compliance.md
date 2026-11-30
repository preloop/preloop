# Compliance

**Settings > Compliance** puts the policies your agents follow, what is out of
policy, and who decided what on one page. People allowed to change a policy
change it here; everyone else sees the same page without controls.

Rows describe what software on each machine reported. They are not attested,
and an empty table means nothing is out of policy on the devices that
reported, not that every device is in policy.

## What the page shows

- **Set up compliance.** Shown only when every setting below was read and none
  is configured. It lists each default with a checkbox; nothing is saved until
  **Apply** is pressed. With the device fleet the defaults are Warn on
  unapproved extensions and onboarding required within 7 days; without it,
  Block extensions marked Unapproved. Budget limits and tool rules are not
  defaulted.
- **Policy settings.** One row per check the Overview Compliance card
  evaluates, each with its current setting and, for permitted roles, a
  control. Each row saves through the API its own page uses:
  - *Unapproved extensions*: **Record** (listed only), **Warn** (the device
    fleet `unapproved_extension` rule opens a finding and notifies) or
    **Block** (`deny_unapproved_at_runtime`: the Preloop approval hook denies
    calls to it). Other Extensions tab restrictions are kept. When the fleet
    rule cannot be read the mode shows as unknown. Needs `manage_agents`;
    Warn also needs `manage_device_fleet`.
  - *Discovered agents must be onboarded*: the fleet `discovered_not_onboarded`
    rule, with its days and what happens if not (`manage_device_fleet`).
  - *Runner policy*: the account requirement, optional, required or forbidden
    (`manage_policies`), with a link to role and team overrides.
  - *Budget limits*: a summary and the budget dialog (`manage_budgets`).
  - *Redaction* and *Policy blocks*: a summary and a link to the Policies page.
- **Summary.** Devices reporting, stale and never reported; agents onboarded
  and discovered but not onboarded; extensions approved, unapproved and not
  decided; open findings by reason.
- **Out of policy now.** One row per device and the people associated with it
  (or *Unassigned*), with the agents, extensions and reasons involved, when
  the oldest condition was first observed, the device's last report, and an
  **Open** link to the finding on the [Device fleet](device-fleet.md) page.
  Rows are sorted oldest first and filter by person, device, agent and reason.
  Each extension carries inline **Approve**, **Mark unapproved** or **Approve
  this content** (pins the reported hash), behind a confirmation. A version
  outside its constraint offers **Mark unapproved**; editing the constraint
  stays on the Extensions tab.
- **Discovered agents.** Agents found on a device and not onboarded, with a
  copyable onboard command and **Ignore** (audited, `manage_agents`). Without
  the device fleet this list also holds the extensions marked Unapproved that
  devices still report. A capped list says so and links to the full page.
- **Recent decisions.** Each approve, unapprove, bulk decision, pin and unpin,
  with who made it, the state it replaced and when. History starts when this
  page shipped; earlier decisions show only their current state on the
  Extensions dialog.
- **Export CSV.** The current register, with an `# Compliance register as of`
  line that records when it was taken.

## Editions

The summary of extensions and the decision history are part of every edition.
People, devices and open findings, Warn mode, required onboarding and runner
policy come from the device fleet and runner policy, which are part of Preloop
Cloud Team and Preloop Enterprise; without them, the page names what those
editions add in one line.

## API

| Route | Permission | Returns |
|---|---|---|
| `GET /api/v1/agents/discovery-extensions/state-counts` | `view_agents` | Present extension identities by account decision |
| `GET /api/v1/agents/extension-decisions?limit=` | `view_agents` | Recent decisions, newest first (at most 500) |
