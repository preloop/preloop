import { expect } from '@open-wc/testing';
import {
  navigationFoot,
  navigationTree,
  navOwner,
  type NavAccess,
  type NavEntry,
} from './console-navigation';
import {
  growNavigation,
  type NavigationMask,
  type Outcome,
} from './navigation-growth';

const full: NavAccess = {
  can: () => true,
  feature: () => true,
  capability: () => true,
  fleetAllowed: true,
  superuser: false,
  ciSetup: true,
};
const tree = navigationTree(full);
const permanent = ['home', 'inbox', 'audit'];
const paths = {
  agents: '/console/agents',
  people: '/console/settings/users',
  devices: '/console/devices',
  tools: '/console/tools',
  models: '/console/ai-models/example',
  rules: '/console/rules',
  flows: '/console/flows/trackers/example',
  runs: '/console/flows/executions/example',
  sessions: '/console/agents/example/talk',
  spend: '/console/cost/gateway',
  reports: '/console/reports/weekly-review',
};
const mask: NavigationMask = {
  scope: 'one',
  children: {
    home: ['briefing'],
    inbox: ['attention'],
    agents: ['agents'],
    people: ['members', 'roles', 'teams', 'invitations', 'grants'],
    devices: ['devices'],
    tools: ['tools'],
    models: ['models'],
    rules: ['rules'],
    flows: ['flows', 'runners', 'trackers'],
    runs: ['runs'],
    sessions: ['sessions'],
    audit: ['events', 'records', 'artifacts'],
    spend: ['spend'],
    reports: ['delivery', 'weekly', 'compliance'],
    settings: ['account', 'personal'],
    invite: ['invite'],
    emergency: ['emergency'],
  },
  exists: {},
};
const empty = { scope: 'one', revealed: [], show_everything: false };
const ids = (entries: NavEntry[]): string[] => entries.map(({ id }) => id);

describe('sidebar growth', () => {
  it('marks People, not Settings, on Roles at both of its addresses', () => {
    expect(navOwner('/console/people/roles')).to.equal('people');
    expect(navOwner('/console/settings/roles')).to.equal('people');
    expect(navOwner('/console/people/roles', '?dialog=assign')).to.equal(
      'people'
    );
    // Settings keeps its own pages.
    expect(navOwner('/console/settings/account')).to.equal('settings');
  });

  it('starts with the permanent entries and counts only dormant places', () => {
    const result = growNavigation(tree, mask, empty);
    expect(ids(result.visible)).to.eql(permanent);
    expect(ids(result.dormant)).to.eql(Object.keys(paths));
    expect(result.additions).to.eql([]);
    expect(
      ids(growNavigation(navigationFoot(full), mask, empty).visible)
    ).to.eql(['invite', 'settings', 'emergency']);
  });

  // One scoped bit per entry. The server combines the readable sources.
  for (const [id, path] of Object.entries(paths)) {
    const only = ids(tree).filter(
      (name) => permanent.includes(name) || name === id
    );
    it(`reveals ${id} on existence alone and keeps it after deletion`, () => {
      const first = growNavigation(
        tree,
        { ...mask, exists: { [id]: true } },
        empty
      );
      expect(ids(first.visible)).to.eql(only);
      expect(first.additions).to.eql([id]);
      const next = growNavigation(
        tree,
        { ...mask, exists: { [id]: false } },
        { ...empty, revealed: first.additions }
      );
      expect(ids(next.visible)).to.eql(only);
      expect(next.additions).to.eql([]);
    });
    it(`visits ${id} alone, including during Show everything`, () => {
      const visit = { owner: navOwner(path), path };
      const first = growNavigation(tree, mask, empty, visit);
      expect(ids(first.visible)).to.eql(only);
      expect(first.additions).to.eql([id]);
      const all = growNavigation(
        tree,
        mask,
        { ...empty, show_everything: true },
        visit
      );
      expect(ids(all.visible)).to.eql(ids(tree));
      expect(all.dormant).to.eql([]);
      expect(all.additions).to.eql([id]);
      expect(
        ids(
          growNavigation(tree, mask, { ...empty, revealed: all.additions })
            .visible
        )
      ).to.eql(only);
    });
    it(`masks a saved ${id} everywhere and restores its pin in place`, () => {
      const revoked = {
        ...mask,
        children: { ...mask.children, [id]: [] },
        exists: { [id]: true },
      };
      const pin = { ...empty, revealed: [id] };
      for (const show_everything of [true, false]) {
        const denied = growNavigation(
          tree,
          revoked,
          { ...pin, show_everything },
          { owner: navOwner(path), path }
        );
        expect(ids([...denied.visible, ...denied.dormant])).not.to.include(id);
        expect(denied.additions).to.eql([]);
        expect(denied.owner).to.equal(null);
      }
      expect(ids(growNavigation(tree, mask, pin).visible)).to.eql(only);
    });
  }

  const outcomes: Record<Outcome, string[]> = {
    tools: ['agents', 'tools', 'rules'],
    review: ['flows', 'runs', 'spend'],
    control: ['agents', 'devices', 'rules', 'sessions'],
    flows: ['flows', 'runs'],
    team: [
      'agents',
      'people',
      'devices',
      'rules',
      'flows',
      'runs',
      'spend',
      'reports',
    ],
  };
  for (const outcome of Object.keys(outcomes) as Outcome[]) {
    it(`applies the ${outcome} outcome alone`, () => {
      expect(
        growNavigation(tree, mask, empty, { outcomes: [outcome] }).additions
      ).to.eql(outcomes[outcome]);
    });
  }

  it('reveals saved Start choices only within the authorized mask', () => {
    const saved = {
      ...mask,
      outcomes: ['approve', 'automate'],
      children: { ...mask.children, tools: [] },
    };
    expect(growNavigation(tree, saved, empty).additions).to.eql([
      'agents',
      'rules',
      'flows',
      'runs',
    ]);
    expect(
      growNavigation(tree, saved, { ...empty, scope: 'other' }).visible
    ).to.eql([]);
  });

  it('unions unsorted outcomes, history, existence and visits in tree order', () => {
    const result = growNavigation(
      tree,
      { ...mask, exists: { people: true, tools: true } },
      { ...empty, revealed: ['reports', 'rules', 'reports'] },
      {
        outcomes: ['review', 'tools', 'review'],
        owner: 'sessions',
        path: '/console/sessions',
      }
    );
    expect(ids(result.visible)).to.eql([
      'home',
      'inbox',
      'agents',
      'people',
      'tools',
      'rules',
      'flows',
      'runs',
      'sessions',
      'audit',
      'spend',
      'reports',
    ]);
    expect(result.additions).to.eql([
      'agents',
      'people',
      'tools',
      'flows',
      'runs',
      'sessions',
      'spend',
    ]);
    expect(ids(result.dormant)).to.eql(['devices', 'models']);
  });

  it('links Inbox to Attention and, when permitted, Approvals', () => {
    const inbox = (access: NavAccess): NavEntry =>
      navigationTree(access).find((entry) => entry.id === 'inbox')!;
    expect(inbox(full).links.map((link) => link.href)).to.eql([
      '/console/inbox',
      '/console/inbox/approvals',
    ]);
    const noApprovals: NavAccess = {
      ...full,
      can: (permissions) => !permissions.includes('view_approvals'),
    };
    expect(inbox(noApprovals).links.map((link) => link.href)).to.eql([
      '/console/inbox',
    ]);
    expect(inbox(noApprovals).href).to.equal('/console/inbox');
  });

  it('checks the matched child before highlighting or visiting a group', () => {
    for (const [id, allowed, denied, target] of [
      ['people', 'roles', '/console/people', '/console/people/roles'],
      ['people', 'members', '/console/people/roles', '/console/people'],
      ['people', 'teams', '/console/people/example', '/console/people/teams'],
      ['flows', 'trackers', '/console/flows/new', '/console/flows/trackers'],
      [
        'audit',
        'artifacts',
        '/console/settings/records',
        '/console/audit/artifacts',
      ],
      [
        'reports',
        'weekly',
        '/console/delivery-reports/example',
        '/console/reports/weekly-review',
      ],
    ]) {
      const partial = {
        ...mask,
        children: { ...mask.children, [id]: [allowed] },
      };
      const result = growNavigation(tree, partial, empty, {
        path: denied,
        owner: navOwner(denied),
      });
      expect(result.owner, denied).to.equal(null);
      expect(result.additions).to.eql([]);
      const item = [...result.visible, ...result.dormant].find(
        (entry) => entry.id === id
      )!;
      expect(item.href).to.equal(target);
      expect(item.links.some((link) => link.href === denied)).to.equal(false);
    }
  });

  it('keeps unsaved automatic additions across visits without bypassing a revocation', () => {
    const current = { pending: new Set(['tools', 'agents'] as const) };
    const partial = { ...mask, children: { ...mask.children, tools: [] } };
    expect(growNavigation(tree, partial, empty, current).additions).to.eql([
      'agents',
    ]);
    expect(growNavigation(tree, mask, empty, current).additions).to.eql([
      'agents',
      'tools',
    ]);
  });

  it('opens Personal when the mask revokes Account and suppresses denied foot actions', () => {
    const result = growNavigation(
      navigationFoot(full),
      {
        ...mask,
        children: { settings: ['personal'] },
      },
      empty,
      { path: '/console/settings/account', owner: 'settings' }
    );
    expect(ids(result.visible)).to.eql(['settings']);
    expect(result.owner).to.equal(null);
    expect(result.visible[0].href).to.equal('/console/settings/personal');
    expect(result.dormant).to.eql([]);
  });

  it('does not trust missing, stale or foreign projections', () => {
    const all = { ...empty, show_everything: true, revealed: ['people'] };
    for (const stale of [null, { ...mask, scope: 'two' }]) {
      const result = growNavigation(tree, stale, all);
      expect(result.visible).to.eql([]);
      expect(result.dormant).to.eql([]);
      expect(result.additions).to.eql([]);
    }
    const next = growNavigation(
      tree,
      { ...mask, scope: 'two' },
      { ...empty, scope: 'two' }
    );
    expect(ids(next.visible)).to.eql(permanent);
  });

  it('intersects every permission and capability with the server mask', () => {
    const cases: [string, string[], string[], string][] = [
      ['agents', ['view_agents'], [], '/console/agents'],
      ['people', ['view_users'], ['user_management'], '/console/people'],
      ['people', ['view_users'], ['rbac'], '/console/people/roles'],
      ['people', ['view_teams'], ['team_management'], '/console/people/teams'],
      [
        'people',
        ['view_users'],
        ['team_management'],
        '/console/people/invitations',
      ],
      [
        'people',
        ['invite_users'],
        ['user_management'],
        '/console/people/invitations',
      ],
      [
        'people',
        ['manage_users'],
        ['account_hierarchy'],
        '/console/people/access',
      ],
      [
        'devices',
        ['view_device_fleet'],
        ['fleet_coverage'],
        '/console/devices',
      ],
      ['tools', ['view_tools'], [], '/console/tools'],
      ['tools', ['view_policies'], [], '/console/tools'],
      ['models', ['view_ai_models'], [], '/console/models'],
      ['rules', ['view_policies'], ['policies_console'], '/console/rules'],
      ['rules', ['view_policies'], ['admin'], '/console/rules'],
      ['flows', ['view_flows'], [], '/console/flows'],
      ['flows', ['view_trackers'], [], '/console/flows/trackers'],
      ['runs', ['view_flows'], [], '/console/runs'],
      ['sessions', ['view_runtime_sessions'], [], '/console/sessions'],
      ['audit', ['view_audit_logs'], [], '/console/audit'],
      ['audit', ['view_policies'], [], '/console/audit/records'],
      ['audit', ['view_runtime_sessions'], [], '/console/audit/artifacts'],
      ['spend', ['view_cost'], [], '/console/spend'],
      ['reports', ['view_flows'], [], '/console/reports/delivery'],
      [
        'reports',
        ['view_cost'],
        ['governance_review'],
        '/console/reports/weekly-review',
      ],
      [
        'reports',
        ['view_policies'],
        ['governance_review'],
        '/console/reports/weekly-review',
      ],
      ['reports', ['view_agents'], [], '/console/reports/compliance'],
      [
        'invite',
        ['invite_users'],
        ['team_management'],
        '/console/people/invitations',
      ],
      ['emergency', ['manage_kill_switch'], [], '/console/emergency'],
    ];
    for (const [id, permissions, features, href] of cases) {
      function project(perms: string[], flags: string[]): NavEntry[] {
        const access: NavAccess = {
          can: (names) => names.some((name) => perms.includes(name)),
          feature: (name) => flags.includes(name),
          capability: (name) => flags.includes(name),
          fleetAllowed: perms.includes('view_device_fleet'),
          superuser: flags.includes('admin'),
          ciSetup: false,
        };
        const items = [...navigationTree(access), ...navigationFoot(access)];
        const result = growNavigation(
          items,
          mask,
          { ...empty, revealed: [id] },
          { outcomes: ['team'] }
        );
        return [...result.visible, ...result.dormant];
      }
      expect(
        project(permissions, features).find((e) => e.id === id)?.href,
        id
      ).to.equal(href);
      expect(ids(project([], features)), id).not.to.include(id);
      if (features.length)
        expect(ids(project(permissions, [])), id).not.to.include(id);
    }
  });
});

describe('saved outcome reveals', () => {
  it('restores the same ordered union on reload and filters it again on access changes', () => {
    const active = {
      ...mask,
      outcomes: ['govern', 'approve', 'automate', 'review', 'team'],
    };
    const first = growNavigation(tree, active, empty);
    const persisted = { ...empty, revealed: first.additions };
    expect(first.additions).to.eql([
      'agents',
      'people',
      'devices',
      'tools',
      'rules',
      'flows',
      'runs',
      'sessions',
      'spend',
      'reports',
    ]);
    const reload = growNavigation(
      tree,
      JSON.parse(JSON.stringify(active)),
      persisted
    );
    expect(ids(reload.visible)).to.eql(ids(first.visible));
    expect(reload.additions).to.eql([]);
    const revoked = growNavigation(
      tree,
      { ...active, children: { ...active.children, devices: [], rules: [] } },
      persisted
    );
    expect(ids([...revoked.visible, ...revoked.dormant])).not.to.include(
      'devices'
    );
    expect(ids([...revoked.visible, ...revoked.dormant])).not.to.include(
      'rules'
    );
    expect(ids(growNavigation(tree, active, persisted).visible)).to.eql(
      ids(first.visible)
    );
    expect(
      growNavigation(tree, { ...active, scope: 'two' }, persisted).visible
    ).to.eql([]);
    expect(
      ids(
        growNavigation(
          tree,
          { ...mask, scope: 'two' },
          { ...empty, scope: 'two' }
        ).visible
      )
    ).to.eql(permanent);
  });
});
