# Review audit events

The **All events** page is the account-wide audit timeline. It lists governed
tool calls, approval decisions, policy outcomes, gateway requests, sign-ins and
configuration changes, each with its outcome and time.

All events is part of every edition: Preloop, Preloop Cloud and Preloop
Enterprise.

## Open the timeline

1. In the console sidebar, open **Audit**.
2. Click **All events**.

![The Audit timeline with tool calls, approvals and sign-ins](../assets/screenshots/guide/audit.png)

The page opens at `/console/audit`. Its title is **Audit timeline**. The
header shows how many events match and a **LIVE** badge. New events appear
without a reload.

You need the View Audit Logs permission (`view_audit_logs`). Without it the
link is hidden and the page shows a permission message.

In the New console, an MCP client signed in by a member appears as
**Notebook, signed in as Jane Doe**. The actor uses the member’s current
display name when available. Search or enter either name in **Actor** or
**Agent** to find those calls. The client does not need to be an enrolled
agent. Open a row to distinguish the caller from the person who approved it.

Evidence exports use the same actor label. A display name change leaves
the recorded details and integrity hashes intact. Older events without a
recorded client name still show the available actor.

## Filter the events

Use the filter bar above the timeline. Filters combine.

| Filter | What it does |
| --- | --- |
| **Tool** | Searches by tool name. The list updates when you stop typing, or press Enter. |
| **Event type** | Picks one or more kinds of event. See the list below. |
| **Outcome** | Picks one or more results, such as **Allowed**, **Blocked by policy**, **Approval required**, **Failed**, **Budget denied** or **Model not allowed**. |
| **From date (UTC)** and **Through date (UTC)** | Limits the timeline to a date range. Both dates are in UTC. |
| **Min cost ($)** and **Max cost ($)** | Limits the timeline to events within a cost range. |

Click **Clear** to remove every filter. If nothing matches, the page says
**No events match these filters.** with a **Clear filters** button.

The **Event type** list has these options:

- Tool calls
- Session searches
- Sign-ins
- Integrity verifications
- Approval decisions (approved, denied and expired requests)
- Gateway requests
- Sessions started, Sessions updated and Sessions ended
- Stopped keys still tried (the first refused attempt with each stopped key)
- Tool enabled or disabled, Rule changes, Approval route changes, MCP
  server changes, Tracker changes and Flow changes

Filters are saved in the page address. You can bookmark a filtered view or
send it to a teammate. For example, this address shows tool calls and gateway
requests:

```text
https://preloop.example.com/console/audit?event_type=tool_call&event_type=model_gateway_request
```

## Share one event

Each event row has a copy link button. The link opens the timeline with that
event in focus, so a reviewer lands on the exact row.

## Create a rule from a tool call

Expand a tool call in Classic or open **Show details** in the new console.
Select **Create a rule from this call** to start a draft with that call's
arguments. Use **All events** in the editor to return to your filtered timeline.

The action requires View Audit Logs (`view_audit_logs`) and Manage Tools
(`manage_tools`). To save a rule directly, you also need Manage Policies
(`manage_policies`) and View Approvals (`view_approvals`). If you can view
tools and policies but cannot manage policies, the editor opens a proposal.

If the arguments were redacted, held, stored only by reference or are missing,
the event explains why the call cannot start a rule. It also explains when
your role lacks access to the editor.

## Check that the log is intact

When the audit chain is turned on, a strip above the filters shows the sealed
state of the log. Click **Verify** to open
[Records](records.md#check-audit-integrity), where you can verify the hash
chain.

From a terminal you can run the same check with the CLI:

```bash
preloop audit verify
```

## Download DORA exports

Two buttons in the page header download CSV files:

- **Asset register** lists agents, tools, MCP servers, models, providers and
  runner hosts, with owners and attached policies.
- **Incident candidates** lists failures, halts, denies and budget stops. It
  uses the From and Through dates you set. With no start date it covers the
  last 30 days.

See [DORA agent slice](dora-agent-slice.md) for what each file contains.

## Related pages

- [Records](records.md): integrity, retention, legal holds and signed exports.
- [Session search audit](session-search-audit.md)
- [Roles and permissions](users/roles.md)
