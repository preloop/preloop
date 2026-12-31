import sinon from 'sinon';
import {
  sessionSearchPath,
  takeSessionSearch,
} from './utils/session-search-context';
import { invalidateApiCaches } from './api';
import { expect, oneEvent } from '@open-wc/testing';
import { LOCATION_CHANGED, Router } from './router';
import { capabilityRoutesFor, CAPABILITY_ROUTES } from './lazy-routes';
import { consoleChildRoutes } from './components/lit-app';
import { consoleHref, withConsoleAliases } from './console-route-aliases';
import { consolePage } from './components/console-page';
import { peopleTabs } from './views/authed/people-routes';
import { navOwner, showPeopleAccess } from './components/console-navigation';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from './utils/console-preferences';

// Independent of the alias registry. Include pages whose address did not
// change, former redirects and optional pages as well as moved pages.
const cases: [string, string, string, string | null, string?][] = [
  ['agents', 'agents', 'agents-view', 'agents', 'Agents'],
  ['agents/a', 'agents/a', 'agent-detail-view', 'agents'],
  [
    'settings/ci-identities',
    'agents/connections/ci',
    'ci-identities-view',
    'agents',
    'Connections',
  ],
  [
    'settings/compliance/extensions/cli/plugin/a%2Fb',
    'agents/extensions/cli/plugin/a%2Fb',
    'extension-detail-view',
    'agents',
    'Extensions',
  ],
  ['settings/device-fleet', 'devices', 'device-fleet-view', 'devices'],
  [
    'settings/compliance/devices/id',
    'devices/id',
    'compliance-device-view',
    'devices',
  ],
  ['settings/users', 'people', 'user-management-view', 'people', 'Members'],
  ['settings/users/u', 'people/u', 'user-detail-view', 'people', 'Members'],
  [
    'settings/invitations',
    'people/invitations',
    'invitation-management-view',
    'people',
    'Members',
  ],
  ['settings/roles', 'people/roles', 'roles-view', 'people', 'Roles'],
  ['settings/teams', 'people/teams', 'team-management-view', 'people', 'Teams'],
  [
    'settings/access-grants',
    'people/access',
    'access-grants-view',
    'people',
    'Access',
  ],
  ['tools', 'tools', 'tools-view', 'tools', 'Servers'],
  [
    'tools?tab=tool-sets',
    'tools/tool-sets',
    'tools-view',
    'tools',
    'Tool sets',
  ],
  ['tools?tab=native', 'tools/native', 'tools-view', 'tools', 'Native tools'],
  [
    'tools?tab=clients',
    'agents/connections',
    'tools-view',
    'agents',
    'Connections',
  ],
  [
    'agents?section=extensions',
    'agents/extensions',
    'agents-view',
    'agents',
    'Extensions',
  ],
  ['policies', 'rules', 'policies-view', 'rules', 'Rules'],
  [
    'tools?tab=workflows&edit_workflow=w',
    'inbox/approval-routes?edit_workflow=w',
    'tools-view',
    'inbox',
    'Approval routes',
  ],
  [
    'policies?tab=files',
    'rules/policy-file',
    'policies-view',
    'rules',
    'Policy file',
  ],
  [
    'policies?tab=sensitive-data',
    'rules/sensitive-data',
    'policies-view',
    'rules',
    'Sensitive data',
  ],
  ['rule-editor', 'rules/edit', 'tool-rule-page', 'rules'],
  ['ai-models', 'models', 'ai-models-view', 'models'],
  [
    'ai-models/m?pricing=edit',
    'models/m?pricing=edit',
    'ai-model-detail-view',
    'models',
  ],
  ['flows', 'flows', 'flows-view', 'flows', 'Flows'],
  ['flows/new?preset_id=p', 'flows/new?preset_id=p', 'flow-view', 'flows'],
  ['flows/f', 'flows/f', 'flow-view', 'flows'],
  [
    'flows/proposals',
    'flows/proposals',
    'flow-proposals-view',
    'flows',
    'Proposals',
  ],
  ['trackers', 'flows/trackers', 'trackers-view', 'flows', 'Trackers'],
  [
    'trackers/t?project=p',
    'flows/trackers/t?project=p',
    'tracker-detail-view',
    'flows',
    'Trackers',
  ],
  [
    'trackers/t/issues/i',
    'flows/trackers/t/issues/i',
    'tracker-issue-view',
    'flows',
    'Trackers',
  ],
  ['issues', 'flows/trackers/issues', 'issues-view', 'flows', 'Trackers'],
  [
    'issues/duplicates',
    'flows/trackers/issues',
    'issues-view',
    'flows',
    'Trackers',
  ],
  [
    'issues/assignments',
    'flows/trackers/issues',
    'issues-view',
    'flows',
    'Trackers',
  ],
  [
    'issues/dependencies',
    'flows/trackers/issues/dependencies',
    'issues-dependencies-view',
    'flows',
    'Trackers',
  ],
  [
    'issues/compliance',
    'flows/trackers/issues/compliance',
    'issues-compliance-view',
    'flows',
    'Trackers',
  ],
  ['settings/runners', 'flows/runners', 'runners-view', 'flows', 'Runners'],
  ['runners', 'flows/runners', 'runners-view', 'flows', 'Runners'],
  ['settings/flows', 'flows/settings', 'flows-settings-view', 'flows', 'Flows'],
  ['flows/executions', 'runs', 'flow-executions-view', 'runs'],
  ['flow-executions', 'runs', 'flow-executions-view', 'runs'],
  [
    'flows/executions/e?tab=logs',
    'runs/e?tab=logs',
    'flow-execution-view',
    'runs',
  ],
  ['approval/id', 'approvals/id', 'approval-view', 'inbox'],
  ['approvals', 'inbox/approvals', 'approvals-view', 'inbox'],
  [
    'agents/a/talk?session=s',
    'agents/a/talk?session=s',
    'agent-talk-view',
    'sessions',
  ],
  [
    'flow-conversations/c/talk',
    'flow-conversations/c/talk',
    'agent-talk-view',
    'sessions',
  ],
  [
    'runtime-sessions/s?sessionId=other&turn=2&window=1',
    'sessions/s?sessionId=other&turn=2&window=1',
    'runtime-sessions-view',
    'sessions',
  ],
  [
    'worker-results',
    'sessions/worker-results',
    'worker-results-view',
    'sessions',
  ],
  ['audit?event_id=e', 'audit?event_id=e', 'audit-view', 'audit', 'Events'],
  ['settings/records', 'audit/records', 'records-view', 'audit', 'Records'],
  ['artifacts', 'audit/artifacts', 'artifacts-view', 'audit', 'Artifacts'],
  ['cost/spend', 'spend', 'cost-view', 'spend', 'Spend'],
  ['cost', 'spend', 'cost-view', 'spend', 'Spend'],
  [
    'cost/by-issue',
    'spend/breakdowns?tab=issues',
    'cost-view',
    'spend',
    'Breakdowns',
  ],
  [
    'cost/work-items',
    'spend/breakdowns?tab=work-items',
    'cost-view',
    'spend',
    'Breakdowns',
  ],
  [
    'cost/spend?tab=users',
    'spend/breakdowns?tab=users',
    'cost-view',
    'spend',
    'Breakdowns',
  ],
  [
    'cost/spend?panel=pricing',
    'spend/pricing',
    'cost-view',
    'spend',
    'Pricing',
  ],
  [
    'cost/spend?panel=imports',
    'spend/imports',
    'cost-view',
    'spend',
    'Imports',
  ],
  [
    'cost/spend?panel=budgets',
    'spend/budgets',
    'cost-view',
    'spend',
    'Budgets',
  ],
  [
    'cost/gateway',
    'spend/gateway',
    'api-usage-view',
    'spend',
    'Gateway traffic',
  ],
  ['api-usage', 'spend/gateway', 'api-usage-view', 'spend', 'Gateway traffic'],
  [
    'delivery-reports',
    'reports/delivery',
    'delivery-reports-view',
    'reports',
    'Delivery',
  ],
  [
    'delivery-reports/r',
    'reports/delivery/r',
    'delivery-report-view',
    'reports',
    'Delivery',
  ],
  [
    'governance',
    'reports/weekly-review',
    'governance-view',
    'reports',
    'Weekly review',
  ],
  [
    'governance/findings/f',
    'reports/weekly-review/findings/f',
    'governance-view',
    'reports',
    'Weekly review',
  ],
  [
    'settings/compliance',
    'reports/compliance',
    'compliance-view',
    'reports',
    'Compliance',
  ],
  [
    'settings/account?tab=sso',
    'settings/account?tab=sso',
    'account-view',
    'settings',
    'Account',
  ],
  [
    'settings/plan',
    'settings/account/plan',
    'plan-view',
    'settings',
    'Account',
  ],
  ['pricing', 'settings/account/plan', 'plan-view', 'settings', 'Account'],
  [
    'settings/subscriptions',
    'settings/account/subscriptions',
    'subscriptions-view',
    'settings',
    'Account',
  ],
  [
    'settings/claude-organization',
    'settings/account/claude-organization',
    'claude-organization-view',
    'settings',
    'Account',
  ],
  [
    'settings/subaccounts',
    'settings/account/subaccounts',
    'subaccounts-view',
    'settings',
    'Account',
  ],
  [
    'settings/api-keys',
    'settings/integrations/api-keys',
    'api-keys-view',
    'settings',
    'Integrations',
  ],
  [
    'settings/api-keys/k',
    'settings/integrations/api-keys/k',
    'api-key-view',
    'settings',
    'Integrations',
  ],
  [
    'settings/webhooks',
    'settings/integrations/webhooks',
    'webhooks-view',
    'settings',
    'Integrations',
  ],
  [
    'settings/chat',
    'settings/integrations/chat',
    'chat-connections-view',
    'settings',
    'Integrations',
  ],
  [
    'settings/inference-hooks',
    'settings/integrations/inference-hooks',
    'inference-hooks-view',
    'settings',
    'Integrations',
  ],
  [
    'settings/my-access',
    'settings/personal/access',
    'my-access-view',
    'settings',
    'Personal',
  ],
  [
    'settings/profile',
    'settings/personal/profile',
    'profile-view',
    'settings',
    'Personal',
  ],
  [
    'settings/security',
    'settings/personal/security',
    'security-view',
    'settings',
    'Personal',
  ],
  [
    'settings/appearance',
    'settings/personal/appearance',
    'appearance-view',
    'settings',
    'Personal',
  ],
  [
    'settings/notification-preferences',
    'settings/personal/notifications',
    'notification-preferences-view',
    'settings',
    'Personal',
  ],
  ['settings/emergency', 'emergency', 'emergency-view', 'emergency'],
  ['authorize', 'authorize', 'oauth-consent-view', null],
  ['support/c', 'support/c', 'support-conversation-view', null],
  ['shared/flow/id', 'shared/flow/id', 'shared-resource-view', null],
  ['unknown', 'unknown', 'not-found-view', null],
];

describe('console placement', () => {
  const outlet = document.createElement('main');
  let router: Router;
  let permissions: string[] | null;
  beforeEach(async () => {
    permissions = null;
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-only');
    sinon
      .stub(window, 'fetch')
      .callsFake(async (url) =>
        Response.json(
          String(url).includes('features')
            ? { features: {}, plugins: [] }
            : { permissions }
        )
      );
    router = new Router(outlet);
    const all = new Set(CAPABILITY_ROUTES.map((route) => route.capability));
    await router.setRoutes(
      [
        {
          path: '/console',
          component: 'console-shell',
          children: [
            ...capabilityRoutesFor(all, CAPABILITY_ROUTES, {}),
            ...withConsoleAliases(consoleChildRoutes()),
          ],
        },
      ],
      true
    );
  });
  afterEach(() => {
    router.unsubscribe();
    localStorage.removeItem('accessToken');
    sinon.restore();
    invalidateApiCaches();
    outlet.replaceChildren();
    resetConsolePreferencesForTest();
  });
  it('keeps the delivery definition inside the new frame and separate from reports', async () => {
    setNewConsoleForTest(false);
    await router.render('/console/delivery');
    expect(outlet.querySelector('dashboard-view')).to.exist;
    setNewConsoleForTest(true);
    await router.render('/console/delivery');
    expect(outlet.querySelector('delivery-definition-view')).to.exist;
    expect(navOwner('/console/delivery')).to.equal('home');
    await router.render('/console/reports/delivery');
    expect(outlet.querySelector('delivery-reports-view')).to.exist;
  });

  it('opens Settings on Personal for a member and Account only with matching access', async () => {
    permissions = [];
    await router.render('/console/settings?tab=sso#signin');
    expect(router.location!.pathname).to.equal('/console/settings/profile');
    setNewConsoleForTest(true);
    await router.render('/console/settings');
    expect(router.location!.pathname).to.equal('/console/settings/personal');
    permissions = ['manage_account'];
    invalidateApiCaches();
    await router.render('/console/settings?tab=sso#signin');
    expect(router.location!.pathname).to.equal('/console/settings/account');
    expect(router.location!.search + router.location!.hash).to.equal(
      '?tab=sso#signin'
    );
  });

  it('redirects old route bookmarks with edit state and fragment in both frames', async () => {
    for (const enabled of [false, true]) {
      setNewConsoleForTest(enabled);
      for (const path of ['rules/approval-workflows', 'tools']) {
        await router.render(
          '/console/' + path + '?tab=workflows&edit_workflow=w#row'
        );
        expect(router.location!.pathname).to.equal(
          '/console/inbox/approval-routes'
        );
        expect(router.location!.search + router.location!.hash).to.equal(
          '?tab=workflows&edit_workflow=w#row'
        );
        expect(outlet.querySelector('tools-view')).to.exist;
      }
    }
  });

  it('uses the same registry for real links, including encoded ids and workflow edit state', () => {
    for (const [oldPath, nextPath] of cases) {
      const href = '/console/' + oldPath + '#part';
      setNewConsoleForTest(false);
      expect(consoleHref(href)).to.equal(href);
      setNewConsoleForTest(true);
      const next = new URL(consoleHref(href), location.origin);
      expect(next.pathname, oldPath).to.equal(
        '/console/' + nextPath.split('?')[0]
      );
      expect(next.hash).to.equal('#part');
      for (const [key, value] of new URL(
        '/console/' + nextPath,
        location.origin
      ).searchParams)
        expect(next.searchParams.get(key), oldPath).to.equal(value);
      for (const [key, value] of new URL(href, location.origin).searchParams)
        expect(next.searchParams.get(key), oldPath).to.equal(value);
    }
    expect(consoleHref('https://example.com/console/ai-models')).to.equal(
      'https://example.com/console/ai-models'
    );
  });

  it('reuses the policy editor for its tabs and returns to the previous panel on Back', async () => {
    const original = location.href;
    const state = history.state;
    setNewConsoleForTest(true);
    try {
      history.replaceState(state, '', '/console/policies?tab=tools-seen#row');
      await router.render(location.href);
      const editor = outlet.querySelector('policies-view');
      expect(editor).to.exist;
      await router.render('/console/rules/policy-file', { history: 'push' });
      expect(outlet.querySelector('policies-view')).to.equal(editor);
      const changed = oneEvent(window, LOCATION_CHANGED);
      history.back();
      await changed;
      expect(location.pathname + location.search + location.hash).to.equal(
        '/console/policies?tab=tools-seen#row'
      );
      expect(outlet.querySelector('policies-view')).to.equal(editor);
    } finally {
      history.replaceState(state, '', original);
    }
  });

  it('returns from a singular approval link through the old bell redirect in the original frame', async () => {
    const original = location.href;
    const state = history.state;
    try {
      await router.render('/console/flow-executions?status=waiting#run', {
        history: 'replace',
      });
      await router.render('/console/approval/a?tab=details', {
        history: 'push',
      });
      expect(outlet.querySelector('approval-view')).to.exist;
      const changed = oneEvent(window, LOCATION_CHANGED);
      history.back();
      await changed;
      expect(location.pathname + location.search + location.hash).to.equal(
        '/console/flows/executions?status=waiting#run'
      );
      expect(outlet.querySelector('flow-executions-view')).to.exist;
    } finally {
      history.replaceState(state, '', original);
    }
  });

  it('hands off private session search once in either frame', () => {
    for (const enabled of [false, true]) {
      setNewConsoleForTest(enabled);
      const url = new URL(sessionSearchPath('private words'), location.origin);
      expect(url.pathname).to.equal(
        enabled ? '/console/sessions' : '/console/runtime-sessions'
      );
      expect(url.search).not.to.contain('private');
      const reference = url.searchParams.get('searchRef');
      expect(takeSessionSearch(reference)).to.equal('private words');
      expect(takeSessionSearch(reference)).to.be.undefined;
    }
  });

  it('names Home, Inbox and Sessions in the new words', () => {
    const all = {
      can: () => true,
      feature: () => true,
      capability: () => true,
      fleetAllowed: true,
      superuser: false,
      ciSetup: true,
    };
    expect(consolePage('/console', '', all).title).to.equal('Home');
    expect(consolePage('/console/inbox', '', all).title).to.equal('Inbox');
    expect(consolePage('/console/attention', '', all).title).to.equal('Inbox');
    expect(consolePage('/console/sessions', '', all).title).to.equal(
      'Sessions'
    );
    expect(consolePage('/console/runs', '', all).title).to.equal('Runs');
    expect(consolePage('/console/audit', '', all).title).to.equal('Audit log');
  });

  it('does not advertise disabled plugins or unavailable settings', () => {
    const member = {
      can: () => false,
      feature: () => false,
      capability: () => false,
      fleetAllowed: false,
      superuser: false,
      ciSetup: false,
    };
    const settings = consolePage('/console/settings/profile', '', member);
    expect(settings.tabs.map((item) => item.label)).to.deep.equal([
      'Integrations',
      'Personal',
    ]);
    expect(
      consolePage('/console/settings/integrations', '', member).sections?.map(
        (item) => item.label
      )
    ).to.deep.equal(['API keys']);
    expect(consolePage('/console/people', '', member).tabs).to.be.empty;
    const basic = { ...member, can: () => true, feature: () => true };
    expect(
      consolePage('/console/rules', '?tab=governance', basic).section
    ).to.equal('All rules');
    expect(
      consolePage('/console/reports/delivery', '', basic).tabs.map(
        (item) => item.label
      )
    ).to.deep.equal(['Delivery', 'Compliance']);
  });

  it('lists Access among People tabs for a user manager, by both paths', () => {
    const roles = (perms: string[]) => ({
      can: (wanted: readonly string[]) =>
        wanted.some((name) => perms.includes(name)),
      feature: () => true,
      capability: (name: string) => name === 'account_hierarchy',
      fleetAllowed: true,
      superuser: false,
      ciSetup: true,
    });
    const permissions = ['view_users', 'manage_users'];
    const mask = {
      scope: 'account',
      permission_revision: '1',
      children: { people: ['members', 'grants'] },
      exists: {},
      sections: [],
    };
    for (const hierarchy of [false, true]) {
      const access = { ...roles(permissions), capability: () => hierarchy };
      for (const navigation of [null, mask]) {
        const tabs = peopleTabs(
          permissions,
          showPeopleAccess(access),
          navigation
        );
        expect(tabs.some((tab) => tab.label === 'Access')).to.equal(hierarchy);
      }
    }
    const admin = roles(['view_users', 'view_teams', 'manage_users']);
    for (const path of [
      '/console/people/access',
      '/console/settings/access-grants',
    ]) {
      const page = consolePage(path, '', admin);
      expect(page.tabs.map((item) => item.label)).to.deep.equal([
        'Members',
        'Teams',
        'Roles',
        'Access',
      ]);
      expect(page.current).to.equal('Access');
      expect(navOwner(path)).to.equal('people');
    }
    // Personal access lives in Settings. The assignments directory is restricted.
    const reader = consolePage(
      '/console/people',
      '',
      roles(['view_users', 'view_teams'])
    );
    expect(reader.tabs.map((item) => item.label)).to.deep.equal([
      'Members',
      'Teams',
      'Roles',
    ]);
    const plain = consolePage('/console/people', '', {
      ...admin,
      capability: () => false,
    });
    expect(plain.tabs.map((item) => item.label)).not.to.include('Access');
  });

  it('files CI identities and a hidden Plan link under their tabs', () => {
    const noBilling = {
      can: () => true,
      feature: (name: string) => name !== 'billing',
      capability: () => true,
      fleetAllowed: true,
      superuser: false,
      ciSetup: true,
    };
    for (const path of [
      '/console/agents/connections/ci',
      '/console/settings/ci-identities',
    ]) {
      const ci = consolePage(path, '', noBilling);
      expect(ci.tabs.map((item) => item.label)).to.deep.equal([
        'Agents',
        'Connections',
        'Extensions',
      ]);
      expect(ci.current).to.equal('Connections');
      // One name for the CI page: title, section link and current section.
      expect(ci.title).to.equal('CI identities');
      expect(ci.sections?.map((item) => item.label)).to.deep.equal([
        'Agent connections',
        'CI identities',
      ]);
      expect(ci.section).to.equal('CI identities');
    }
    const clients = consolePage('/console/agents/connections', '', noBilling);
    expect(clients.title).to.equal('Connections');
    expect(clients.tabs.map((item) => item.label)).to.deep.equal([
      'Agents',
      'Connections',
      'Extensions',
    ]);
    expect(clients.section).to.equal('Agent connections');
    for (const path of [
      '/console/settings/account/plan',
      '/console/settings/plan',
    ]) {
      const plan = consolePage(path, '', noBilling);
      expect(plan.tabs.map((item) => item.label)).to.include('Account');
      expect(plan.current).to.equal('Account');
    }
  });

  it('keeps self-service access but drops plugin-only aliases on reload', async () => {
    await router.setRoutes(
      [
        {
          path: '/console',
          component: 'console-shell',
          children: withConsoleAliases(consoleChildRoutes()),
        },
      ],
      true
    );
    for (const { path, capability } of CAPABILITY_ROUTES) {
      const target = '/console/' + path.replace(/:\w+/g, 'item');
      await router.render(target);
      const tag =
        outlet.querySelector('console-shell')?.firstElementChild?.localName;
      if (path === 'people/access')
        expect(tag, target).to.equal('access-grants-view');
      else if (capability === 'fleet_coverage')
        expect(tag, target).to.equal('dashboard-view');
      else if (
        path === 'governance' ||
        path.startsWith('reports/weekly-review')
      )
        expect(tag, target).to.equal('policies-view');
      else expect(tag, target).to.equal('not-found-view');
    }
    for (const path of ['governance', 'reports/weekly-review']) {
      for (const [query, tag] of [
        ['?kind=policy_notices', 'weekly-report-list'],
        ['?unsubscribe=weekly-report', 'governance-view'],
      ]) {
        await router.render('/console/' + path + query + '#notice');
        expect(
          outlet.querySelector('console-shell')?.firstElementChild?.localName
        ).to.equal(tag);
        expect(router.location!.hash).to.equal('#notice');
      }
    }
  });

  for (const enabled of [false, true]) {
    it(`walks both path sets in the ${enabled ? 'new' : 'old'} frame`, async () => {
      setNewConsoleForTest(enabled);
      for (const [oldPath, newPath, legacyComponent, owner, tab] of cases) {
        // The new frame opens a named session as its case, in Live.
        const component =
          !enabled && oldPath === 'settings/roles'
            ? 'classic-roles-view'
            : enabled &&
                (oldPath.startsWith('agents/a/talk') ||
                  oldPath.startsWith('flow-conversations/c/talk') ||
                  oldPath.startsWith('runtime-sessions/s'))
              ? 'session-case-view'
              : legacyComponent;
        for (const target of new Set([oldPath, newPath])) {
          await router.render(
            '/console/' +
              target +
              (target.includes('?') ? '&' : '?') +
              'filter=x%2Fy#row'
          );
          const loc = router.location!;
          expect(
            outlet.querySelector('console-shell')?.firstElementChild?.localName,
            target
          ).to.equal(component);
          expect(navOwner(loc.pathname, loc.search), target).to.equal(owner);
          const page = consolePage(loc.pathname, loc.search, {
            can: () => true,
            feature: () => true,
            capability: () => true,
            fleetAllowed: true,
            superuser: false,
            ciSetup: true,
          });
          expect(page.current, target).to.equal(tab);
          if (tab)
            expect(
              page.tabs.map((item) => item.label),
              target
            ).to.include(tab);
          expect(loc.hash, target).to.equal('#row');
          expect(loc.searchParams.get('filter'), target).to.equal('x/y');
          if (component === 'runtime-sessions-view') {
            expect(loc.searchParams.get('sessionId')).to.equal('s');
            expect(loc.searchParams.get('window')).to.equal('1');
            expect(loc.searchParams.get('turn')).to.equal('2');
          }
          if (component === 'session-case-view') {
            // The path wins over ?sessionId=; no mode means Live.
            // A hosted thread's case is its canonical thread alias.
            expect(loc.pathname).to.equal(
              oldPath.startsWith('flow-conversations/')
                ? '/console/sessions/thread-c'
                : '/console/sessions/s'
            );
            expect(loc.searchParams.get('mode') ?? 'live').to.equal('live');
            if (oldPath.startsWith('runtime-sessions/s')) {
              expect(loc.searchParams.get('window')).to.equal('1');
              expect(loc.searchParams.get('turn')).to.equal('2');
              if (target === oldPath)
                expect(loc.searchParams.has('sessionId')).to.equal(false);
            } else expect(loc.searchParams.get('compose')).to.equal('1');
          }
          if (oldPath === 'cost/by-issue' || oldPath === 'cost/work-items')
            expect(loc.searchParams.get('tab')).to.equal(
              oldPath === 'cost/by-issue' ? 'issues' : 'work-items'
            );
          for (const [key, value] of new URL(
            '/console/' + target,
            location.origin
          ).searchParams) {
            // The case moves the pinned session into its path.
            if (
              key !== 'sessionId' &&
              !(component === 'session-case-view' && key === 'session')
            )
              expect(loc.searchParams.get(key), target).to.equal(value);
          }
          if (component === 'extension-detail-view')
            expect(loc.params.extensionId).to.equal('a/b');
        }
      }
    });
    it(`uses the ${enabled ? 'runtime' : 'conversation'} default and respects explicit session links`, async () => {
      setNewConsoleForTest(enabled);
      for (const [path, tag] of [
        ['sessions', enabled ? 'runtime-sessions-view' : 'agent-sessions-view'],
        ['sessions?view=continue', 'agent-sessions-view'],
        ['runtime-sessions', 'runtime-sessions-view'],
        ['sessions?sessionId=s', 'runtime-sessions-view'],
      ] as const) {
        await router.render('/console/' + path);
        expect(
          outlet.querySelector('console-shell')?.firstElementChild?.localName,
          path
        ).to.equal(tag);
      }
    });
  }
});
