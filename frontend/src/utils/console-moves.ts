import { getNavigation, type NavigationEntry } from './console-preferences';

export interface ConsoleMove {
  was: string;
  now: string;
  href: string;
  entry: NavigationEntry;
  child: string;
}

/** Where the pages of Classic are in the new console, in the Classic order. */
export const CONSOLE_MOVES: readonly ConsoleMove[] = [
  {
    was: 'Overview',
    now: 'Home',
    href: '/console',
    entry: 'home',
    child: 'briefing',
  },
  {
    was: 'Attention and Approvals',
    now: 'Inbox',
    href: '/console/inbox',
    entry: 'inbox',
    child: 'attention',
  },
  {
    was: 'Flow executions',
    now: 'Runs',
    href: '/console/runs',
    entry: 'runs',
    child: 'runs',
  },
  {
    was: 'Trackers',
    now: 'Flows, Trackers',
    href: '/console/flows/trackers',
    entry: 'flows',
    child: 'trackers',
  },
  {
    was: 'Settings, Runners',
    now: 'Flows, Runners',
    href: '/console/flows/runners',
    entry: 'flows',
    child: 'runners',
  },
  {
    was: 'Cost',
    now: 'Spend',
    href: '/console/spend',
    entry: 'spend',
    child: 'spend',
  },
  {
    was: 'Cost, Gateway traffic',
    now: 'Spend, Gateway traffic',
    href: '/console/spend/gateway',
    entry: 'spend',
    child: 'spend',
  },
  {
    was: 'Audit, Artifacts',
    now: 'Audit log, Artifacts',
    href: '/console/audit/artifacts',
    entry: 'audit',
    child: 'artifacts',
  },
  {
    was: 'Settings, Users and Teams',
    now: 'People',
    href: '/console/people',
    entry: 'people',
    child: 'members',
  },
  {
    was: 'Settings, API keys',
    now: 'Settings, Integrations, API keys',
    href: '/console/settings/integrations/api-keys',
    entry: 'settings',
    child: 'personal',
  },
  {
    was: 'Settings, Webhooks',
    now: 'Settings, Integrations, Webhooks',
    href: '/console/settings/integrations/webhooks',
    entry: 'settings',
    child: 'account',
  },
  {
    was: 'Delivery reports',
    now: 'Reports',
    href: '/console/reports/delivery',
    entry: 'reports',
    child: 'delivery',
  },
  {
    was: 'Overview, Fleet map',
    now: 'Home, Map',
    href: '/console/map',
    entry: 'home',
    child: 'map',
  },
];

/** The moves this person can follow. */
export function consoleMoves(): ConsoleMove[] {
  const children = getNavigation()?.children;
  return CONSOLE_MOVES.filter((move) =>
    children?.[move.entry]?.includes(move.child)
  );
}
