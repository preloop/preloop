import type { ConsoleRouteShape } from '../../components/console-route-skeleton';
import type { ConsoleReadCache } from '../../console-read-cache';
import { hasPermission } from '../../permissions';

/** Passed by the authenticated host before connection, never read from a URL. */
export interface FlowListSession {
  enabled: boolean;
  cache: ConsoleReadCache;
  permissions: string[] | null;
  back?: boolean;
  /** The outlet already animated the import placeholder. */
  transitioned?: boolean;
}

export function flowsRoute({
  permissions,
}: FlowListSession): ConsoleRouteShape {
  const tabs = [
    { label: 'Flows', href: '/console/flows' },
    { label: 'Proposals', href: '/console/flows/proposals' },
  ];
  if (hasPermission(permissions, 'view_trackers'))
    tabs.push({ label: 'Trackers', href: '/console/trackers' });
  tabs.push({ label: 'Runners', href: '/console/settings/runners' });
  return {
    heading: 'Flows',
    state: 'Choose what runs and when.',
    action: hasPermission(permissions, 'create_flows')
      ? { label: 'New flow', href: '/console/flows/new' }
      : undefined,
    tabs,
    tools: [
      { label: 'Runs', href: '/console/flows/executions' },
      { label: 'Flow settings', href: '/console/settings/flows' },
    ],
    columns: [
      { label: 'Name' },
      { label: 'State' },
      { label: 'Trigger' },
      { label: 'Last run' },
      { label: 'Runs', numeric: true },
    ],
  };
}
