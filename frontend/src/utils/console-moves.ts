import type { Capability } from '../capabilities';
import { getNavigation, type NavigationEntry } from './console-preferences';

export interface ConsoleMove {
  was: string;
  now: string;
  href: string;
  entry: NavigationEntry;
  child: string;
  /** Set up on this server only: a capability it reports, or CI sign-in. */
  needs?: Capability | 'ci';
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
    was: 'Tools, MCP clients',
    now: 'Agents, Connections',
    href: '/console/agents/connections',
    entry: 'agents',
    child: 'agents',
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
    was: 'Audit, Session explorer',
    now: 'Sessions',
    href: '/console/sessions',
    entry: 'sessions',
    child: 'sessions',
  },
  {
    was: 'Audit, Weekly review',
    now: 'Reports, Weekly review',
    href: '/console/reports/weekly-review',
    entry: 'reports',
    child: 'weekly',
  },
  {
    was: 'Audit, Artifacts',
    now: 'Audit log, Artifacts',
    href: '/console/audit/artifacts',
    entry: 'audit',
    child: 'artifacts',
  },
  {
    was: 'Settings, Users, Roles, Teams and Invitations',
    now: 'People',
    href: '/console/people',
    entry: 'people',
    child: 'members',
  },
  {
    was: 'Settings, Access grants',
    now: 'People, Access',
    href: '/console/people/access',
    entry: 'people',
    child: 'grants',
  },
  {
    was: 'Settings, Device fleet',
    now: 'Devices',
    href: '/console/devices',
    entry: 'devices',
    child: 'devices',
  },
  {
    was: 'Settings, Compliance',
    now: 'Reports, Compliance',
    href: '/console/reports/compliance',
    entry: 'reports',
    child: 'compliance',
  },
  {
    was: 'Settings, CI identities',
    now: 'Agents, Connections, CI identities',
    href: '/console/agents/connections/ci',
    entry: 'agents',
    child: 'agents',
    needs: 'ci',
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
    was: 'Settings, Flows',
    now: 'Flows, Flow settings',
    href: '/console/flows/settings',
    entry: 'flows',
    child: 'runners',
  },
  {
    was: 'Settings, Chat connections',
    now: 'Settings, Integrations, Chat connections',
    href: '/console/settings/integrations/chat',
    entry: 'settings',
    child: 'personal',
    needs: 'chat_connections',
  },
  {
    was: 'Settings, Inference hooks',
    now: 'Settings, Integrations, Inference hooks',
    href: '/console/settings/integrations/inference-hooks',
    entry: 'settings',
    child: 'account',
    needs: 'anthropic_inference_hooks',
  },
  {
    was: 'Audit, Delivery reports',
    now: 'Reports, Delivery',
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

/** The moves this person can follow, given what this server is set up for. */
export function consoleMoves(
  ready: ReadonlySet<string> = new Set()
): ConsoleMove[] {
  const children = getNavigation()?.children;
  return CONSOLE_MOVES.filter(
    (move) =>
      children?.[move.entry]?.includes(move.child) &&
      (!move.needs || ready.has(move.needs))
  );
}
