import { consoleHref } from '../../console-route-aliases';
import type { ConsoleRouteShape } from '../../components/console-route-skeleton';
import type { ConsoleReadCache } from '../../console-read-cache';
import {
  consoleSessionReady,
  currentConsoleSession,
  isHistoryTraversal,
  type ConsoleSession,
} from '../../console-session';
import { inAppDepth } from '../../utils/in-app-history';
import { randomUuid } from '../../utils/random-uuid';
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

export const REVIEW_PERMISSIONS = [
  'create_flows',
  'view_flows',
  'view_trackers',
  'view_organizations',
  'view_projects',
  'view_ai_models',
] as const;

export function flowsRoute({
  permissions,
}: Pick<FlowListSession, 'permissions'>): ConsoleRouteShape {
  const tabs = [
    { label: 'Flows', href: '/console/flows' },
    { label: 'Proposals', href: '/console/flows/proposals' },
  ];
  if (hasPermission(permissions, 'view_trackers'))
    tabs.push({ label: 'Trackers', href: '/console/trackers' });
  tabs.push({ label: 'Runners', href: '/console/settings/runners' });
  return {
    heading: 'Flows',
    singularNoun: 'flow',
    state: 'Choose what runs and when.',
    action: hasPermission(permissions, 'create_flows')
      ? { label: 'New flow', href: '/console/flows/new' }
      : undefined,
    tabs,
    tools: [
      ...(REVIEW_PERMISSIONS.every((permission) =>
        hasPermission(permissions, permission)
      )
        ? [{ label: 'Set up review', href: '/console/flows/new?setup=reviews' }]
        : []),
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

/** Use one opaque history key for the list anchor and its breadcrumb. */
export function flowListVisit(): string {
  if (history.state?.flowsVisit) return history.state.flowsVisit;
  const visit = randomUuid();
  history.replaceState({ ...history.state, flowsVisit: visit }, '');
  return visit;
}

const opened = new WeakMap<
  ConsoleReadCache,
  { id: string; visit: string; depth: number }
>();

/** Only a direct visit from this list can use Back for the breadcrumb. */
export function rememberFlow(
  cache: ConsoleReadCache,
  id: string,
  event: MouseEvent | KeyboardEvent
): void {
  if (
    cache.disposed ||
    event.ctrlKey ||
    event.metaKey ||
    event.shiftKey ||
    event.altKey
  )
    return;
  opened.set(cache, { id, visit: flowListVisit(), depth: inAppDepth() });
}

export function backToFlows(event: MouseEvent, id: string): void {
  const cache = currentConsoleSession()?.cache;
  const entry = cache && opened.get(cache);
  if (
    !entry ||
    entry.id !== id ||
    inAppDepth() !== entry.depth + 1 ||
    event.button !== 0 ||
    event.ctrlKey ||
    event.metaKey ||
    event.shiftKey ||
    event.altKey
  )
    return;
  event.preventDefault();
  history.back();
}

/** The frame's current session for the Flows list, or undefined when signed out. */
export function flowListSession(
  session: ConsoleSession | null = currentConsoleSession()
): FlowListSession | undefined {
  if (!session) return undefined;
  return {
    enabled: session.enabled,
    cache: session.cache,
    permissions: session.permissions,
    back:
      isHistoryTraversal() ||
      Boolean(
        history.state?.flowsVisit &&
        history.state.flowsVisit === opened.get(session.cache)?.visit
      ),
  };
}

/** As flowListSession, after the frame has resolved the person's choice. */
export async function resolvedFlowListSession(): Promise<
  FlowListSession | undefined
> {
  return flowListSession(await consoleSessionReady());
}

export function decisionRoute(
  proposals: boolean,
  permissions: string[] | null
): ConsoleRouteShape {
  return proposals
    ? {
        heading: 'Proposals',
        state: 'Review suggested changes before they affect a flow.',
        tabs: flowsRoute({ permissions }).tabs?.map((tab) => ({
          ...tab,
          href: consoleHref(tab.href),
        })),
        filters: ['Find a proposal', 'Status', 'Time', 'Group by flow'],
        columns: [{ label: 'Proposal' }, { label: 'Decision' }],
      }
    : {
        heading: 'Flow settings',
        crumbs: [{ label: 'Flows', href: '/console/flows' }],
        state: 'Only flows using the governor follow these checks.',
        reader: true,
        filters: ['Participating flows'],
      };
}
