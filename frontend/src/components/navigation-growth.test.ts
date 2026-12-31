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
  permittedEntries,
  type NavigationMask,
  type Outcome,
} from './navigation-growth';
import { pageResults } from './console-launchers';
import { consolePage } from './console-page';
import { OUTCOME_CARDS } from '../utils/plan-catalogue';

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
      (name) =>
        permanent.includes(name) ||
        name === id ||
        (id === 'flows' && name === 'models')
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

  for (const basis of ['account', 'personal'] as const) {
    it(`shows Models alongside visible Flows without saving it for ${basis}`, () => {
      const scoped = { ...mask, basis };
      for (const result of [
        growNavigation(tree, { ...scoped, exists: { flows: true } }, empty),
        growNavigation(tree, scoped, empty, {
          owner: 'flows',
          path: '/console/flows',
        }),
        growNavigation(tree, scoped, { ...empty, revealed: ['flows'] }),
        growNavigation(tree, scoped, empty, { pending: new Set(['flows']) }),
      ]) {
        expect(ids(result.visible)).to.include.members(['flows', 'models']);
        expect(ids(result.dormant)).not.to.include('models');
        expect(result.additions).not.to.include('models');
      }
    });
  }

  it('respects moving either page to More even with a Flows pin and outcome', () => {
    for (const hidden of ['flows', 'models']) {
      const result = growNavigation(
        tree,
        mask,
        { ...empty, revealed: ['flows'], hidden: [hidden] },
        { outcomes: ['automate'] }
      );
      expect(ids(result.dormant)).to.include('models');
      expect(ids(result.visible)).not.to.include(hidden);
    }
  });

  it('requires both pages in the local tree and the server mask', () => {
    const pin = { ...empty, revealed: ['flows'] };
    for (const permission of ['view_flows', 'view_ai_models']) {
      const limited = navigationTree({
        ...full,
        can: (names) => !names.includes(permission),
      });
      expect(ids(growNavigation(limited, mask, pin).visible)).not.to.include(
        'models'
      );
    }
    for (const restriction of [
      { flows: ['trackers'] },
      { flows: ['runners'] },
      { models: [] },
    ]) {
      const partial = {
        ...mask,
        children: { ...mask.children, ...restriction },
      };
      const result = growNavigation(tree, partial, pin);
      expect(ids(result.visible)).to.include('flows');
      expect(ids(result.visible)).not.to.include('models');
    }
  });

  const outcomes: Record<Outcome, string[]> = {
    approve: ['agents', 'tools', 'rules'],
    review: ['flows', 'runs', 'spend'],
    govern: ['agents', 'rules', 'sessions'],
    automate: ['flows', 'runs'],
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
        outcomes: ['review', 'approve', 'review'],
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
      'models',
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
    expect(ids(result.dormant)).to.eql(['devices']);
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

  for (const [children, label, href] of [
    [['events', 'records', 'artifacts'], 'Audit log', '/console/audit'],
    [['records', 'artifacts'], 'Records', '/console/audit/records'],
    [['artifacts'], 'Artifacts', '/console/audit/artifacts'],
  ] as const)
    it(`names the audit entry ${label} with ${children.join(', ')} allowed`, () => {
      const entry = permittedEntries(tree, {
        ...mask,
        children: { ...mask.children, audit: [...children] },
      }).find(({ id }) => id === 'audit')!;
      expect(entry.label).to.equal(label);
      expect(entry.href).to.equal(href);
      expect(entry.links).to.have.length(children.length);
    });

  it('has no audit entry when none of its pages is allowed', () => {
    const entries = permittedEntries(tree, {
      ...mask,
      children: { ...mask.children, audit: [] },
    });
    expect(ids(entries)).not.to.include('audit');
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
        '/console/people/invitations?dialog=invite',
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

/** Every permission, an account with nothing in it, and one outcome. */
function dayOne(
  outcome: Outcome | null,
  fleet = true,
  exists: NavigationMask['exists'] = {}
): string[] {
  const access: NavAccess = { ...full, fleetAllowed: fleet };
  const children = { ...mask.children };
  if (!fleet) delete children.devices;
  const projected: NavigationMask = {
    ...mask,
    children,
    exists,
    outcomes: outcome ? [outcome] : [],
  };
  const links = [...navigationTree(access), ...navigationFoot(access)];
  return ids(growNavigation(links, projected, empty).visible);
}

describe('day-one destinations', () => {
  // Tree entries plus the foot (Invite people, Settings, Emergency stop),
  // with every group closed. More is a menu and is not counted.
  const counts: [Outcome | null, number][] = [
    [null, 6],
    ['approve', 9],
    ['review', 10],
    ['govern', 9],
    ['automate', 9],
    ['team', 15],
  ];
  for (const [outcome, count] of counts) {
    it(`shows ${count} links for ${outcome ?? 'no outcome'}`, () => {
      expect(dayOne(outcome)).to.have.length(count);
      if (outcome !== 'team') {
        expect(dayOne(outcome)).to.have.length.at.most(10);
        expect(dayOne(outcome, false)).to.have.length(count);
      }
    });
  }

  it('shows 14 links for the team outcome without fleet coverage', () => {
    expect(dayOne('team', false)).to.have.length(14);
    expect(dayOne('team', false)).not.to.include('devices');
  });

  it('starts governing with Agents, Rules and Sessions; Devices joins later', () => {
    const shown = dayOne('govern');
    expect(shown).to.include.members(['agents', 'rules', 'sessions']);
    expect(shown).not.to.include('devices');
    expect(dayOne('govern', true, { devices: true })).to.include('devices');
  });

  it('keeps the Start cards as the only table of starting sets', () => {
    for (const card of OUTCOME_CARDS) {
      const result = growNavigation(tree, mask, empty, {
        outcomes: [card.choice],
      });
      expect(result.additions, card.choice).to.eql(card.reveals);
    }
  });
});

describe('a member who cannot set the account up', () => {
  const everything = Object.fromEntries(
    Object.keys(mask.children).map((id) => [id, true])
  );
  const member: NavigationMask = {
    ...mask,
    basis: 'personal',
    outcomes: ['review', 'team'],
    exists: {},
    children: {
      home: ['briefing'],
      inbox: ['attention', 'approvals'],
      agents: ['agents'],
      tools: ['tools'],
      models: ['models'],
      rules: ['rules'],
      flows: ['flows', 'runners', 'trackers'],
      runs: ['runs'],
      sessions: ['sessions'],
      audit: ['events', 'records', 'artifacts'],
      spend: ['spend'],
      reports: ['delivery', 'compliance'],
      settings: ['personal'],
    },
  };
  const links = [...navigationTree(full), ...navigationFoot(full)];

  it('starts with Agents, Tools and Sessions, seven links with Settings', () => {
    // The account has everything; the person has made nothing yet.
    const result = growNavigation(tree, member, empty);
    expect(ids(result.visible)).to.eql([
      'home',
      'inbox',
      'agents',
      'tools',
      'sessions',
      'audit',
    ]);
    expect(ids(growNavigation(links, member, empty).visible)).to.have.length(7);
    expect(member.exists).to.eql({});
    expect(Object.keys(everything)).to.include('flows');
  });

  it('ignores the account outcomes: review adds no Flows, Runs or Spend', () => {
    const result = growNavigation(tree, member, empty, {
      outcomes: ['review'],
    });
    expect(ids(result.visible)).not.to.include.members([
      'flows',
      'runs',
      'spend',
    ]);
  });

  it('adds Flows from a flow the person created', () => {
    // The server sets the personal bit only for the person's own flow.
    const own = { ...member, exists: { flows: true } };
    expect(ids(growNavigation(tree, own, empty).visible)).to.include('flows');
    expect(ids(growNavigation(tree, member, empty).visible)).not.to.include(
      'flows'
    );
  });

  it('keeps everything the role may open under More, Show everything and Find', () => {
    const result = growNavigation(tree, member, empty);
    const reachable = ids([...result.visible, ...result.dormant]);
    const permittedIds = ids(permittedEntries(tree, member));
    expect(reachable).to.have.members(permittedIds);
    expect(ids(result.dormant)).to.eql([
      'models',
      'rules',
      'flows',
      'runs',
      'spend',
      'reports',
    ]);
    const all = growNavigation(tree, member, {
      ...empty,
      show_everything: true,
    });
    expect(ids(all.visible)).to.eql(permittedIds);
    const find = pageResults(
      permittedEntries(tree, member),
      permittedEntries(navigationFoot(full), member),
      full
    ).map((row) => row.id);
    for (const entry of permittedEntries(tree, member))
      for (const link of entry.links.length ? entry.links : [entry])
        expect(find, link.href).to.include(link.href);
  });

  it('a visit adds the entry, as for everyone', () => {
    const path = '/console/flows';
    const result = growNavigation(tree, member, empty, {
      owner: navOwner(path),
      path,
    });
    expect(result.additions).to.include('flows');
  });
});

describe('preferences saved before this change', () => {
  it('keep the same sidebar for an admin and a member', () => {
    // A stored row from before has no hidden list at all.
    const before = {
      scope: 'one',
      revealed: ['models', 'flows', 'runs', 'spend', 'reports'],
      show_everything: false,
    };
    for (const basis of ['account', 'personal'] as const) {
      const result = growNavigation(tree, { ...mask, basis }, before);
      expect(ids(result.visible), basis).to.include.members(before.revealed);
    }
    const admin = growNavigation(tree, { ...mask, basis: 'account' }, before);
    expect(ids(admin.visible)).to.eql([
      'home',
      'inbox',
      'models',
      'flows',
      'runs',
      'audit',
      'spend',
      'reports',
    ]);
  });
});

describe('entries moved to More', () => {
  const moved = {
    ...empty,
    revealed: ['reports', 'flows'],
    hidden: ['reports'],
  };

  it('stay under More whatever the evidence, an outcome or a visit says', () => {
    const path = '/console/reports/weekly-review';
    const result = growNavigation(
      tree,
      { ...mask, exists: { reports: true }, outcomes: ['team'] },
      moved,
      { owner: navOwner(path), path, outcomes: ['team'] }
    );
    expect(ids(result.visible)).not.to.include('reports');
    expect(ids(result.dormant)).to.include('reports');
    expect(result.additions).not.to.include('reports');
    // The current page is a moved entry: the shell marks More, not a row.
    expect(result.owner).to.equal('reports');
  });

  it('come back with Pin, and Show everything shows them without clearing', () => {
    const all = growNavigation(tree, mask, { ...moved, show_everything: true });
    expect(ids(all.visible)).to.include('reports');
    expect(all.additions).to.eql([]);
    const pinned = growNavigation(tree, mask, { ...moved, hidden: [] });
    expect(ids(pinned.visible)).to.include('reports');
  });
});

describe('Single sign-on in the Settings group', () => {
  const SSO = '/console/settings/account?tab=sso';
  const settings = (a: NavAccess, m: NavigationMask = mask): string[] => {
    const entry = growNavigation(navigationFoot(a), m, empty).visible.find(
      (e) => e.id === 'settings'
    );
    return entry?.links.map((link) => link.label) ?? [];
  };

  it('follows Sub-accounts for an account manager with the feature on', () => {
    const labels = settings(full);
    expect(labels[labels.indexOf('Sub-accounts') + 1]).to.equal(
      'Single sign-on'
    );
    const link = navigationFoot(full)
      .find((e) => e.id === 'settings')!
      .links.find((l) => l.label === 'Single sign-on')!;
    expect(link.href).to.equal(SSO);
    expect(
      consolePage('/console/settings/account', 'tab=sso', full).title
    ).to.equal('Single sign-on');
  });

  it('is absent without manage_account or without the feature', () => {
    const noManage: NavAccess = {
      ...full,
      can: (names) => !names.includes('manage_account'),
    };
    const noFeature: NavAccess = {
      ...full,
      feature: (name) => name !== 'enterprise_sso',
    };
    expect(settings(noManage)).not.to.include('Single sign-on');
    expect(settings(noFeature)).not.to.include('Single sign-on');
  });

  it('needs Account in the mask: a personal-only Settings has no link', () => {
    const personal = {
      ...mask,
      children: { ...mask.children, settings: ['personal'] },
    };
    expect(settings(full, personal)).not.to.include('Single sign-on');
    expect(settings(full, personal)).to.include('Security');
  });

  it('lists the section once on the Account page', () => {
    const page = consolePage('/console/settings/account', '', full);
    const labels = (page.sections ?? []).map((s) => s.label);
    expect(labels.filter((l) => l === 'Single sign-on')).to.have.length(1);
  });
});
