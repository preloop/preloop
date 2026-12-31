# Linear tracker

In New or Classic, open **Trackers → Add tracker**, choose **Linear** and
enter a dedicated Linear API key with read access to the intended teams.
Preloop uses the key only at Linear's GraphQL endpoint. This tracker cannot
write to Linear. Connecting or disconnecting it leaves each member's Linear
MCP sign-in alone.

Select the teams and projects you want. A team appears as an organization.
Select **Issues without a project** to include its backlog outside projects.
Select each participating team separately for a shared project.

The first sync imports issue keys, state, labels, team, assignee, attachment
links and provider timestamps. Scheduled polling checks for updates since the
last successful project scan. Use **Sync** to refresh all selected issues.

For faster updates, edit the saved tracker and expand **Optional signed
webhook**. In Linear's webhook settings, add the displayed HTTPS URL and
subscribe to issue and attachment events for the selected teams. Copy the
signing secret into the tracker and save. Use a unique secret per tracker.
Preloop verifies the raw body and signed timestamp. Keep the server clock
synchronized. A delivery only requests a refresh. Preloop reads issue data
from Linear using the tracker's key and selection.

Preloop combines deliveries for the same tracker and starts webhook scans
at least a minute apart. Changes that arrive during a scan get one follow-up.
When all deliveries identify the same selected team, Preloop checks that
team's projects. Otherwise it checks the full selection. If Linear reports
an exhausted quota, pending webhook updates wait for the reset. The first
import and **Sync** bypass the webhook timer. Scheduled polling continues
if delivery fails.

The tracker reads the latest issue state without importing historical
transitions. When an issue moves between selected projects or into a
selected team backlog, its existing record follows it. After **Sync** reads
a complete project, Preloop marks missing issues as **removed**. This
includes deleted issues and issues moved outside the selection. They leave
the open count without receiving a completion date. Incremental and failed
reads never mark issues as removed. A later sync can restore the record.

For issue lookup, use the key after sync. Shared lookup cannot fetch missing
Linear issues on demand or resolve Linear issue URLs. A team key alone does
not identify a selected project or workspace. If an issue is missing, check
the team and project selection and use **Sync**.
