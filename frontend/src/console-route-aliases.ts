import { compilePath, normalizePath } from './router';
import { personalAccessRequest } from './access-request-route';
import type { Route, RouterLocation, RouterCommands } from './router';
import type { CapabilityRoute } from './lazy-routes';
import type { Capability } from './capabilities';
import {
  classicInboxTarget,
  isClassicConsoleKnown,
  isNewConsole,
  isNewHomePage,
} from './utils/console-preferences';
import { legacySessionReader } from './utils/runtime-session-route';

/**
 * One page of today's console at its path in the new navigation.
 *
 * Both paths resolve to the same component, with the same guard, loader and
 * parameter names, through phases 1 to 3 of the console rebuild. Links in
 * email, chat and docs keep working and the old frame keeps its active
 * states. Paths are relative to `/console`.
 */
export interface ConsoleRouteAlias {
  /** Path of today, relative to `/console`. */
  legacy: string;
  /** Path in the new navigation, relative to `/console`. */
  path: string;
  /** Component both paths mount. */
  component: string;
  /** Present when the legacy route registers only with a capability. */
  capability?: Capability;
  /** The existing host panel addressed by this path. */
  panel?: string;
}

/**
 * Every moved page. The order is the match order: static children come
 * before a sibling parameter, so `flows/trackers/issues` is never read as a
 * tracker id and `sessions/worker-results` never as a session id.
 */
export const CONSOLE_ROUTE_ALIASES: readonly ConsoleRouteAlias[] = [
  // Inbox
  { legacy: 'attention', path: 'inbox', component: 'attention-view' },
  {
    legacy: 'approvals',
    path: 'inbox/approvals',
    component: 'approvals-view',
  },
  {
    legacy: 'approval/:requestId',
    path: 'approvals/:requestId',
    component: 'approval-view',
  },
  // Panels that share a component with another page. Their host still
  // owns its permissions, data and dialogs in both frames.
  {
    legacy: 'agents',
    path: 'agents/extensions',
    component: 'agents-view',
    panel: 'extensions',
  },
  {
    legacy: 'tools',
    path: 'agents/connections',
    component: 'tools-view',
    panel: 'clients',
  },
  {
    legacy: 'tools',
    path: 'tools/native',
    component: 'tools-view',
    panel: 'native',
  },
  {
    legacy: 'tools',
    path: 'tools/tool-sets',
    component: 'tools-view',
    panel: 'tool-sets',
  },
  {
    legacy: 'tools',
    path: 'inbox/approval-routes',
    component: 'tools-view',
    panel: 'workflows',
  },
  {
    legacy: 'policies',
    path: 'rules/sensitive-data',
    component: 'policies-view',
    panel: 'sensitive-data',
  },
  {
    legacy: 'policies',
    path: 'rules/policy-file',
    component: 'policies-view',
    panel: 'files',
  },
  {
    legacy: 'policies',
    path: 'rules/tools-seen',
    component: 'policies-view',
    panel: 'tools-seen',
  },
  {
    legacy: 'policies',
    path: 'rules/access-rules',
    component: 'policies-view',
    panel: 'access-rules',
  },
  {
    legacy: 'policies',
    path: 'rules/governance',
    component: 'policies-view',
    panel: 'governance',
  },
  {
    legacy: 'cost/spend',
    path: 'spend/budgets',
    component: 'cost-view',
    panel: 'budgets',
  },
  {
    legacy: 'cost/spend',
    path: 'spend/pricing',
    component: 'cost-view',
    panel: 'pricing',
  },
  {
    legacy: 'cost/spend',
    path: 'spend/breakdowns',
    component: 'cost-view',
    panel: 'breakdowns',
  },
  {
    legacy: 'cost/spend',
    path: 'spend/imports',
    component: 'cost-view',
    panel: 'imports',
  },
  // Who
  {
    legacy: 'settings/ci-identities',
    path: 'agents/connections/ci',
    component: 'ci-identities-view',
  },
  {
    legacy:
      'settings/compliance/extensions/:agentKind/:extensionKind/:extensionId',
    path: 'agents/extensions/:agentKind/:extensionKind/:extensionId',
    component: 'extension-detail-view',
  },
  {
    legacy: 'settings/users',
    path: 'people',
    component: 'user-management-view',
  },
  {
    legacy: 'settings/teams',
    path: 'people/teams',
    component: 'team-management-view',
  },
  {
    legacy: 'settings/invitations',
    path: 'people/invitations',
    component: 'invitation-management-view',
  },
  {
    legacy: 'settings/access-grants',
    path: 'people/access',
    component: 'access-grants-view',
    capability: 'account_hierarchy',
  },
  {
    legacy: 'settings/roles',
    path: 'people/roles',
    component: 'roles-view',
  },
  {
    legacy: 'settings/users/:userId',
    path: 'people/:userId',
    component: 'user-detail-view',
  },
  {
    legacy: 'settings/device-fleet',
    path: 'devices',
    component: 'device-fleet-view',
    capability: 'fleet_coverage',
  },
  {
    legacy: 'settings/compliance/devices/:fingerprint',
    path: 'devices/:fingerprint',
    component: 'compliance-device-view',
  },
  // May use
  {
    legacy: 'ai-models',
    path: 'models/providers',
    component: 'ai-models-view',
    panel: 'providers',
  },
  { legacy: 'ai-models', path: 'models', component: 'ai-models-view' },
  {
    legacy: 'ai-models/:modelId',
    path: 'models/:modelId',
    component: 'ai-model-detail-view',
  },
  { legacy: 'policies', path: 'rules', component: 'policies-view' },
  { legacy: 'rule-editor', path: 'rules/edit', component: 'tool-rule-page' },
  // Work
  {
    legacy: 'trackers',
    path: 'flows/trackers',
    component: 'trackers-view',
  },
  {
    legacy: 'issues',
    path: 'flows/trackers/issues',
    component: 'issues-view',
  },
  {
    legacy: 'issues/compliance',
    path: 'flows/trackers/issues/compliance',
    component: 'issues-compliance-view',
  },
  {
    legacy: 'issues/dependencies',
    path: 'flows/trackers/issues/dependencies',
    component: 'issues-dependencies-view',
  },
  {
    legacy: 'trackers/:trackerId/issues/:issueId',
    path: 'flows/trackers/:trackerId/issues/:issueId',
    component: 'tracker-issue-view',
  },
  {
    legacy: 'trackers/:trackerId',
    path: 'flows/trackers/:trackerId',
    component: 'tracker-detail-view',
  },
  {
    legacy: 'settings/runners',
    path: 'flows/runners',
    component: 'runners-view',
  },
  {
    legacy: 'settings/flows',
    path: 'flows/settings',
    component: 'flows-settings-view',
  },
  {
    legacy: 'flows/executions',
    path: 'runs',
    component: 'flow-executions-view',
  },
  {
    legacy: 'flows/executions/:executionId',
    path: 'runs/:executionId',
    component: 'flow-execution-view',
  },
  {
    legacy: 'worker-results',
    path: 'sessions/worker-results',
    component: 'worker-results-view',
  },
  // Record
  {
    legacy: 'artifacts',
    path: 'audit/artifacts',
    component: 'artifacts-view',
  },
  {
    legacy: 'settings/records',
    path: 'audit/records',
    component: 'records-view',
  },
  {
    legacy: 'cost/allowance',
    path: 'spend/allowance',
    component: 'allowance-view',
  },
  { legacy: 'cost/spend', path: 'spend', component: 'cost-view' },
  {
    legacy: 'cost/gateway',
    path: 'spend/gateway',
    component: 'api-usage-view',
  },
  {
    legacy: 'delivery-reports',
    path: 'reports/delivery',
    component: 'delivery-reports-view',
  },
  {
    legacy: 'delivery-reports/:reportId',
    path: 'reports/delivery/:reportId',
    component: 'delivery-report-view',
  },
  {
    legacy: 'settings/compliance',
    path: 'reports/compliance',
    component: 'compliance-view',
  },
  {
    legacy: 'governance/findings/:findingId',
    path: 'reports/weekly-review/findings/:findingId',
    component: 'governance-view',
    capability: 'governance_review',
  },
  {
    legacy: 'governance',
    path: 'reports/weekly-review',
    component: 'governance-view',
    capability: 'governance_review',
  },
  // Foot and Settings
  {
    legacy: 'settings/emergency',
    path: 'emergency',
    component: 'emergency-view',
  },
  {
    legacy: 'settings/plan',
    path: 'settings/account/plan',
    component: 'plan-view',
  },
  {
    legacy: 'settings/claude-organization',
    path: 'settings/account/claude-organization',
    component: 'claude-organization-view',
  },
  {
    legacy: 'settings/subscriptions',
    path: 'settings/account/subscriptions',
    component: 'subscriptions-view',
  },
  {
    legacy: 'settings/subaccounts',
    path: 'settings/account/subaccounts',
    component: 'subaccounts-view',
    capability: 'account_hierarchy',
  },
  {
    legacy: 'settings/profile',
    path: 'settings/personal',
    component: 'profile-view',
  },
  {
    legacy: 'settings/profile',
    path: 'settings/personal/profile',
    component: 'profile-view',
  },
  {
    legacy: 'settings/my-access',
    path: 'settings/personal/access',
    component: 'my-access-view',
  },
  {
    legacy: 'settings/security',
    path: 'settings/personal/security',
    component: 'security-view',
  },
  {
    legacy: 'settings/appearance',
    path: 'settings/personal/appearance',
    component: 'appearance-view',
  },
  {
    legacy: 'settings/notification-preferences',
    path: 'settings/personal/notifications',
    component: 'notification-preferences-view',
  },
  {
    legacy: 'settings/api-keys',
    path: 'settings/integrations',
    component: 'api-keys-view',
  },
  {
    legacy: 'settings/api-keys',
    path: 'settings/integrations/api-keys',
    component: 'api-keys-view',
  },
  {
    legacy: 'settings/api-keys/:keyId',
    path: 'settings/integrations/api-keys/:keyId',
    component: 'api-key-view',
  },
  {
    legacy: 'settings/webhooks',
    path: 'settings/integrations/webhooks',
    component: 'webhooks-view',
  },
  {
    legacy: 'settings/inference-hooks',
    path: 'settings/integrations/inference-hooks',
    component: 'inference-hooks-view',
    capability: 'anthropic_inference_hooks',
  },
  {
    legacy: 'settings/chat',
    path: 'settings/integrations/chat',
    component: 'chat-connections-view',
    capability: 'chat_connections',
  },
];

// Compile once. The shell checks the active route for every sidebar link,
// and lists can render hundreds of hrefs in one update.
const matchers = CONSOLE_ROUTE_ALIASES.map((alias) => ({
  alias,
  forward: compilePath('/console/' + alias.path),
  reverse: compilePath('/console/' + alias.legacy),
}));

function substitute(
  path: string,
  keys: string[],
  match: RegExpExecArray
): string {
  return (
    '/console/' +
    path.replace(/:(\w+)/g, (_, key: string) => match[keys.indexOf(key) + 1]!)
  );
}

/** Only the Tools directories own explicit setup links, even with an old tab. */
export function toolsSetup(
  params: URLSearchParams,
  path = '/console/tools'
): '' | 'mcp' | 'access' {
  if (!/^\/console\/tools(?:\/tool-sets)?\/?$/.test(path)) return '';
  const setup = params.get('setup');
  return setup === 'mcp' || setup === 'access' ? setup : '';
}

/** Resolve both literal panel paths and old query links without changing history. */
export function consolePanel(
  pathname: string,
  params: URLSearchParams
): string | undefined {
  const path = normalizePath(pathname);
  const setup = toolsSetup(params, path);
  if (setup) return setup === 'access' ? 'tool-sets' : 'mcp';
  const pinned = CONSOLE_ROUTE_ALIASES.find(
    (a) => a.panel && '/console/' + a.path === path
  );
  if (pinned) return pinned.panel;
  if (path === '/console/agents') return params.get('section') ?? undefined;
  if (path === '/console/tools' && params.has('edit_workflow'))
    return 'workflows';
  if (path === '/console/spend' || path === '/console/cost/spend')
    return (
      params.get('panel') ??
      // Only the breakdowns answer for a tab, a provider or another account.
      (['tab', 'provider', 'account_id'].some((key) => params.has(key))
        ? 'breakdowns'
        : undefined)
    );
  return params.get('tab') ?? undefined;
}

/**
 * The page that took over a part of the old Spend page, for a link that still
 * names the part in its query. Undefined when the address is already right.
 */
export function spendPartTarget(
  pathname: string,
  search: string,
  hash: string
): string | undefined {
  const path = normalizePath(pathname);
  if (!['/console/spend', '/console/cost/spend'].includes(path)) return;
  const params = new URLSearchParams(search);
  // A link to the pricing card means pricing, whatever tab it also names.
  const part =
    params.get('panel') ??
    (hash.startsWith('#panel-pricing')
      ? 'pricing'
      : (consolePanel(pathname, params) ??
        (hash.startsWith('#panel-') ? 'breakdowns' : undefined)));
  const target = 'spend/' + part;
  if (!CONSOLE_ROUTE_ALIASES.some((a) => a.panel && a.path === target)) return;
  params.delete('panel');
  const query = params.toString();
  return '/console/' + target + (query ? '?' + query : '') + hash;
}
export const approvalRouteTabs = [
  { label: 'Requests', href: '/console/inbox' },
  { label: 'Routed to me', href: '/console/inbox?routed=me' },
  { label: 'Problems', href: '/console/inbox?tab=problems' },
  { label: 'Decided', href: '/console/inbox?state=decided' },
  { label: 'Approval routes', href: '/console/inbox/approval-routes' },
];

// Redirect-only bookmarks have no reusable route of their own.
const previousDestinations: Readonly<Record<string, string>> = {
  '/console/runners': '/console/flows/runners',
  '/console/flow-executions': '/console/runs',
  '/console/cost': '/console/spend',
  '/console/api-usage': '/console/spend/gateway',
  '/console/pricing': '/console/settings/account/plan',
  '/console/issues/duplicates': '/console/flows/trackers/issues',
  '/console/issues/assignments': '/console/flows/trackers/issues',
  '/console/runtime-sessions': '/console/sessions',
};

/** Build an in-console link. External URLs and the previous frame are untouched. */
export function consoleHref(href: string): string {
  if (!href.startsWith('/console/') || !isNewConsole()) return href;
  const end = href.search(/[?#]/);
  const path = end < 0 ? href : href.slice(0, end);
  const rest = href.slice(path.length);
  const destination = previousDestinations[path];
  if (destination) return destination + rest;
  if (path.startsWith('/console/runtime-sessions/'))
    return href.replace('/runtime-sessions/', '/sessions/');
  if (
    path === '/console/cost/by-issue' ||
    path === '/console/cost/work-items'
  ) {
    const url = new URL(href, window.location.origin);
    url.searchParams.set(
      'tab',
      path.endsWith('by-issue') ? 'issues' : 'work-items'
    );
    return '/console/spend/breakdowns' + url.search + url.hash;
  }
  const params = rest.startsWith('?')
    ? new URLSearchParams(rest.split('#', 1)[0])
    : undefined;
  if (params && toolsSetup(params, path)) return href;
  const panel = params && consolePanel(path, params);
  for (const { alias, reverse } of matchers) {
    if (alias.panel && alias.panel !== panel) continue;
    if (
      alias.path === 'settings/integrations' ||
      alias.path === 'settings/personal'
    )
      continue;
    const match = reverse.pattern.exec(path);
    if (match) return substitute(alias.path, reverse.keys, match) + rest;
  }
  return href;
}

/** New-only pages fall back to their classic host after identity resolves. */
export function classicConsoleTarget(
  pathname: string,
  search: string,
  canViewUsers: boolean
): string | undefined {
  if (isNewHomePage(pathname)) return '/console';
  switch (normalizePath(pathname)) {
    case '/console/inbox':
      return classicInboxTarget(search);
    case '/console/inbox/approvals':
      // The alias already has a classic leaf. Redirect only if access changed.
      return classicInboxTarget(search, true) === '/console/inbox'
        ? '/console/inbox'
        : undefined;
    case '/console/people/roles':
    case '/console/settings/roles':
      // The authorized Classic leaf opens the role catalogue.
      return canViewUsers ? undefined : '/console';
  }
}

/** Canonicalize directory bookmarks after the frame and route gates resolve. */
export function directoryAliasTarget(
  path: string,
  search: string,
  hash: string
): string | undefined {
  if (
    !isNewConsole() ||
    (path !== '/console/tools' &&
      !/^\/console\/settings\/(users|teams|roles|invitations|access-grants|ci-identities)\/?$/.test(
        path
      ))
  )
    return;
  const params = new URLSearchParams(search);
  if (params.get('classic') === '1') return;
  if (
    path === '/console/tools' &&
    (consolePanel(path, params) !== 'clients' ||
      params.has('setup') ||
      params.has('editor'))
  )
    return;
  if (path.endsWith('/users') && params.has('user')) return;
  if (path.endsWith('/invitations') && params.has('tab')) return;
  const href = path + search + hash;
  const target = consoleHref(href);
  return target === href ? undefined : target;
}

/** New paths that only redirect, keeping the query and the hash. */
function redirectAliases(): Route[] {
  return [
    {
      path: 'rules/approval-workflows',
      action: (context, commands) =>
        commands.redirect(
          '/console/inbox/approval-routes' + context.search + context.hash
        ),
    },
    {
      path: 'tools',
      matchesSearch: (params) =>
        consolePanel('/console/tools', params) === 'workflows',
      action: (context, commands) =>
        commands.redirect(
          '/console/inbox/approval-routes' + context.search + context.hash
        ),
    },
    {
      // The session case. With the new console off it hands the address to
      // today's reader, keeping the position and the fragment.
      path: 'sessions/:sessionId',
      component: 'session-case-view',
      // Redirect at once only when the person's choice is known to be the
      // old frame. On a cold load the case waits for the choice itself.
      action: (context: RouterLocation, commands: RouterCommands) =>
        isClassicConsoleKnown()
          ? commands.redirect(
              legacySessionReader(
                String(context.params.sessionId),
                context.search,
                context.hash
              )
            )
          : undefined,
    },
  ];
}

/**
 * The path a new address stands for today, for permission gates and the old
 * frame's active link. A path that is not an alias comes back unchanged.
 * Query and hash are not part of the input or the result.
 */
export function legacyConsolePath(pathname: string): string {
  const normalized = normalizePath(pathname);
  for (const { alias, forward } of matchers) {
    const match = forward.pattern.exec(normalized);
    if (match) return substitute(alias.legacy, forward.keys, match);
  }
  if (/^\/console\/sessions\/[^/]+$/.test(normalized)) {
    return normalized.replace(
      /^\/console\/sessions\//,
      '/console/runtime-sessions/'
    );
  }
  return normalized;
}

/** Capability routes for the new paths, registered beside their originals. */
export function capabilityAliasRoutes(
  table: readonly CapabilityRoute[]
): CapabilityRoute[] {
  const aliases: CapabilityRoute[] = [];
  for (const alias of CONSOLE_ROUTE_ALIASES) {
    if (!alias.capability) continue;
    const original = table.find(
      (route) =>
        route.path === alias.legacy && route.capability === alias.capability
    );
    if (!original) continue;
    aliases.push({
      capability: original.capability,
      path: alias.path,
      component: original.component,
    });
  }
  return aliases;
}

/**
 * Prepend the new paths to the console's child routes.
 *
 * Each alias copies the legacy route object (its guard, its component, its
 * loader once `withLazyRoutes` runs) under the new path, so the same element
 * and parameters come up on both. A capability alias has no legacy route in
 * the static table when the capability's route is the only one; the gate
 * adds it ahead of these, and without the capability the new path falls to
 * the in-shell not-found page like the old one does. The local wildcard stays
 * last because the aliases are added in front.
 */
export function withConsoleAliases(children: readonly Route[]): Route[] {
  const byPath = new Map<string, Route>();
  const index = (routes: readonly Route[], prefix: string): void => {
    for (const route of routes) {
      const full = normalizePath(`${prefix}/${route.path}`).replace(/^\//, '');
      if (route.children?.length) index(route.children, full);
      else if (!byPath.has(full)) byPath.set(full, route);
    }
  };
  index(children, '');
  const aliases: Route[] = [];
  for (const alias of CONSOLE_ROUTE_ALIASES) {
    const legacy = byPath.get(alias.legacy);
    if (legacy) {
      const { children: _children, ...route } = legacy;
      if (alias.path === 'people/:userId') {
        // Literal paths match before decoding. An encoded spelling of
        // "roles" must reach the same host, never a person lookup.
        route.action = (context, commands) =>
          context.params.userId === 'roles'
            ? commands.redirect(
                '/console/people/roles' + context.search + context.hash
              )
            : legacy.action?.(context, commands);
      }
      aliases.push({ ...route, path: alias.path });
      if (alias.path === 'people/roles') {
        // Keep the guarded catalogue ahead of the person wildcard too.
        const catalogue = children.find(
          (child) => child.component === 'classic-roles-view'
        );
        if (catalogue) aliases.push({ ...catalogue, path: alias.path });
      }
    } else if (alias.path === 'people/access') {
      // The hierarchy adapter is optional. Refused calls always have a return path.
      const access = {
        component: alias.component,
        load: () => import('./views/authed/hierarchy/access-grants-view'),
      };
      aliases.push({ ...access, path: alias.path });
      aliases.push({
        ...access,
        path: alias.legacy,
        matchesSearch: (params) =>
          isNewConsole() && !!personalAccessRequest(params),
      });
    } else if (alias.capability) {
      // Without the capability, keep the address from being read as a
      // parameter of a sibling (people/access as a person id): it is a page
      // this deployment does not serve.
      aliases.push({ path: alias.path, component: 'not-found-view' });
    }
  }
  return [...aliases, ...redirectAliases(), ...children];
}

/** True when a pathname resolves through a new-navigation alias. */
export function isConsoleAliasPath(pathname: string): boolean {
  return legacyConsolePath(pathname) !== normalizePath(pathname);
}
