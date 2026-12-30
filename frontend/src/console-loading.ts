/**
 * The router's loading renderer for the authenticated console. A person on
 * the new frame gets the page's own static skeleton (through the outlet
 * transition) where the route declares one; every other route and every
 * public page keeps today's route-loading.
 */
import { peopleShape, rolesShape } from './views/authed/people-routes';
import { hasPermission } from './permissions';
import { rulesRoute, toolsRoute } from './components/tools-route';
import { flowCreationRoute } from './views/authed/flow-creation-route';
import { flowDetailRoute } from './views/authed/flow-detail-route';
import { CHAIN_LABELS } from './case-labels';
import {
  plainRouteLoading,
  recoverMissingRoute,
} from './components/route-loading';
import {
  consoleLoadingRenderer,
  type ConsoleRouteShape,
} from './components/console-route-skeleton';
import { legacyConsolePath } from './console-route-aliases';
import { currentConsoleSession } from './console-session';
import { Router, type LoadingRenderer, type LoadingSlot } from './router';
import { sessionsShape, sessionsPath } from './views/authed/sessions-route';
import {
  agentsRoute,
  extensionsRoute,
  connectionsRoute,
  ciRoute,
} from './views/authed/agent-routes';
import { decisionRoute, flowsRoute } from './views/authed/flows-route';
import {
  devicesSection,
  devicesSectionShape,
  devicesShape,
  deviceShape,
} from './views/authed/device-routes';

export function trackerRoute(path: string): ConsoleRouteShape | undefined {
  const match =
    /^\/console\/(trackers|issues)(?:\/([^/]+)(?:\/issues\/[^/]+)?)?$/.exec(
      path
    );
  if (!match) return;
  if (match[1] === 'issues') {
    const base = '/console/flows/trackers/issues';
    const tabs = [
      { label: 'Similar issues', href: base },
      { label: 'Compliance', href: base + '/compliance' },
      { label: 'Dependencies', href: base + '/dependencies' },
    ];
    return {
      heading:
        match[2] === 'compliance'
          ? 'Issue compliance'
          : match[2] === 'dependencies'
            ? 'Issue dependencies'
            : 'Similar issues',
      tabs,
      columns: [{ label: 'Issue' }, { label: 'State' }],
    };
  }
  if (!match[2])
    return {
      heading: 'Trackers',
      columns: ['Connection', 'Hooks', 'Projects', 'Last sync'].map(
        (label) => ({ label })
      ),
    };
  if (path.includes('/issues/')) return { heading: 'Issue' };
  return {
    heading: 'Tracker',
    columns: [{ label: 'Projects' }, { label: 'Hooks' }],
  };
}

function opted(slot: LoadingSlot): LoadingRenderer | null {
  const session = currentConsoleSession();
  const path = slot.pathname;
  if (!session?.enabled || !path || slot.atOutlet) return null;
  const legacy = legacyConsolePath(path);
  if (
    /^\/console\/(agents|settings\/compliance)\/extensions\/[^/]+\/[^/]+\/[^/]+$/.test(
      path
    )
  ) {
    return consoleLoadingRenderer(
      () => ({
        heading: 'Extension',
        reader: true,
        tabs: ['Content', 'Devices', 'History'].map((label) => ({
          label,
          href: path + '?tab=' + label.toLowerCase(),
        })),
      }),
      () => Router.go(path + location.search + location.hash)
    );
  }
  const deviceSearch = new URLSearchParams(slot.search ?? '');
  if (
    hasPermission(session.permissions, 'view_agents') &&
    deviceSearch.get('classic') !== '1'
  ) {
    const fleet =
      path === '/console/devices' ||
      legacy === '/console/settings/device-fleet';
    // Roster, settings, Map, Last seen and a fleet device paint their own
    // heading, not the list's, before the module mounts.
    const section = fleet ? devicesSection(slot.search ?? '') : null;
    const devices = path === '/console/devices' && !section;
    const device = /^\/console\/devices\/[0-9a-f]{64}$/.test(path);
    if (devices || device || section)
      return consoleLoadingRenderer(
        () =>
          section
            ? devicesSectionShape(section, session.permissions)
            : devices
              ? devicesShape(session.permissions)
              : deviceShape(path),
        () => Router.go(path + (slot.search ?? '') + (slot.hash ?? ''))
      );
  }
  const directory =
    path === '/console/agents/extensions'
      ? extensionsRoute
      : path === '/console/agents'
        ? agentsRoute
        : path === '/console/agents/connections'
          ? connectionsRoute
          : legacy === '/console/settings/ci-identities'
            ? ciRoute
            : undefined;
  if (directory)
    return consoleLoadingRenderer(
      () => directory,
      () => Router.go(path + location.search + location.hash)
    );
  if (path === '/console' || path === '/console/') {
    return consoleLoadingRenderer(
      () => ({ heading: 'Home', chain: ['Needs you', 'Usage', 'Activity'] }),
      () => Router.go(path)
    );
  }
  if (legacy === '/console/artifacts') {
    return consoleLoadingRenderer(
      () => ({
        heading: 'Artifacts',
        filters: ['Search artifacts', 'Availability'],
        columns: [
          { label: 'File' },
          { label: 'Availability' },
          { label: 'Session' },
        ],
      }),
      () => Router.go(path)
    );
  }
  if (path === '/console/audit') {
    return consoleLoadingRenderer(
      () => ({
        heading: 'Audit log',
        state: 'Trace calls, decisions and changes in this account.',
        filters: ['Search audit log', 'Time range'],
        columns: [{ label: 'Event' }, { label: 'Actor' }, { label: 'Time' }],
      }),
      () => Router.go(path)
    );
  }
  if (path === '/console/audit/records') {
    return consoleLoadingRenderer(
      () => ({
        heading: 'Records',
        columns: [
          { label: 'Record class' },
          { label: 'State' },
          { label: 'Retention' },
        ],
      }),
      () => Router.go(path)
    );
  }
  if (legacy === '/console/attention' || legacy === '/console/approvals') {
    // With no transition, a resolved import would synchronously mount and
    // focus a temporary heading just before Inbox focuses its own heading.
    // An in-flight import still needs the immediate outlet skeleton.
    if (
      slot.moduleReady &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    )
      return null;
    return consoleLoadingRenderer(
      () => ({
        heading: 'Inbox',
        filters: ['Search Inbox', 'All kinds', '30d'],
        tabs: [
          { label: 'Waiting', href: '/console/inbox' },
          { label: 'Decided', href: '/console/inbox?state=decided' },
        ],
        columns: [{ label: 'Request' }, { label: 'State' }],
      }),
      () => Router.go(path)
    );
  }
  if (
    legacy === '/console/flows/executions' ||
    path === '/console/flow-executions'
  ) {
    return consoleLoadingRenderer(
      () => ({
        heading: 'Runs',
        current: 'Flow',
        action: {
          label: 'Review failures',
          href: '/console/runs?group=cause&status=failed',
        },
        tabs: ['Flow', 'Outcome', 'Cause'].map((label) => ({
          label,
          href: '/console/runs?group=' + label.toLowerCase(),
        })),
        filters: ['Find a flow or subject', 'Filters'],
        columns: ['Group', 'Runs', 'Latest subject', 'Estimated spend'].map(
          (label) => ({ label })
        ),
      }),
      () => Router.go(path)
    );
  }
  const kind = /^\/console\/approval\/[^/]+$/.test(legacy)
    ? 'approval'
    : /^\/console\/flows\/executions\/[^/]+$/.test(legacy)
      ? 'run'
      : undefined;
  if (kind)
    return consoleLoadingRenderer(
      () => ({
        heading: kind === 'run' ? 'Run' : 'Approval',
        chain: CHAIN_LABELS[kind],
      }),
      () => Router.go(path)
    );
  const tracker = trackerRoute(legacy);
  if (tracker)
    return consoleLoadingRenderer(
      () => tracker,
      () => Router.go(path)
    );
  if (
    /^\/console\/runtime-sessions\/[^/]+$/.test(legacy) &&
    !path.endsWith('/worker-results')
  ) {
    return consoleLoadingRenderer(
      () => ({ heading: 'Session', reader: true }),
      () => Router.go(path + location.search + location.hash)
    );
  }
  if (sessionsPath(path)) {
    // Fetch the collection alongside the route host. A failed import will
    // be retried by the host, which owns the in-place retry UI.
    void import('./views/authed/sessions-collection').catch(() => undefined);
    return consoleLoadingRenderer(
      () => sessionsShape,
      () => Router.go(path)
    );
  }
  if (
    legacy === '/console/flows/proposals' ||
    legacy === '/console/settings/flows'
  ) {
    return consoleLoadingRenderer(
      () => decisionRoute(legacy.endsWith('/proposals'), session.permissions),
      () => Router.go(path + location.search + location.hash)
    );
  }
  const search = slot.search ?? '';
  const people =
    path === '/console/people' || path === '/console/people/invitations';
  const directoryShape =
    !session.cache.disposed && hasPermission(session.permissions, 'view_users')
      ? people
        ? peopleShape(session.permissions, path.endsWith('/invitations'))
        : path === '/console/people/roles'
          ? rolesShape(session.permissions, false)
          : undefined
      : undefined;
  const shape =
    directoryShape ??
    (legacy === '/console/policies'
      ? rulesRoute(path, new URLSearchParams(search), session.permissions)
      : legacy === '/console/flows/new'
        ? flowCreationRoute(search, session.permissions)
        : legacy === '/console/tools'
          ? toolsRoute(
              path,
              new URLSearchParams(search),
              session.permissions,
              slot.hash
            )
          : /^\/console\/flows\/[^/]+$/.test(legacy)
            ? flowDetailRoute(path, search, session.permissions)
            : undefined);
  if (shape) {
    const renderer = consoleLoadingRenderer(
      () => shape,
      () => Router.go(path + search + (slot.hash ?? ''))
    );
    return {
      ...renderer,
      pending(target) {
        const stop = renderer.pending(target);
        const unsubscribe = session.cache.onDispose(stop);
        return () => {
          unsubscribe();
          stop();
        };
      },
    };
  }
  if (legacy !== '/console/flows') return null;
  return consoleLoadingRenderer(
    () => flowsRoute({ permissions: session.permissions }),
    () => Router.go(path)
  );
}

export const consoleRouteLoadingRenderer = recoverMissingRoute({
  pending(slot) {
    return (opted(slot) ?? plainRouteLoading).pending(slot);
  },
  failed(slot, error) {
    (opted(slot) ?? plainRouteLoading).failed(slot, error);
  },
});
