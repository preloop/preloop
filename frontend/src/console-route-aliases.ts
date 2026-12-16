import { compilePath, normalizePath } from './router';
import type { Route, RouterLocation, RouterCommands } from './router';
import type { CapabilityRoute } from './lazy-routes';
import type { Capability } from './capabilities';
import { runtimeSessionPathRedirect } from './utils/runtime-session-route';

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

/** New paths that only redirect, keeping the query and the hash. */
function redirectAliases(): Route[] {
  return [
    {
      // The full session list stays at /console/runtime-sessions in phase 1;
      // a session's own path selects it there, with its position.
      path: 'sessions/:sessionId',
      action: (context: RouterLocation, commands: RouterCommands) =>
        commands.redirect(
          runtimeSessionPathRedirect(
            String(context.params.sessionId),
            context.search,
            context.hash
          )
        ),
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
  for (const alias of CONSOLE_ROUTE_ALIASES) {
    const compiled = compilePath(normalizePath(`/console/${alias.path}`));
    const match = compiled.pattern.exec(normalized);
    if (!match) continue;
    let legacy = `/console/${alias.legacy}`;
    compiled.keys.forEach((key, index) => {
      legacy = legacy.replace(`:${key}`, match[index + 1] ?? '');
    });
    return legacy;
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
      aliases.push({ ...route, path: alias.path });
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
