import { mockApi, signInForTest } from './test-helpers/capability-api';
import { expect } from '@open-wc/testing';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from './utils/console-preferences';
import { Router, flattenRoutes, type Route } from './router';
import {
  CONSOLE_ROUTE_ALIASES,
  consoleHref,
  legacyConsolePath,
  directoryAliasTarget,
  withConsoleAliases,
} from './console-route-aliases';
import { consoleChildRoutes } from './components/lit-app';
import { CAPABILITY_ROUTES, CapabilityRouteGate } from './lazy-routes';
import type { CapabilitySet } from './capabilities';

/** A concrete address for a pattern: every `:param` becomes `<param>-1`. */
function sample(path: string): { url: string; params: Record<string, string> } {
  const params: Record<string, string> = {};
  const url = path.replace(/:([A-Za-z]+)/g, (_m, key: string) => {
    params[key] = `${key}-1`;
    return params[key]!;
  });
  return { url: `/console/${url}`, params };
}

function table(): Route[] {
  return [
    {
      path: '/console',
      component: 'console-shell',
      children: withConsoleAliases(consoleChildRoutes()),
    },
    { path: '(.*)', component: 'not-found-view' },
  ];
}

describe('console route aliases', () => {
  let outlet: HTMLElement;
  let router: Router;
  let routes: Route[];

  beforeEach(async () => {
    outlet = document.createElement('div');
    document.body.append(outlet);
    router = new Router(outlet);
    routes = table();
    await router.setRoutes(routes, true);
  });

  afterEach(() => {
    router.unsubscribe();
    resetConsolePreferencesForTest();
    outlet.remove();
    window.history.replaceState({}, '', '/');
  });

  function leaf(): HTMLElement & { location?: { params: object } } {
    const shell = outlet.querySelector('console-shell');
    expect(shell, 'one console-shell').to.exist;
    expect(outlet.querySelectorAll('console-shell').length).to.equal(1);
    expect(shell!.children.length, 'one routed child').to.equal(1);
    return shell!.firstElementChild as HTMLElement & {
      location?: { params: object };
    };
  }

  it('canonicalizes only opted-in directory bookmarks with query and fragment intact', () => {
    try {
      for (const [old, current] of [
        ['settings/users', 'people'],
        ['settings/teams', 'people/teams'],
        ['settings/roles', 'people/roles'],
        ['settings/access-grants', 'people/access'],
        ['settings/invitations', 'people/invitations'],
        ['settings/ci-identities', 'agents/connections/ci'],
        ['tools', 'agents/connections'],
      ]) {
        const path = '/console/' + old;
        const query = old === 'tools' ? '?tab=clients&q=local' : '?q=local';
        setNewConsoleForTest(false);
        expect(directoryAliasTarget(path, query, '#row')).to.equal(undefined);
        setNewConsoleForTest(true);
        expect(directoryAliasTarget(path, query, '#row')).to.equal(
          '/console/' + current + query + '#row'
        );
        expect(
          directoryAliasTarget('/console/' + current, query, '#row')
        ).to.equal(undefined);
      }
      expect(
        directoryAliasTarget('/console/settings/users', '?classic=1', '')
      ).to.equal(undefined);
      expect(
        directoryAliasTarget('/console/tools', '?tab=clients&setup=mcp', '')
      ).to.equal(undefined);
    } finally {
      resetConsolePreferencesForTest();
    }
  });
  for (const [modern, page] of [
    [true, '/console/reports/delivery'],
    [false, '/console/delivery-reports'],
  ] as const)
    it(`opens the plan’s Reports link on a page (New ${modern})`, async () => {
      setNewConsoleForTest(modern);
      await router.render('/console/reports?week=1');
      expect(leaf().localName).to.equal('delivery-reports-view');
      expect(router.location!.pathname).to.equal(page);
      expect(router.location!.search).to.equal('?week=1');
    });

  it('lists every moved page once, new paths unique', () => {
    const paths = CONSOLE_ROUTE_ALIASES.map((alias) => alias.path);
    expect(new Set(paths).size).to.equal(paths.length);
    for (const alias of CONSOLE_ROUTE_ALIASES) {
      expect(alias.path).to.not.equal(alias.legacy);
    }
  });

  it('reserves Roles for the role catalogue without taking over person links', async () => {
    for (const segment of ['roles', '%72oles']) {
      await router.render(`/console/people/${segment}?filter=a%2Fb#section`);
      expect(leaf().localName).to.equal('classic-roles-view');
      expect(leaf().location?.params).not.to.have.property('userId');
      expect(legacyConsolePath(router.location!.pathname)).to.equal(
        '/console/settings/roles'
      );
      expect(router.location!.search).to.equal('?filter=a%2Fb');
      expect(router.location!.hash).to.equal('#section');
    }
    await router.render('/console/settings/roles');
    expect(leaf().localName).to.equal('classic-roles-view');
    setNewConsoleForTest(true);
    await router.render('/console/people/%72oles?filter=a%2Fb#section');
    expect(leaf().localName).to.equal('roles-view');
    expect(router.location!.search).to.equal('?filter=a%2Fb');
    expect(router.location!.hash).to.equal('#section');
    await router.render('/console/people/roles-1');
    expect(leaf().localName).to.equal('user-detail-view');
    expect(leaf().location?.params).to.deep.include({ userId: 'roles-1' });
  });

  for (const alias of CONSOLE_ROUTE_ALIASES.filter((a) => !a.capability)) {
    it(`mounts ${alias.component} at /console/${alias.path} and its old path`, async () => {
      if (alias.path === 'people/roles') setNewConsoleForTest(true);
      const next = sample(alias.path);
      const legacy = sample(alias.legacy);
      await router.render(`${next.url}?filter=open#row-2`);
      const element = leaf();
      // The governance list resolves through its guard: a plain visit
      // redirects to Rules on both paths.
      if (alias.legacy === 'governance') return;
      expect(element.localName).to.equal(alias.component);
      expect(element.location?.params).to.deep.include(next.params);
      expect(router.location!.search).to.equal('?filter=open');
      expect(router.location!.hash).to.equal('#row-2');

      await router.render(`${legacy.url}?filter=open#row-2`);
      const old = leaf();
      expect(old.localName).to.equal(alias.component);
      expect(old.location?.params).to.deep.include(legacy.params);
      expect(router.location!.pathname).to.equal(legacy.url);
    });
  }

  it('gives every Classic path a new-console destination (#3358)', async () => {
    // Leaves that only the old frame shows. A person on New must never land
    // on one from a bookmark, an email link or an old in-app link.
    const classicOnly = new Set(['dashboard-view', 'classic-roles-view']);
    signInForTest();
    const api = mockApi({
      profile: { id: 'u-1', account_id: 'a-1', permissions: ['*'] },
    });
    setNewConsoleForTest(true);
    try {
      const paths = flattenRoutes(consoleChildRoutes())
        .filter((route) => !route.chain.some((r) => r.path === '(.*)'))
        .filter((route) => !route.chain.at(-1)?.children?.length)
        .map((route) => route.chain.map((r) => r.path).join('/'))
        .map((path) => path.replace(/^\/+|\/+(?=\/)/g, ''));
      expect(paths.length).to.be.greaterThan(40);
      for (const path of new Set(paths)) {
        const { url } = sample(path);
        const target = consoleHref(url);
        await router.render(target);
        const at = router.location!;
        expect(leaf().localName, `${url} -> ${at.pathname}`).not.to.be.oneOf([
          ...classicOnly,
        ]);
        expect(
          at.pathname === '/console/runtime-sessions' &&
            at.searchParams.has('sessionId'),
          `${url} opens the Classic session reader`
        ).to.be.false;
      }
    } finally {
      api.restore();
      resetConsolePreferencesForTest();
    }
  });

  it('maps every new path back to the page it mounts', () => {
    for (const alias of CONSOLE_ROUTE_ALIASES) {
      const next = sample(alias.path);
      const legacy = sample(alias.legacy);
      expect(legacyConsolePath(next.url), alias.path).to.equal(legacy.url);
    }
    expect(legacyConsolePath('/console/agents')).to.equal('/console/agents');
    expect(legacyConsolePath('/console/sessions/s-1')).to.equal(
      '/console/runtime-sessions/s-1'
    );
  });

  it('never lets an alias shadow an old path', () => {
    const compiled = flattenRoutes(table());
    for (const route of flattenRoutes([
      { path: '/console', children: consoleChildRoutes() },
    ])) {
      const leafRoute = route.chain[route.chain.length - 1]!;
      if (!leafRoute.component || leafRoute.path === '(.*)') continue;
      const probe = route.pattern.source
        .replace(/^\^/, '')
        .replace(/\$$/, '')
        .replace(/\(\[\^\/\]\+\)/g, 'x-1')
        .replace(/\\/g, '');
      // The two lists intentionally share a pathname. Probe each one with
      // its own explicit selection, independently of the frame default.
      const params = new URLSearchParams(
        leafRoute.component === 'runtime-sessions-view' ? 'view=all' : ''
      );
      // A frame-only leaf (new Home, Start, plan) yields to the old page
      // while the old frame is selected.
      if (
        [
          'briefing-view',
          'delivery-definition-view',
          'start-view',
          'rollout-plan',
          'home-map',
          'roles-view',
        ].includes(leafRoute.component)
      ) {
        expect(leafRoute.matchesSearch?.(params)).to.equal(false);
        continue;
      }
      const first = compiled.find(
        (entry) =>
          entry.pattern.test(probe) &&
          (entry.chain.at(-1)?.matchesSearch?.(params) ?? true)
      );
      expect(first?.chain.at(-1)?.component, probe).to.equal(
        leafRoute.component
      );
    }
  });

  it('keeps onboarding links in the selected console', async () => {
    for (const modern of [true, false]) {
      setNewConsoleForTest(modern);
      await router.render('/console/onboarding?step=connect#setup');
      expect(router.location!.pathname).to.equal(
        modern ? '/console/start' : '/console/agents'
      );
      expect(router.location!.search).to.equal('?step=connect');
      expect(router.location!.hash).to.equal('#setup');
    }
  });

  it('routes each new Home leaf in the selected frame', async () => {
    setNewConsoleForTest(true);
    try {
      for (const [path, tag] of [
        ['', 'briefing-view'],
        ['/start', 'start-view'],
        ['/plan', 'rollout-plan'],
        ['/map?view=table', 'home-map'],
      ]) {
        await router.render('/console' + path);
        expect(leaf().localName).to.equal(tag);
      }
    } finally {
      setNewConsoleForTest(false);
    }
    await router.render('/console');
    expect(leaf().localName).to.equal('dashboard-view');
    // In the old frame a Map bookmark lands on today's dashboard.
    await router.render('/console/map?view=table');
    expect(leaf().localName).to.equal('dashboard-view');
  });

  it('keeps static children ahead of parameters', async () => {
    await router.render('/console/flows/trackers/issues');
    expect(leaf().localName).to.equal('issues-view');
    await router.render('/console/flows/runners');
    expect(leaf().localName).to.equal('runners-view');
    await router.render('/console/flows/settings');
    expect(leaf().localName).to.equal('flows-settings-view');
    await router.render('/console/flows/f-1');
    expect(leaf().localName).to.equal('flow-view');
    await router.render('/console/sessions/worker-results');
    expect(leaf().localName).to.equal('worker-results-view');
  });

  it('resolves both path aliases to the same switched-on session and position', async () => {
    setNewConsoleForTest(true);
    try {
      for (const list of ['sessions', 'runtime-sessions']) {
        await router.render(
          `/console/${list}/s-1?turn=3&mode=live&window=1&status=idle#live`
        );
        expect(leaf().localName).to.equal('session-case-view');
        expect(router.location!.pathname).to.equal('/console/sessions/s-1');
        expect(router.location!.search).to.equal(
          '?turn=3&mode=live&window=1&status=idle'
        );
        expect(router.location!.hash).to.equal('#live');
      }
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('opens a session path in the full list with its position', async () => {
    // Before the switch is known the case decides once it is; off redirects.
    setNewConsoleForTest(false);
    await router.render('/console/sessions/s-1?runId=r-1&turn=3#live');
    expect(router.location!.pathname).to.equal('/console/runtime-sessions');
    const params = new URLSearchParams(router.location!.search);
    expect(params.get('sessionId')).to.equal('s-1');
    expect(params.get('runId')).to.equal('r-1');
    expect(params.get('turn')).to.equal('3');
    expect(router.location!.hash).to.equal('#live');
    // Continuable conversations keep their own list in phase 1.
    await router.render('/console/sessions');
    expect(leaf().localName).to.equal('agent-sessions-view');
    resetConsolePreferencesForTest();
  });

  it('opens a session path as its case in the new frame', async () => {
    setNewConsoleForTest(true);
    try {
      await router.render('/console/sessions/s-1?mode=replay&turn=3#live');
      expect(leaf().localName).to.equal('session-case-view');
      expect(router.location!.pathname).to.equal('/console/sessions/s-1');
      await router.render('/console/runtime-sessions/s-2?turn=4');
      expect(router.location!.pathname).to.equal('/console/sessions/s-2');
      expect(router.location!.searchParams.get('turn')).to.equal('4');
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('keeps a decision-token approval link and the singular path', async () => {
    await router.render('/console/approvals/req-1?token=t-1');
    expect(leaf().localName).to.equal('approval-view');
    expect(router.location!.search).to.equal('?token=t-1');
    await router.render('/console/approval/req-1?token=t-1');
    expect(leaf().localName).to.equal('approval-view');
    // The list keeps its old path too.
    await router.render('/console/approvals');
    expect(leaf().localName).to.equal('approvals-view');
  });

  it('serves both wildcards: in the shell under /console, bare outside', async () => {
    await router.render('/console/no-such-page');
    expect(leaf().localName).to.equal('not-found-view');
    await router.render('/no-such-page');
    expect(outlet.querySelector('console-shell')).to.equal(null);
    expect(outlet.firstElementChild?.localName).to.equal('not-found-view');
  });

  it('keeps report email actions and explains missing review on the Rules page', async () => {
    signInForTest();
    const api = mockApi();
    try {
      for (const base of [
        '/console/governance',
        '/console/reports/weekly-review',
      ]) {
        await router.render(base + '?kind=policy_notices#week');
        expect(leaf().localName).to.equal('weekly-report-list');
        expect(router.location!.hash).to.equal('#week');
        await router.render(base + '?unsubscribe=weekly-report');
        expect(leaf().localName).to.equal('governance-view');
      }
      await router.render(
        '/console/reports/weekly-review/findings/f-1#evidence'
      );
      expect(router.location!.pathname).to.equal('/console/rules');
      expect(router.location!.search).to.include('weekly=unavailable');
      expect(router.location!.hash).to.equal('#evidence');
      expect(api.callsTo('/api/v1/weekly-report/preferences', 'PUT')).to.be
        .empty;
    } finally {
      api.restore();
      localStorage.removeItem('accessToken');
      localStorage.removeItem('refreshToken');
    }
  });

  it('keeps only personal links on the old access path without hierarchy', async () => {
    const path = '/console/settings/access-grants';
    try {
      setNewConsoleForTest(true);
      for (const query of [
        '?status=mine',
        '?ask=refused',
        '?request=approval:refused',
      ]) {
        await router.render(path + query + '#request');
        expect(leaf().localName).to.equal('access-grants-view');
        expect(router.location!.search).to.equal(query);
        expect(router.location!.hash).to.equal('#request');
      }
      for (const query of [
        '',
        '?give=',
        '?request=review',
        '?ask=',
        '?status=',
      ]) {
        await router.render(path + query);
        expect(leaf().localName).to.equal('not-found-view');
      }
      setNewConsoleForTest(false);
      await router.render(path + '?status=mine');
      expect(leaf().localName).to.equal('not-found-view');
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('serves ordinary Access before the hierarchy extension is reported', async () => {
    await router.render(
      '/console/people/access?request=approval:example#request'
    );
    expect(leaf().localName).to.equal('access-grants-view');
    expect(router.location!.search).to.equal('?request=approval:example');
    expect(router.location!.hash).to.equal('#request');
    await router.render('/console/devices');
    // Like the old path: the console home without the fleet capability.
    expect(router.location!.pathname).to.equal('/console');

    const consoleRoute = routes.find((r) => r.path === '/console')!;
    const gate = new CapabilityRouteGate(
      router,
      consoleRoute,
      async () =>
        new Set(['account_hierarchy', 'fleet_coverage']) as CapabilitySet,
      CAPABILITY_ROUTES,
      {}
    );
    await gate.sync({ render: false });
    await router.render('/console/people/access');
    expect(leaf().localName).to.equal('access-grants-view');
    await router.render('/console/settings/access-grants');
    expect(leaf().localName).to.equal('access-grants-view');
    await router.render('/console/devices');
    expect(leaf().localName).to.equal('device-fleet-view');
    // A person id still resolves beside the static Access page.
    await router.render('/console/people/u-1');
    expect(leaf().localName).to.equal('user-detail-view');
  });

  it('registers a capability alias for every capability route that moves', () => {
    for (const alias of CONSOLE_ROUTE_ALIASES.filter((a) => a.capability)) {
      expect(
        CAPABILITY_ROUTES.some(
          (route) =>
            route.path === alias.path &&
            route.capability === alias.capability &&
            route.component === alias.component
        ),
        alias.path
      ).to.equal(true);
    }
  });

  it('reuses the shell across old and new paths (no second instance)', async () => {
    await router.render('/console/settings/users');
    const shell = outlet.querySelector('console-shell');
    await router.render('/console/people');
    expect(outlet.querySelector('console-shell')).to.equal(shell);
  });
});
