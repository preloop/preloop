import type { ConsoleRouteShape } from '../../components/console-route-skeleton';

// Keep the pre-import skeleton and the populated table in sync.
export const agentsRoute = {
  heading: 'Agents',
  state: 'Choose an agent to inspect its work, access and cost.',
  filters: ['Search agents', 'Filters', 'All states', 'Group by kind'],
  columns: [
    { label: 'Agent', sort: 'name' },
    { label: 'State', sort: 'state' },
    { label: 'Connections' },
    { label: 'Owner and device', sort: 'owner' },
    { label: 'Last seen', sort: 'seen' },
    { label: 'Cost · all time', numeric: true },
  ],
} satisfies ConsoleRouteShape;
export const connectionsRoute = {
  heading: 'Connections',
  state: 'See how apps reach the gateway and whose provider sign-in they use.',
  filters: ['Search connections', 'All types', 'Active', 'Last used'],
  columns: [
    { label: 'Connection', sort: 'name' },
    { label: 'State', sort: 'state' },
    { label: 'Agent or person', sort: 'subject' },
    { label: 'Authentication', sort: 'kind' },
    { label: 'Tool sets' },
    { label: 'Last used', sort: 'seen' },
  ],
} satisfies ConsoleRouteShape;
export const ciRoute = {
  heading: 'CI identities',
  state: 'Each build can use only its approved repository and flow.',
  filters: [
    'Search identity or repository',
    'All states',
    'All actions',
    'Key expiry',
  ],
  columns: [
    { label: 'Identity', sort: 'name' },
    { label: 'State', sort: 'state' },
    { label: 'Repository', sort: 'repository' },
    { label: 'Allowed actions' },
    { label: 'Flow' },
    { label: 'Key expiry', sort: 'expiry' },
  ],
} satisfies ConsoleRouteShape;
