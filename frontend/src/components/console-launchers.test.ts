import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { Router } from '../router';
import {
  WORK_ACTIVITY,
  actionResults,
  catalogueActions,
  roleActions,
  addActionsFor,
  clearFindCache,
  findGroups,
  normalizeFindText,
  pageResults,
  rankFindLabel,
  searchNames,
  invitationDraft,
  findOnlyActions,
  NO_MATCH,
  FIND_DEBOUNCE_MS,
  type ConsoleAddMenu,
  type ConsoleFindDialog,
  type FindResult,
  type ObjectSearch,
} from './console-launchers';
import './console-launchers';
import {
  navigationFoot,
  navigationTree,
  type NavAccess,
} from './console-navigation';

/** Find and Add of the new console frame (issue #3235). */

it('opens authorized forms without promoting role changes to Add', () => {
  const roleAccess = {
    ...access([...ALL_PERMISSIONS, 'assign_roles']),
    feature: () => true,
  };
  const catalogue = {
    actions: ['person.invite', 'role.assign', 'tracker.connect'].map((id) => ({
      id,
      title: id,
      aliases: [],
      phrases: [],
      addable: id !== 'role.assign',
    })),
  } as unknown as import('../services/action-catalogue').ActionCatalogue;
  const forms = addActionsFor(
    roleAccess,
    navigationTree(roleAccess),
    navigationFoot(roleAccess)
  );
  const links = catalogueActions(forms, catalogue, true).map(
    (action) => action.href
  );
  expect(links).to.deep.equal([
    '/console/people?dialog=invite',
    '/console/flows/trackers?dialog=connect',
  ]);
  // Invite-only roles reach the new dialog on the page invite_users opens.
  expect(catalogueActions(forms, catalogue, false)[0].href).to.equal(
    '/console/people/invitations?dialog=invite'
  );
  expect(roleActions(roleAccess, true, catalogue)[0].href).to.equal(
    '/console/people/roles?dialog=assign'
  );
  expect(roleActions(access(), true, catalogue)).to.deep.equal([]);
  expect(roleActions(roleAccess, false, catalogue)).to.deep.equal([]);
  expect(roleActions(roleAccess, true)).to.deep.equal([]);
});

const ALL_PERMISSIONS = new Set([
  'view_agents',
  'manage_account',
  'manage_agents',
  'view_users',
  'view_teams',
  'invite_users',
  'view_tools',
  'manage_tools',
  'view_approvals',
  'create_mcp_servers',
  'view_ai_models',
  'create_ai_models',
  'view_policies',
  'manage_policies',
  'view_flows',
  'create_flows',
  'view_trackers',
  'create_trackers',
  'view_runtime_sessions',
  'view_audit_logs',
  'view_cost',
]);

function access(permissions: Iterable<string> = ALL_PERMISSIONS): NavAccess {
  const held = new Set(permissions);
  return {
    can: (wanted) => wanted.some((p) => held.has(p)),
    feature: (name) =>
      ['user_management', 'team_management', 'policies_console'].includes(name),
    capability: () => false,
    fleetAllowed: false,
    superuser: false,
    ciSetup: false,
  };
}

it('offers the reviewed rule editor only with all of its grants', () => {
  for (const grant of ['manage_tools', 'manage_policies', 'view_approvals']) {
    const held = new Set(ALL_PERMISSIONS);
    held.delete(grant);
    expect(
      launchers(access(held)).actions.some((a) => a.id === 'rule.create')
    ).to.equal(false);
  }
});

function launchers(a: NavAccess) {
  const tree = navigationTree(a);
  const foot = navigationFoot(a);
  const actions = addActionsFor(a, tree, foot);
  return {
    tree,
    foot,
    actions,
    pages: pageResults(tree, foot, a, a.can(['manage_account'])),
  };
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

describe('plain-text matching', () => {
  it('normalizes with NFKC, case folding and collapsed space', () => {
    expect(normalizeFindText('  Ｉｎｖｉｔｅ   A\tPerson ')).to.equal(
      'invite a person'
    );
  });

  it('ranks exact, phrase, word prefix, then all tokens', () => {
    expect(rankFindLabel('agents', 'Agents')).to.equal(0);
    expect(
      rankFindLabel('invite tom@example.com', 'Invite a person', ['invite'])
    ).to.equal(1);
    expect(rankFindLabel('pers', 'Invite a person')).to.equal(2);
    expect(rankFindLabel('person invite', 'Invite a person')).to.equal(3);
    expect(rankFindLabel('zebra', 'Invite a person')).to.equal(NO_MATCH);
    expect(rankFindLabel('', 'Agents')).to.equal(NO_MATCH);
  });

  it('separates an explicit Briefing visit from Home and the scoped Map', () => {
    const a = access();
    const { tree, foot, pages } = launchers(a);
    const results = pageResults(tree, foot, a, false, true);
    expect(findGroups('briefing', pages, [])[0].results[0].href).to.equal(
      '/console?tab=briefing'
    );
    expect(findGroups('dashboard', results, [])[0].results[0].href).to.equal(
      '/console'
    );
    expect(findGroups('map', results, [])[0].results[0].href).to.equal(
      '/console/map'
    );
    expect(findGroups('briefing', pageResults([], foot, a), [])).to.be.empty;
  });

  it('lists Rollout plan only when the account has a plan the person can read', () => {
    const a = access();
    const { tree, foot } = launchers(a);
    const without = pageResults(tree, foot, a, false, true, false);
    expect(without.some((p) => p.href === '/console/plan')).to.be.false;
    const withPlan = pageResults(tree, foot, a, false, true, true);
    const row = withPlan.find((p) => p.href === '/console/plan')!;
    expect(row.label).to.equal('Rollout plan');
    expect(findGroups('rollout', withPlan, [])[0].results[0].href).to.equal(
      '/console/plan'
    );
  });

  it('keeps exact titles and exact object names ahead of activity aliases', () => {
    const a = access();
    const { tree, foot } = launchers(a);
    const pages = pageResults(tree, foot, a, false, true);
    const exact: FindResult = {
      href: '/console/flows/1',
      icon: 'diagram-3',
      detail: 'Flow',
      kind: 'object',
      id: 'flow:1',
      label: 'Fleet map',
    };
    const matches = (query: string): string[] =>
      findGroups(query, pages, [WORK_ACTIVITY], [exact]).flatMap((group) =>
        group.results.map((r) => r.id)
      );
    expect(matches('map')[0]).to.equal('/console/map');
    expect(matches('Ｆｌｅｅｔ   map')).to.deep.equal([
      exact.id,
      WORK_ACTIVITY.id,
    ]);
    expect(matches('open fleet map')).to.deep.equal([WORK_ACTIVITY.id]);
    expect(matches('work activity')).to.deep.equal([WORK_ACTIVITY.id]);
  });

  it('offers Map only for a permitted Home with a registered map destination', () => {
    const a = access();
    const { tree, foot, pages } = launchers(a);
    expect(pages.some((row) => row.href === '/console/map')).to.be.false;
    expect(
      pageResults(tree, foot, a, false, true).some(
        (row) => row.href === '/console/map'
      )
    ).to.be.true;
    expect(
      pageResults([], foot, a, false, true).some(
        (row) => row.href === '/console/map'
      )
    ).to.be.false;
  });

  it('puts exact object names ahead of partial pages and session aliases', () => {
    const { pages } = launchers(access());
    const row: FindResult = {
      kind: 'object',
      id: 'flow:1',
      group: 'Flows',
      label: 'Flow',
      detail: 'Flow',
      icon: 'diagram-3',
      href: '/console/flows/1',
    };
    const session: FindResult = {
      ...row,
      id: 'session:1',
      group: 'Sessions',
      label: 'A session',
      aliases: ['flow'],
    };
    const results = findGroups('flow', pages, [], [session, row]).flatMap(
      (g) => g.results
    );
    expect(results[0].id).to.equal('flow:1');
    const combined = findGroups(
      'Flow',
      pages,
      [],
      [
        row,
        { ...row, id: 'flow:2', label: 'Flow template' },
        { ...session, label: 'Flow' },
      ]
    ).flatMap((group) => group.results);
    expect(combined.slice(0, 2).map((match) => match.id)).to.deep.equal([
      'flow:1',
      'session:1',
    ]);
    expect(rankFindLabel('sso', 'Processor review')).to.equal(NO_MATCH);
    expect(findGroups('start', pages, [])[0].results[0].href).to.equal(
      '/console/start'
    );
    expect(findGroups('start', launchers(access([])).pages, [])).to.be.empty;
  });

  it('matches accented text by its own letters', () => {
    expect(rankFindLabel('café', 'Café reports')).to.equal(2);
  });

  it('lists permitted pages before any words, and groups in fixed order', () => {
    const { pages, actions } = launchers(access());
    const empty = findGroups('', pages, actionResults(actions));
    expect(empty.map((g) => g.label)).to.eql(['Pages']);
    const groups = findGroups('flow', pages, actionResults(actions), [
      {
        kind: 'object',
        id: 'agent:1',
        label: 'Flow bot',
        detail: 'Agent',
        icon: 'robot',
        href: '/console/agents/1',
      },
    ]);
    expect(groups.map((g) => g.label)).to.eql(['Pages', 'Agents', 'Actions']);
    expect(groups[1].results.map((r) => r.label)).to.include('Flow bot');
    expect(groups[2].results.map((r) => r.label)).to.eql(['New flow']);
  });

  it('puts all exact object names ahead of pages and partial matches', () => {
    const { pages, actions } = launchers(access());
    const object = (label: string, group: string): FindResult => ({
      kind: 'object',
      id: group + label,
      group,
      label,
      detail: group,
      icon: 'robot',
      href: '/console/flows/example',
    });
    const results = findGroups('  Ｆlow ', pages, actionResults(actions), [
      object('Flow report', 'Sessions'),
      object('Flow', 'Flows'),
      object('Flow bot', 'Agents'),
      object('FLOW', 'Agents'),
    ]).flatMap((group) => group.results);
    expect(results.slice(0, 2).map((row) => row.id)).to.have.members([
      'FlowsFlow',
      'AgentsFLOW',
    ]);
    expect(results.filter((row) => row.kind === 'object')).to.have.length(4);
    expect(results[2].kind).to.equal('page');
  });

  it('does not match an acronym inside an unrelated name', () => {
    const { pages } = launchers(access([...ALL_PERMISSIONS, 'manage_account']));
    const matches = findGroups(
      'sso',
      pages,
      [],
      [
        {
          kind: 'object',
          id: 'example',
          group: 'Flows',
          label: 'Lesson review',
          detail: 'Flow',
          icon: 'diagram-2',
          href: '/console/flows/example',
        },
      ]
    );
    expect(
      matches.flatMap((group) => group.results.map((row) => row.href))
    ).to.eql(['/console/settings/account?tab=sso']);
  });

  it('keeps duplicate names apart by id and drops exact duplicates', () => {
    const row = (id: string): FindResult => ({
      kind: 'object',
      id,
      label: 'Same',
      detail: 'Agent',
      icon: 'robot',
      href: `/console/agents/${id}`,
    });
    const groups = findGroups('same', [], [], [row('b'), row('a'), row('a')]);
    expect(groups[0].results.map((r) => r.id)).to.eql(['a', 'b']);
  });
});

describe('Add descriptors', () => {
  it('offers every permitted launcher in tree order with its existing form', () => {
    const { actions } = launchers(access());
    expect(actions.map((a) => [a.label, a.place, a.href])).to.eql([
      ['Add an agent', 'Agents', '/console/agents'],
      ['Onboard agents', 'Agents', '/console/agents?dialog=onboard'],
      [
        'Connect an agent',
        'Connections',
        '/console/agents/connections?dialog=connect',
      ],
      ['Invite a person', 'People', '/console/people/invitations'],
      ['Connect a server', 'Tools', '/console/tools'],
      ['Add a model', 'Models', '/console/models'],
      ['Write a rule', 'Rules', '/console/rules/edit'],
      ['New flow', 'Flows', '/console/flows/new'],
      ['Connect a tracker', 'Flows', '/console/flows/trackers'],
    ]);
  });

  it('needs both the creation permission and the page that holds the form', () => {
    const readOnly = [...ALL_PERMISSIONS].filter(
      (p) =>
        !p.startsWith('create_') &&
        !p.startsWith('manage_') &&
        p !== 'invite_users'
    );
    expect(launchers(access(readOnly)).actions.map((a) => a.id)).to.eql([
      'agent.connect',
    ]);
    // Creation without the page: nothing to open.
    expect(
      launchers(access(['create_flows', 'create_ai_models'])).actions
    ).to.eql([]);
    expect(
      launchers(access(['view_ai_models', 'create_ai_models'])).actions.map(
        (a) => a.id
      )
    ).to.eql(['model.create']);
  });

  it('maps historic vocabulary and tab names only to permitted destinations', () => {
    const { pages, actions } = launchers(access());
    for (const [query, href] of Object.entries({
      users: '/console/people',
      coworkers: '/console/people',
      directory: '/console/people',
      policies: '/console/rules',
      overview: '/console',
      cost: '/console/spend',
      executions: '/console/runs',
      budget: '/console/spend/budgets',
      'tool set': '/console/tools/tool-sets',
      'approval route': '/console/inbox/approval-routes',
      extension: '/console/agents/extensions',
      sso: '/console/settings/account?tab=sso',
      'sign-on': '/console/settings/account?tab=sso',
      connections: '/console/agents/connections',
      preview: '/console/agents/connections',
      presets: '/console/flows/new',
      'create flow': '/console/flows/new',
      build: '/console/flows/new',
    })) {
      const matches = findGroups(query, pages, actionResults(actions)).flatMap(
        (g) => g.results
      );
      expect(
        matches.map((row) => row.href),
        query
      ).to.include(href);
    }
    const reader = launchers(access(['view_runtime_sessions']));
    for (const query of [
      'users',
      'coworkers',
      'directory',
      'policies',
      'budget',
      'connections',
      'preview',
      'cost',
      'presets',
      'build',
    ])
      expect(findGroups(query, reader.pages, []), query).to.eql([]);
  });

  it('limits preview to its administrator host and access grants to the hierarchy', () => {
    const member = access(['view_tools', 'view_agents']);
    const { tree, foot } = launchers(member);
    for (const phrase of ['give access', 'grant access']) {
      expect(findGroups(phrase, pageResults(tree, foot, member), [])).to.be
        .empty;
      const results = findGroups(
        phrase,
        pageResults(tree, foot, member, true),
        []
      );
      expect(
        results.flatMap((group) => group.results.map((result) => result.href))
      ).to.deep.equal(['/console/tools?setup=access']);
    }
    expect(findGroups('preview', pageResults(tree, foot, member), [])).to.be
      .empty;
    expect(
      findGroups('test a call', pageResults(tree, foot, member, true), [])[0]
        .results[0].detail
    ).to.contain('Test a call');
    const hierarchy = access(['manage_users']);
    hierarchy.capability = (name) => name === 'account_hierarchy';
    expect(
      findGroups('access', launchers(hierarchy).pages, [])[0].results[0].href
    ).to.equal('/console/people/access');
  });

  it('never restores masked tabs or an invitation host via the local profile', () => {
    const a = access();
    const { tree, foot } = launchers(a);
    const restricted = tree
      .filter((entry) => entry.id !== 'tools')
      .map((entry) => ({
        ...entry,
        links: entry.links.filter(
          (link) => link.href !== '/console/people/invitations'
        ),
      }));
    const pages = pageResults(restricted, foot, a, true);
    expect(pages.map((row) => row.href)).not.to.include(
      '/console/agents/connections'
    );
    const routes = '/console/inbox/approval-routes';
    expect(pages.map((row) => row.href)).to.include(routes);
    expect(
      launchers(access(['view_approvals'])).pages.map((row) => row.href)
    ).to.include(routes);
    expect(
      launchers(access(['view_tools'])).pages.map((row) => row.href)
    ).not.to.include(routes);
    expect(
      addActionsFor(a, restricted, foot).some(
        (row) => row.id === 'person.invite'
      )
    ).to.be.false;
  });

  it('requires an authorized pause action, an editor and the Flows child', () => {
    const editor = access(['view_flows', 'edit_flows']);
    const { tree } = launchers(editor);
    const catalogue = {
      actions: [
        {
          id: 'flow.pause',
          title: 'Pause flow',
          aliases: [],
          phrases: ['pause flow'],
        },
      ],
    } as import('../services/action-catalogue').ActionCatalogue;
    expect(findOnlyActions(editor, tree, catalogue).map((a) => a.id)).to.eql([
      'flow.pause',
    ]);
    expect(findOnlyActions(editor, tree)).to.be.empty;
    expect(findOnlyActions(access(['view_flows']), tree, catalogue)).to.be
      .empty;
    expect(findOnlyActions(editor, [], catalogue)).to.be.empty;
    expect(launchers(access(['view_trackers', 'manage_trackers'])).actions).to
      .be.empty;
  });

  it('selects the invitation action on Enter with or without directory access', () => {
    for (const a of [access(), access(['invite_users'])]) {
      const { actions, pages } = launchers(a);
      const groups = findGroups('invite', pages, actionResults(actions));
      expect(groups[0].results[0].id).to.equal('person.invite');
      expect(findGroups('invitations', pages, [])[0].results[0].href).to.equal(
        '/console/people/invitations'
      );
    }
  });

  it('only suggests one valid, anchored address, preserving its spelling', () => {
    expect(
      invitationDraft('person.invite', '  INVITE  One+Test@example.com  ')
    ).to.equal('One+Test@example.com');
    for (const text of [
      'invite user',
      'invite x@example.com admin',
      'invite a@example.com,b@example.com',
      'invite <b>@example.com',
      'please invite x@example.com',
    ])
      expect(invitationDraft('person.invite', text)).to.be.undefined;
    expect(invitationDraft('model.add', 'invite a@example.com')).to.be
      .undefined;
  });

  it('finds old names and moved tabs without revealing forbidden pages', () => {
    const { pages } = launchers(access([...ALL_PERMISSIONS, 'manage_account']));
    const restricted = launchers(access([])).pages;
    for (const [text, path] of Object.entries({
      users: 'people',
      policies: 'rules',
      cost: 'spend',
      executions: 'runs',
      budget: 'spend/budgets',
      'tool set': 'tools/tool-sets',
      'approval route': 'inbox/approval-routes',
      extension: 'agents/extensions',
      'sign-on': 'settings/account?tab=sso',
      sso: 'settings/account?tab=sso',
      yaml: 'rules/policy-file',
      preview: 'rules/policy-file',
      'connected clients': 'agents/connections',
    })) {
      const matches = findGroups(text, pages, [])[0]?.results;
      expect(
        matches?.map((row) => row.href),
        text
      ).to.include('/console/' + path);
      expect(findGroups(text, restricted, []), text).to.deep.equal([]);
    }
    expect(findGroups('overview', restricted, [])[0].results[0].href).to.equal(
      '/console'
    );
    expect(new Set(pages.map((row) => row.href)).size).to.equal(pages.length);
  });

  it('matches task words only where the destination or form is available', () => {
    const allowed = access([
      ...ALL_PERMISSIONS,
      'manage_users',
      'manage_kill_switch',
    ]);
    allowed.capability = (key) => key === 'account_hierarchy';
    allowed.ciSetup = true;
    const member = access(['view_users']);
    member.capability = allowed.capability;
    expect(
      findGroups('access', launchers(member).pages, []).flatMap((group) =>
        group.results.map((row) => row.href)
      )
    ).not.to.include('/console/people/access');
    const { pages, actions } = launchers(allowed);
    for (const [query, path] of Object.entries({
      access: 'people/access',
      'ci connections': 'agents/connections/ci',
      connections: 'agents/connections',
      'create flow': 'flows/new',
      presets: 'flows/new',
      build: 'flows/new',
      'connect a model': 'models',
    })) {
      const match = findGroups(query, pages, actionResults(actions)).flatMap(
        (g) => g.results
      );
      expect(match[0]?.href, query).to.equal('/console/' + path);
      // A person without the permission is not offered that destination.
      // ("access" still finds API keys by its other name, access token.)
      expect(
        findGroups(query, launchers(access([])).pages, [])
          .flatMap((g) => g.results)
          .map((row) => row.href),
        query
      ).not.to.include('/console/' + path);
    }
  });

  it('only finds pages of the permitted tree', () => {
    const { pages } = launchers(access(['view_ai_models']));
    const hrefs = pages.map((p) => p.href);
    expect(hrefs).to.include('/console/models');
    expect(hrefs).to.not.include('/console/agents');
    expect(hrefs).to.not.include('/console/audit');
  });
});

describe('console-find-dialog', () => {
  let go: sinon.SinonStub;
  // Docs rows open a new tab; a real one would leave the test page.
  let open: sinon.SinonStub;

  beforeEach(() => {
    go = sinon.stub(Router, 'go').returns(true);
    open = sinon.stub(window, 'open').returns(null);
    clearFindCache();
  });

  afterEach(async () => {
    go.restore();
    open.restore();
    clearFindCache();
    await setViewport({ width: 1280, height: 800 });
  });

  async function render(search: ObjectSearch | null = null, a = access()) {
    const { pages, actions } = launchers(a);
    const el = await fixture<ConsoleFindDialog>(
      html`<console-find-dialog
        .pages=${pages}
        .actions=${actionResults(actions)}
        .search=${search}
        scope="u1:acc1"
      ></console-find-dialog>`
    );
    return el;
  }

  const root = (el: ConsoleFindDialog) => el.shadowRoot!;
  const input = (el: ConsoleFindDialog) =>
    root(el).querySelector('input.words') as HTMLInputElement;
  // Console rows only: docs rows are local help, covered in find-help.test.ts.
  const options = (el: ConsoleFindDialog) => [
    ...root(el).querySelectorAll<HTMLElement>(
      '[role="option"]:not([data-kind="doc"])'
    ),
  ];

  async function type(el: ConsoleFindDialog, words: string) {
    const field = input(el);
    field.value = words;
    field.dispatchEvent(new Event('input'));
    await el.updateComplete;
  }

  function key(el: ConsoleFindDialog, k: string) {
    input(el).dispatchEvent(
      new KeyboardEvent('keydown', { key: k, bubbles: true })
    );
  }

  it('scrolls long Find results without moving the buttons or header', async () => {
    await setViewport({ width: 1024, height: 600 });
    const el = await render();
    await el.open();
    const dialog = root(el).querySelector('dialog')!;
    const body = dialog.querySelector<HTMLElement>('.body')!;
    const footer = dialog.querySelector('footer')!;
    expect(body.scrollHeight).to.be.greaterThan(body.clientHeight);
    const inputTop = input(el).getBoundingClientRect().top;
    body.scrollTop = body.scrollHeight;
    expect(input(el).getBoundingClientRect().top).to.equal(inputTop);
    expect(dialog.scrollHeight).to.equal(dialog.clientHeight);
    expect(footer.getBoundingClientRect().bottom).to.be.at.most(innerHeight);
    expect(options(el).at(-1)!.getBoundingClientRect().bottom).to.be.at.most(
      footer.getBoundingClientRect().top
    );
  });

  it('only includes session titles for explicitly submitted words', async () => {
    const el = await render();
    let finish!: (rows: FindResult[]) => void;
    const search = sinon
      .stub()
      .callsFake(
        () => new Promise<FindResult[]>((resolve) => (finish = resolve))
      );
    el.sessionSearch = search;
    await el.open();
    const button = () =>
      root(el).querySelector<HTMLButtonElement>('.search-sessions')!;
    expect(root(el).textContent).to.contain('Session searches are logged.');
    expect(button().disabled).to.be.true;
    for (const words of ['invite a member', 'reader@example.com', '   ']) {
      await type(el, words);
      expect(button().disabled).to.be.true;
    }
    await type(el, 'Build');
    expect(search.called).to.be.false;
    button().click();
    expect(search.calledOnceWith('build')).to.be.true;
    expect(root(el).activeElement).to.equal(input(el));
    const signal = search.firstCall.args[1] as AbortSignal;
    await type(el, 'Rules');
    expect(signal.aborted).to.be.true;
    finish([
      {
        kind: 'object',
        label: 'Rules',
        group: 'Sessions',
        detail: 'Session',
        icon: 'chat',
        id: 'old',
        href: '/console/sessions/old',
      },
    ]);
    await sleep(FIND_DEBOUNCE_MS + 20);
    expect(search.calledOnce).to.be.true;
    expect(root(el).querySelector('[data-kind=object]')).to.equal(null);
    expect(options(el)[0].dataset.href).to.equal('/console/rules');
    expect(button().disabled).to.be.false;
    button().click();
    el.scope = 'other';
    await el.updateComplete;
    expect(search.lastCall.args[1].aborted).to.be.true;
    expect(input(el).value).to.equal('');
    expect(button().disabled).to.be.true;
  });

  it('keeps exact objects and the chosen result when an explicit session read fails or arrives late', async () => {
    const exact: FindResult = {
      kind: 'object',
      label: 'Compile',
      group: 'Flows',
      detail: 'Flow',
      icon: 'diagram-2',
      id: 'flow',
      href: '/console/flows/example',
    };
    const el = await render(async () => [
      exact,
      {
        ...exact,
        label: 'Compile logs',
        id: 'second',
        href: '/console/flows/second',
      },
    ]);
    const search = sinon.stub();
    search.onFirstCall().rejects(new Error('Unavailable'));
    search.onSecondCall().resolves([
      {
        ...exact,
        id: 'session',
        group: 'Sessions',
        href: '/console/sessions/example?mode=replay',
      },
    ]);
    el.sessionSearch = search;
    await el.open();
    await type(el, 'compile');
    await waitUntil(() => options(el).length === 2);
    const button =
      root(el).querySelector<HTMLButtonElement>('.search-sessions')!;
    button.click();
    await waitUntil(() =>
      root(el).textContent!.includes('Session search failed')
    );
    expect(options(el)[0].dataset.href).to.equal(exact.href);
    key(el, 'ArrowDown');
    button.click();
    await waitUntil(() => options(el).length === 3);
    expect(
      root(el).querySelector<HTMLElement>('[aria-selected=true]')?.dataset.href
    ).to.equal('/console/flows/second');
    expect(button.disabled).to.be.true;
    key(el, 'Enter');
    expect(go.calledOnceWith('/console/flows/second')).to.be.true;
  });

  it('only opens a mounted, enabled support assistant and never navigates', async () => {
    const el = await render();
    await el.open();
    await type(el, 'support');
    expect(options(el)).to.be.empty;
    el.supportEnabled = true;
    const host = await fixture(html`<support-assistant></support-assistant>`);
    await type(el, 'support');
    expect(options(el)).to.be.empty;
    Object.defineProperty(host, 'available', { value: true });
    el.supportEnabled = false;
    await type(el, 'support');
    expect(options(el)).to.be.empty;
    el.supportEnabled = true;
    const opened = sinon.spy();
    window.addEventListener('preloop-open-support', opened);
    try {
      await el.open();
      await type(el, 'support');
      key(el, 'Enter');
      expect(opened.calledOnce).to.be.true;
      expect(go.called).to.be.false;
      await el.open();
      await type(el, 'support');
      host.remove();
      key(el, 'Enter');
      expect(opened.calledOnce).to.be.true;
    } finally {
      window.removeEventListener('preloop-open-support', opened);
    }
  });

  it('opens from its trigger as a labelled modal with focus in the combobox', async () => {
    const el = await render();
    const trigger = root(el).querySelector(
      'button.trigger'
    ) as HTMLButtonElement;
    expect(trigger.textContent).to.contain('Find or ask');
    trigger.click();
    await waitUntil(() => el.isOpen);
    await el.updateComplete;
    const dialog = root(el).querySelector('dialog')!;
    expect(dialog.open).to.equal(true);
    expect(dialog.getAttribute('aria-labelledby')).to.exist;
    expect(root(el).activeElement).to.equal(input(el));
    expect(input(el).getAttribute('role')).to.equal('combobox');
  });

  it('opens with Cmd/Ctrl+K pressed anywhere on the page', async () => {
    const el = await render();
    document.body.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'K', ctrlKey: true, bubbles: true })
    );
    await waitUntil(() => el.isOpen, 'Find did not open');
    el.close();
    el.remove();
    document.body.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'k', metaKey: true, bubbles: true })
    );
    expect(el.isOpen).to.equal(false);
  });

  it('opens from a nested filter that consumes keys and returns focus to it', async () => {
    const el = await render();
    const host = await fixture<HTMLElement>(html`<div></div>`);
    const field = document.createElement('input');
    host.attachShadow({ mode: 'open' }).append(field);
    field.addEventListener('keydown', (event) => event.stopPropagation());
    field.focus();
    field.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'k',
        ctrlKey: true,
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(() => el.isOpen);
    await el.updateComplete;
    el.close();
    expect(host.shadowRoot!.activeElement).to.equal(field);
  });

  it('opens the same dialog from focus() (Cmd/Ctrl+K and the phone bar)', async () => {
    const el = await render();
    el.focus();
    await waitUntil(() => el.isOpen);
  });

  it('shows plain results with no model and no Ask', async () => {
    const el = await render();
    await el.open();
    await type(el, 'invite');
    const text = root(el).textContent!;
    expect(text).to.contain('Invite a person');
    expect(text).to.not.contain('Ask the Preloop agent');
    expect(text).to.not.contain('Preloop agent');
    expect(root(el).querySelector('footer')!.textContent).to.not.contain('Ask');
  });

  it('moves the active option with the arrows and opens it with Enter', async () => {
    const el = await render();
    await el.open();
    await type(el, 'flow');
    const warm = sinon.spy();
    const opened = sinon.spy();
    el.addEventListener('find-open', opened);
    el.warm = warm;
    const first = options(el)[0];
    first.dispatchEvent(new PointerEvent('pointerenter'));
    expect(warm.calledWith(first.dataset.href)).to.be.true;
    expect(first.getAttribute('aria-selected')).to.equal('true');
    expect(input(el).getAttribute('aria-activedescendant')).to.equal(first.id);
    key(el, 'ArrowDown');
    await el.updateComplete;
    const second = options(el)[1];
    expect(warm.calledWith(second.dataset.href)).to.be.true;
    expect(second.getAttribute('aria-selected')).to.equal('true');
    key(el, 'Enter');
    await el.updateComplete;
    expect(go.calledOnceWith(second.dataset.href)).to.equal(true);
    expect(opened.firstCall.args[0].detail).to.equal(second.dataset.href);
    expect(el.isOpen).to.equal(false);
  });

  for (const move of [false, true]) {
    it(`opens the ${move ? 'chosen row' : 'exact name'} when server results arrive`, async () => {
      const el = await render(async () => [
        {
          kind: 'object',
          group: 'Flows',
          label: 'Flow',
          id: 'example',
          detail: 'Flow',
          icon: 'diagram-2',
          href: '/console/flows/example',
        },
      ]);
      await el.open();
      await type(el, 'flow');
      const target = move
        ? options(el)[1].dataset.href
        : '/console/flows/example';
      if (move) key(el, 'ArrowDown');
      await waitUntil(() =>
        options(el).some((o) => o.dataset.kind === 'object')
      );
      expect(options(el)[0].dataset.kind).to.equal('object');
      key(el, 'Enter');
      expect(go.firstCall.args[0]).to.equal(target);
    });
  }

  it('opens an action as its existing form and never writes', async () => {
    const fetchSpy = sinon.spy(window, 'fetch');
    try {
      const search = sinon.stub().resolves([]);
      const el = await render(search);
      el.launch = sinon.spy();
      await el.open();
      await type(el, 'invite one@example.com');
      expect(root(el).querySelector('button.primary')!.textContent).to.contain(
        'Open dialog'
      );
      await sleep(FIND_DEBOUNCE_MS + 30);
      expect(search.called).to.be.false;
      const action = options(el).find((o) => o.dataset.kind === 'action')!;
      expect(action.textContent).to.contain('Invite a person');
      action.click();
      expect(go.called).to.be.false;
      expect(
        (el.launch as sinon.SinonSpy).calledOnceWith(
          'person.invite',
          'one@example.com'
        )
      ).to.be.true;
      const apiCalls = fetchSpy
        .getCalls()
        .map((c) => String(c.args[0]))
        .filter((url) => url.includes('/api/'));
      expect(apiCalls).to.eql([]);
    } finally {
      fetchSpy.restore();
    }
  });

  it('disables the primary without a selection and says so', async () => {
    const el = await render();
    await el.open();
    await type(el, 'qqqqzzzz');
    const primary = root(el).querySelector(
      'button.primary'
    ) as HTMLButtonElement;
    expect(primary.disabled).to.equal(true);
    expect(root(el).textContent).to.contain('No matches');
  });

  it('closes with Escape, keeps the page and returns focus', async () => {
    const el = await render();
    const trigger = root(el).querySelector(
      'button.trigger'
    ) as HTMLButtonElement;
    trigger.click();
    await waitUntil(() => el.isOpen);
    await type(el, 'agents');
    key(el, 'Escape');
    await el.updateComplete;
    expect(el.isOpen).to.equal(false);
    expect(go.called).to.equal(false);
    expect(root(el).activeElement).to.equal(trigger);
  });

  it('treats returned names as text, never markup', async () => {
    const search: ObjectSearch = async () => [
      {
        kind: 'object',
        id: 'agent:x',
        label: '<img src=x onerror=alert(1)>Bot',
        detail: 'Agent',
        icon: 'robot',
        href: '/console/agents/x',
      },
    ];
    const el = await render(search);
    await el.open();
    await type(el, 'bot');
    await waitUntil(() => options(el).some((o) => o.dataset.kind === 'object'));
    expect(root(el).querySelector('[role="listbox"] img')).to.equal(null);
  });

  it('merges scoped server matches after local ones, debounced, latest only', async () => {
    const seen: string[] = [];
    const search: ObjectSearch = async (q) => {
      seen.push(q);
      // The earlier query answers last.
      await sleep(q === 'ag' ? 80 : 5);
      return [
        {
          kind: 'object',
          id: `agent:${q}`,
          label: `Agent ${q}`,
          detail: 'Agent',
          icon: 'robot',
          href: `/console/agents/${q}`,
        },
      ];
    };
    const el = await render(search);
    await el.open();
    await type(el, 'ag');
    // Local pages paint at once, with a reserved row for the server.
    expect(options(el).map((o) => o.textContent)).to.satisfy((t: string[]) =>
      t.some((x) => x!.includes('Agents'))
    );
    expect(root(el).querySelector('[data-testid="find-server-row"]')).to.exist;
    await sleep(FIND_DEBOUNCE_MS + 20);
    await type(el, 'agent');
    await sleep(FIND_DEBOUNCE_MS + 150);
    await el.updateComplete;
    const objects = options(el).filter((o) => o.dataset.kind === 'object');
    expect(objects.map((o) => o.dataset.href)).to.eql([
      '/console/agents/agent',
    ]);
    expect(seen).to.include('agent');
  });

  it('selects a late exact name unless the reader moved the selection', async () => {
    const el = await render(async () => [
      {
        kind: 'object',
        id: 'flow:1',
        label: 'Flow',
        group: 'Flows',
        detail: 'Flow',
        icon: 'diagram-3',
        href: '/console/flows/1',
      },
    ]);
    await el.open();
    await type(el, 'flow');
    await waitUntil(() => options(el)[0]?.dataset.href === '/console/flows/1');
    key(el, 'Enter');
    expect(go.calledWith('/console/flows/1')).to.be.true;
    clearFindCache();
    await el.open();
    await type(el, 'flow');
    key(el, 'ArrowDown');
    const chosen = options(el)[1].dataset.href;
    await waitUntil(() => options(el)[0]?.dataset.href === '/console/flows/1');
    expect(
      root(el).querySelector<HTMLElement>('[aria-selected="true"]')?.dataset
        .href
    ).to.equal(chosen);
  });

  it('waits honestly and keeps the selected action when objects arrive', async () => {
    const el = await render(async (q) => [
      {
        kind: 'object',
        id: 'flow:1',
        label: q,
        detail: 'Flow',
        icon: 'robot',
        href: '/console/flows/1',
      },
    ]);
    const launch = sinon.spy();
    el.launch = launch;
    await el.open();
    await type(el, 'unknown');
    expect(
      root(el).querySelector('[data-testid="find-server-row"]')!.textContent
    ).to.contain('Searching');
    expect(root(el).textContent).not.to.contain('Pages above');
    await type(el, 'create flow');
    expect(options(el).map((row) => row.dataset.kind)).to.eql(['action']);
    // Choose the action explicitly; docs rows may follow it in the list.
    key(el, 'ArrowDown');
    await el.updateComplete;
    key(el, 'ArrowUp');
    await waitUntil(() => options(el).length === 2);
    key(el, 'Enter');
    expect(launch.calledOnceWith('flow.create')).to.be.true;
    expect(go.called).to.be.false;
  });

  it('promises an open match only when a local result exists', async () => {
    const el = await render(async () => []);
    await el.open();
    await type(el, 'zzqx');
    const text = () =>
      root(el).querySelector('[data-testid=find-server-row]')?.textContent;
    expect(text()).to.contain('Searching');
    expect(text()).not.to.contain('open');
    await type(el, 'agents');
    expect(text()).to.contain('open');
  });

  it('keeps the words and offers Retry when server matches fail', async () => {
    let fail = true;
    const search: ObjectSearch = async () => {
      if (fail) throw new Error('offline');
      return [];
    };
    const el = await render(search);
    await el.open();
    await type(el, 'agents');
    await waitUntil(() =>
      root(el).querySelector('[data-testid="find-server-error"]')
    );
    expect(root(el).textContent).to.contain('More results could not load.');
    // Local matches stay usable.
    expect(options(el).length).to.be.greaterThan(0);
    fail = false;
    (root(el).querySelector('button.retry') as HTMLElement).click();
    await sleep(FIND_DEBOUNCE_MS + 30);
    await el.updateComplete;
    expect(input(el).value).to.equal('agents');
    expect(
      root(el).querySelector('[data-testid="find-server-error"]')
    ).to.equal(null);
  });

  it('forgets matches of the previous account before showing the next', async () => {
    let calls = 0;
    const search: ObjectSearch = async () => {
      calls++;
      return [
        {
          kind: 'object',
          id: 'agent:old',
          label: 'Old account bot',
          detail: 'Agent',
          icon: 'robot',
          href: '/console/agents/old',
        },
      ];
    };
    const el = await render(search);
    await el.open();
    await type(el, 'bot');
    await waitUntil(() => options(el).some((o) => o.dataset.kind === 'object'));
    el.scope = 'u1:acc2';
    await el.updateComplete;
    await el.updateComplete;
    expect(input(el).value).to.equal('');
    expect(root(el).textContent).to.not.contain('Old account bot');
    // Typing again asks the server again: nothing came from the old cache.
    calls = 0;
    let painted = false;
    const field = input(el);
    field.value = 'bot';
    field.dispatchEvent(new Event('input'));
    await el.updateComplete;
    painted = root(el).textContent!.includes('Old account bot');
    expect(painted).to.equal(false);
    await waitUntil(() => calls === 1);
  });

  it('forgets cached matches on sign-in change', async () => {
    const search: ObjectSearch = async () => [
      {
        kind: 'object',
        id: 'agent:1',
        label: 'Cached bot',
        detail: 'Agent',
        icon: 'robot',
        href: '/console/agents/1',
      },
    ];
    const el = await render(search);
    await el.open();
    await type(el, 'bot');
    await waitUntil(() => options(el).some((o) => o.dataset.kind === 'object'));
    await type(el, '');
    window.dispatchEvent(new CustomEvent('auth-change'));
    await type(el, 'bot');
    // No cache hit: the object row is not painted before the server answers.
    expect(options(el).some((o) => o.dataset.kind === 'object')).to.equal(
      false
    );
  });

  for (const [width, full] of [
    [390, true],
    [820, false],
    [1280, false],
    [1440, false],
  ] as const) {
    it(`lays out at ${width} px (${full ? 'full screen' : 'centred'})`, async () => {
      await setViewport({ width, height: 800 });
      const el = await render();
      await el.open();
      await type(el, 'a');
      const box = root(el).querySelector('dialog')!.getBoundingClientRect();
      if (full) {
        expect(Math.round(box.width)).to.equal(width);
        const close = root(el).querySelector('header button') as HTMLElement;
        expect(close.getBoundingClientRect().height).to.be.at.least(44);
      } else {
        expect(box.width).to.be.at.most(560);
        expect(Math.round(box.left + box.width / 2)).to.be.closeTo(
          width / 2,
          2
        );
      }
      expect(box.right).to.be.at.most(width);
    });
  }
});

describe('account name search', () => {
  it('lists pull requests and runs in the order of the server', async () => {
    const at = '2026-01-02T10:00:00';
    localStorage.setItem('accessToken', 'local-fixture');
    const stub = sinon.stub(window, 'fetch').resolves(
      Response.json([
        {
          kind: 'pull_request',
          id: 'new',
          label: 'example/shop #12',
          detail: 'Fold sign-ins',
          at,
          runs: 'example/shop #12',
        },
        ...['new', 'a-old'].map((id) => ({
          kind: 'run',
          id,
          label: 'example/shop #12 · Updated',
          detail: 'Reviewer',
          at,
          state: 'SUCCEEDED',
        })),
      ])
    );
    try {
      const rows = await searchNames(
        'scope',
        ['run', 'pull_request'],
        'fold sign-ins',
        new AbortController().signal
      );
      expect(stub.calledOnce).to.be.true;
      expect(rows.map((r) => r.href)).to.eql([
        '/console/runs?group=all&range=all&q=example%2Fshop+%2312',
        '/console/runs/new',
        '/console/runs/a-old',
      ]);
      expect(rows[0].detail).to.match(
        /^Pull request · Fold sign-ins · last run Jan 2/
      );
      expect(rows[1].detail).to.match(/^Run · Reviewer · Succeeded · Jan 2/);
      // The server matched the title, which the row of a run does not show.
      const groups = (query: string) =>
        findGroups(query, [], [], rows).map(
          ({ label, results }) => label + ':' + results.map((r) => r.id)
        );
      expect(groups('Fold  sign-ins')).to.eql([
        'Pull requests:pull_request:new',
        'Runs:run:new,run:a-old',
      ]);
      // Rows of an earlier search do not answer other words.
      expect(groups('something else')).to.eql([]);
    } finally {
      stub.restore();
      localStorage.removeItem('accessToken');
    }
  });

  it('posts scoped words privately and constructs only authorized object destinations', async () => {
    const kinds = ['agent', 'person', 'server', 'flow', 'model'] as const;
    const stub = sinon
      .stub(window, 'fetch')
      .withArgs('/api/v1/console/search')
      .callsFake(
        async () =>
          new Response(
            JSON.stringify(
              kinds.map((kind) => ({
                kind,
                id: 'id 1',
                label: 'Review',
                detail: kind === 'agent' ? 'claude_code' : 'Example',
              }))
            )
          )
      );
    localStorage.setItem('accessToken', 'local-fixture');
    try {
      const rows = await searchNames(
        'scope',
        [...kinds],
        'review',
        new AbortController().signal
      );
      expect(String(stub.firstCall.args[0])).to.equal('/api/v1/console/search');
      expect(JSON.parse(stub.firstCall.args[1].body)).to.eql({
        scope: 'scope',
        query: 'review',
        kinds,
      });
      expect(rows.map((r) => r.href)).to.eql([
        '/console/agents/id%201',
        '/console/people/id%201',
        '/console/tools?server=id%201',
        '/console/flows/id%201',
        '/console/models/id%201',
      ]);
      for (const row of rows) expect(row.detail).to.contain('This account · ');
      expect(rows[0].detail).not.to.contain('_');
    } finally {
      sinon.restore();
      localStorage.removeItem('accessToken');
    }
  });
});

describe('console-add-menu', () => {
  let go: sinon.SinonStub;

  beforeEach(() => {
    go = sinon.stub(Router, 'go').returns(true);
  });

  afterEach(async () => {
    go.restore();
    await setViewport({ width: 1280, height: 800 });
  });

  async function render(a = access()) {
    const { actions } = launchers(a);
    return fixture<ConsoleAddMenu>(
      html`<console-add-menu .actions=${actions}></console-add-menu>`
    );
  }

  const root = (el: ConsoleAddMenu) => el.shadowRoot!;
  const items = (el: ConsoleAddMenu) => [
    ...root(el).querySelectorAll<HTMLElement>('[role="menuitem"]'),
  ];

  /** The three agent forms stand behind one entry. */
  const agentForms = [
    'agent.add',
    'agent.create',
    'agent.onboard',
    'agent.connect',
  ];
  const grouped = () => {
    const { actions } = launchers(access());
    return [
      {
        label: 'Add an agent',
        consequence: 'An app you use, or an agent you run.',
      },
      ...actions.filter((a) => !agentForms.includes(a.id)),
    ];
  };

  async function open(el: ConsoleAddMenu) {
    (root(el).querySelector('button.add') as HTMLElement).click();
    await el.updateComplete;
    await el.updateComplete;
  }

  it('hides the trigger when nothing is addable', async () => {
    const el = await render(access(['view_agents']));
    expect(root(el).querySelector('button.add')).to.equal(null);
  });

  it('consumes the menu link once and closes if actions become unavailable', async () => {
    const url = location.href;
    try {
      history.replaceState(null, '', '/console/agents?menu=add&q=text#here');
      const el = await render();
      await el.updateComplete;
      expect(items(el)).not.to.be.empty;
      expect(location.search + location.hash).to.equal('?q=text#here');
      el.actions = [];
      await el.updateComplete;
      expect(root(el).querySelector('button.add')).to.equal(null);
      el.actions = launchers(access()).actions;
      await el.updateComplete;
      expect(items(el)).to.be.empty;
    } finally {
      history.replaceState(null, '', url);
    }
  });

  it('lists each launcher with its name and purpose, focus on the first', async () => {
    const el = await render();
    await open(el);
    expect(
      root(el).querySelector('[role="menu"]')!.getAttribute('aria-label')
    ).to.equal('Add');
    const expected = grouped();
    expect(
      items(el).map((item) => item.querySelector('.label')!.textContent)
    ).to.eql(expected.map((row) => row.label));
    expect(
      items(el).map((item) => item.querySelector('.meta')!.textContent)
    ).to.eql(expected.map((row) => row.consequence));
    expect(root(el).activeElement).to.equal(items(el)[0]);
  });

  it('moves with arrows, narrows by typing, closes with Escape to the trigger', async () => {
    const el = await render();
    await open(el);
    const menu = root(el).querySelector('[role="menu"]') as HTMLElement;
    const press = (k: string) =>
      (root(el).activeElement as HTMLElement).dispatchEvent(
        new KeyboardEvent('keydown', { key: k, bubbles: true, composed: true })
      );
    press('ArrowDown');
    expect(root(el).activeElement).to.equal(items(el)[1]);
    press('w');
    await el.updateComplete;
    press('r');
    await el.updateComplete;
    expect(items(el)).to.have.length(1);
    expect((root(el).activeElement as HTMLElement).dataset.id).to.equal(
      'rule.create'
    );
    press('Backspace');
    await el.updateComplete;
    press('Backspace');
    await el.updateComplete;
    expect(items(el)).to.have.length(grouped().length);
    press('End');
    expect(root(el).activeElement).to.equal(items(el)[items(el).length - 1]);
    press('ArrowDown');
    expect(root(el).activeElement).to.equal(items(el)[0]);
    press('Escape');
    await el.updateComplete;
    expect(menu.isConnected).to.equal(false);
    expect(root(el).activeElement).to.equal(
      root(el).querySelector('button.add')
    );
  });

  it('opens the existing form for each launcher and closes', async () => {
    const el = await render();
    const expected = launchers(access()).actions.map((a) => a.id);
    const launch = sinon.spy();
    el.launch = launch;
    for (const id of expected) {
      await open(el);
      if (agentForms.includes(id)) {
        root(el).querySelector<HTMLElement>('[data-agents]')!.click();
        await el.updateComplete;
      }
      root(el).querySelector<HTMLElement>(`[data-id="${id}"]`)!.click();
      await el.updateComplete;
      expect(go.called).to.be.false;
      expect(launch.lastCall.args[0]).to.equal(id);
      expect(root(el).querySelector('[role="menu"]')).to.equal(null);
    }
  });

  it('asks which agent behind one entry, and Escape goes one step back', async () => {
    const el = await render();
    await open(el);
    const entry = items(el)[0];
    expect(entry.getAttribute('aria-haspopup')).to.equal('menu');
    entry.click();
    await waitUntil(() => items(el).length === 3);
    await el.updateComplete;
    expect(
      items(el).map((item) => item.querySelector('.label')!.textContent)
    ).to.include.members([
      'An app I use',
      'Agents on a computer',
      'An agent I build or host',
    ]);
    expect(root(el).activeElement).to.equal(items(el)[0]);
    const escape = () =>
      (root(el).activeElement as HTMLElement).dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Escape',
          bubbles: true,
          composed: true,
        })
      );
    escape();
    await waitUntil(() => items(el).length === grouped().length);
    await el.updateComplete;
    expect((root(el).activeElement as HTMLElement).dataset.id).to.equal(
      'agent'
    );
    escape();
    await el.updateComplete;
    expect(root(el).querySelector('[role="menu"]')).to.equal(null);
  });

  it('still finds each agent form by typing its own name', async () => {
    const el = await render();
    await open(el);
    for (const key of 'onb') {
      (root(el).activeElement as HTMLElement).dispatchEvent(
        new KeyboardEvent('keydown', { key, bubbles: true, composed: true })
      );
      await el.updateComplete;
      await el.updateComplete;
    }
    expect(items(el).map((item) => item.dataset.id)).to.eql(['agent.onboard']);
  });

  it('needs no second step when only one agent form is allowed', async () => {
    const el = await render(access(['view_tools', 'view_agents']));
    await open(el);
    expect(root(el).querySelector('[data-agents]')).to.equal(null);
    expect(items(el).map((item) => item.dataset.id)).to.eql(['agent.connect']);
  });

  it('closes on a tap outside', async () => {
    const el = await render();
    await open(el);
    document.body.dispatchEvent(
      new PointerEvent('pointerdown', { bubbles: true })
    );
    await el.updateComplete;
    expect(root(el).querySelector('[role="menu"]')).to.equal(null);
  });

  for (const width of [390, 820, 1280, 1440]) {
    it(`fits the menu inside ${width} px with reachable rows`, async () => {
      await setViewport({ width, height: 800 });
      const el = await fixture<ConsoleAddMenu>(
        html`<div style="display:flex;justify-content:flex-end;width:100%">
          <console-add-menu
            .actions=${launchers(access()).actions}
          ></console-add-menu>
        </div>`
      ).then((wrap) => wrap.querySelector('console-add-menu')!);
      await open(el);
      const box = root(el)
        .querySelector('[role="menu"]')!
        .getBoundingClientRect();
      expect(box.left).to.be.at.least(0);
      expect(box.right).to.be.at.most(width);
      if (width < 768) {
        expect(items(el)[0].getBoundingClientRect().height).to.be.at.least(44);
      }
    });
  }
});

describe('launchers in the console shell', () => {
  let fetchStub: sinon.SinonStub;
  let features: Record<string, boolean>;
  let grants: string[] | null = null;

  beforeEach(async () => {
    const { resetConsolePreferencesForTest } =
      await import('../utils/console-preferences');
    const { invalidateApiCaches } = await import('../api');
    resetConsolePreferencesForTest();
    (window as any).BRAND_CONFIG = {
      name: 'Preloop',
      domain: 'example.com',
      company: { legal_name: 'Example', address: '', city: '' },
      branding: {
        logo_light: '/logo.svg',
        logo_dark: '/logo-dark.svg',
        favicon: '/favicon.ico',
        primary_color: '#000',
        gradient_product: '',
        gradient_ai: '',
      },
      social: { twitter: '', linkedin: '', instagram: '' },
    };
    invalidateApiCaches();
    grants = null;
    features = { policies_console: true };
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      const body = url.endsWith('/api/v1/features')
        ? { plugins: [], features }
        : url.endsWith('/api/v1/auth/users/me')
          ? {
              id: 'u1',
              account_id: 'acc1',
              username: 'test',
              email: 'test@example.com',
              email_verified: true,
              permissions: grants,
            }
          : url.startsWith('/api/v1/flows/executions') ||
              url.startsWith('/api/v1/approval-requests') ||
              url.endsWith('/api/v1/trackers')
            ? []
            : {};
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    window.history.replaceState({}, '', '/console/rules');
  });

  afterEach(async () => {
    fetchStub.restore();
    const { resetConsolePreferencesForTest } =
      await import('../utils/console-preferences');
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    window.history.replaceState({}, '', '/');
    await setViewport({ width: 1280, height: 800 });
  });

  async function mount(newFrame: boolean) {
    const { setNewConsoleForTest } =
      await import('../utils/console-preferences');
    await import('../views/authed/console-shell');
    if (newFrame) setNewConsoleForTest(true);
    const el = await fixture<HTMLElement>(
      html`<console-shell><div>child</div></console-shell>`
    );
    await waitUntil(
      () => el.shadowRoot!.querySelector('slot:not([name])'),
      'outlet ready'
    );
    return el;
  }

  const findIn = (el: HTMLElement) =>
    el.shadowRoot!.querySelector('console-find-dialog');

  it('does not claim the agent is off when feature discovery fails', async () => {
    window.history.replaceState({}, '', '/console/start');
    fetchStub
      .withArgs(sinon.match(/\/api\/v1\/features$/))
      .resolves(new Response('', { status: 502 }));
    const el = await mount(true);
    const find = findIn(el)! as unknown as { askUnavailable: string };
    await waitUntil(() => find.askUnavailable !== '', 'reason shown');
    expect(find.askUnavailable).to.include('Could not check');
  });

  it('says why Ask is missing when the agent flag is off in the new frame', async () => {
    const el = await mount(true);
    const find = findIn(el)! as unknown as {
      ask: boolean;
      askUnavailable: string;
    };
    await waitUntil(() => find.askUnavailable !== '', 'reason shown');
    expect(find.ask).to.equal(false);
    expect(find.askUnavailable).to.equal(
      'The Preloop agent is not turned on for this Preloop instance.'
    );
    expect(
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => /\/agent\//u.test(url))
    ).to.deep.equal([]);
  });

  for (const reason of [
    'admins_only',
    'forbidden',
    'rollout',
    'no_access',
    'account_off',
    'no_model',
  ]) {
    it(`keeps Find without Chat for a member denied by ${reason}`, async () => {
      const { currentConsoleSession } = await import('../console-session');
      (window as any).BRAND_CONFIG.docs_url = 'https://example.com/docs';
      grants = ['view_agents', 'view_policies'];
      features = { policies_console: true, preloop_agent: true };
      const read = fetchStub.withArgs(sinon.match(/\/agent\/eligibility$/));
      read.callsFake(async () =>
        reason === 'forbidden'
          ? new Response(null, { status: 403 })
          : Response.json({
              available: false,
              reason,
              can_manage: false,
              can_choose_model: false,
            })
      );
      const el = await mount(true);
      await waitUntil(() => read.called, 'checked membership');
      await waitUntil(
        () => currentConsoleSession()?.agentOffered === false,
        'withdrew setup prompts'
      );
      expect(
        el.shadowRoot!.querySelector(
          'preloop-agent-panel, [data-testid=agent-indicator]'
        )
      ).to.equal(null);
      const find = findIn(el)!;
      expect(
        find.shadowRoot!.querySelector('.trigger .grow')?.textContent
      ).to.equal('Find');
      const bar = el.shadowRoot!.querySelector('console-bottom-bar')!;
      expect(
        bar.shadowRoot!.querySelector('button span')?.textContent
      ).to.equal('Find');
      await find.open();
      const input = find.shadowRoot!.querySelector('input')!;
      input.value = 'help';
      input.dispatchEvent(new Event('input'));
      await find.updateComplete;
      expect(find.shadowRoot!.querySelector('[role=option]')).to.exist;
      expect(
        find.shadowRoot!.querySelector(
          '[data-testid=find-ask], [data-testid=find-ask-unavailable]'
        )
      ).to.equal(null);
    });
  }

  it('keeps admin setup when the account is off', async () => {
    features = { policies_console: true, preloop_agent: true };
    fetchStub
      .withArgs(sinon.match(/\/agent\/eligibility$/))
      .callsFake(async () =>
        Response.json({
          available: false,
          reason: 'account_off',
          can_manage: true,
        })
      );
    const el = await mount(true);
    await waitUntil(() => !!findIn(el)?.ask, 'setup offered');
  });

  it('recovers from a failed eligibility read when Find opens', async () => {
    features = { policies_console: true, preloop_agent: true };
    const read = fetchStub.withArgs(sinon.match(/\/agent\/eligibility$/));
    read.onFirstCall().rejects(new TypeError('Network unavailable'));
    read.callsFake(async () =>
      Response.json({ available: true, reason: 'available' })
    );
    const el = await mount(true);
    await waitUntil(() => read.called && !!findIn(el)?.ask, 'retry possible');
    await findIn(el)!.open();
    await waitUntil(() => read.calledTwice && !!findIn(el)?.ask, 'retried');
  });

  it('offers Find and keyboard chat to members without flow permissions', async () => {
    grants = ['view_ai_models', 'view_policies'];
    fetchStub
      .withArgs(sinon.match(/\/agent\/eligibility$/))
      .callsFake(async () =>
        Response.json({
          available: true,
          reason: 'available',
          can_manage: false,
        })
      );
    features = { policies_console: true, preloop_agent: true };
    const el = await mount(true);
    const find = findIn(el)! as unknown as {
      ask: boolean;
      askUnavailable: string;
    };
    await waitUntil(() => find.ask, 'Ask offered');
    expect(find.askUnavailable).to.equal('');
    const button = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid=agent-indicator]'
    )!;
    expect(button.getAttribute('aria-label')).to.include('Preloop agent');
    // The shell loads the panel lazily. Let it publish its initial idle state
    // before exercising subsequent changes.
    await customElements.whenDefined('preloop-agent-panel');
    const panel = el.shadowRoot!.querySelector('preloop-agent-panel')!;
    await panel.updateComplete;
    button.focus();
    expect(el.shadowRoot!.activeElement).to.equal(button);
    for (const [width, status] of [
      [390, 'working'],
      [820, 'decision'],
      [1280, 'unread'],
      [1440, 'idle'],
    ] as const) {
      await setViewport({ width, height: 800 });
      panel.dispatchEvent(new CustomEvent('agent-status', { detail: status }));
      await waitUntil(() => button.dataset.status === status, status);
      const box = button.getBoundingClientRect();
      expect(box.width).to.be.at.least(width === 390 ? 44 : 36);
      expect(box.left).to.be.at.least(0);
      expect(box.right).to.be.at.most(width);
    }
    button.click();
    await waitUntil(
      () => panel.open && panel.access?.available === true,
      'eligible panel opened'
    );
    panel.close();
    expect(el.shadowRoot!.activeElement).to.equal(button);
  });

  it('takes no question in Find once the day’s amount is used up', async () => {
    features = { policies_console: true, preloop_agent: true };
    const day = fetchStub.withArgs(
      sinon.match(/\/api\/v1\/agent\/eligibility$/)
    );
    const answer = (available: boolean) => () =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            available,
            reason: available ? 'available' : 'daily_cap',
            limit_cause: available ? null : 'spent',
            model_source: 'built_in',
            can_choose_model: true,
            remaining_usd: '0',
            cap_resets_at: '2026-01-02T00:00:00+00:00',
          }),
          { headers: { 'Content-Type': 'application/json' } }
        )
      );
    day.callsFake(answer(false));
    const el = await mount(true);
    const find = findIn(el)! as unknown as {
      ask: boolean;
      askUnavailable: string;
      open(): Promise<void>;
      close(): void;
    };
    await waitUntil(() => !!find.askUnavailable, 'daily notice');
    await find.open();
    expect(find.ask).to.equal(false);
    expect(find.askUnavailable).to.contain('is used up');
    expect(find.askUnavailable).to.match(
      /It resets at \d{1,2}:\d{2}( [AP]M)? \S+?\./
    );
    find.close();
    day.callsFake(answer(true));
    await find.open();
    await waitUntil(() => find.ask, 'Ask is back');
    expect(find.askUnavailable).to.equal('');
  });

  it('keeps the old frame without Ask or a reason', async () => {
    features = { policies_console: true, preloop_agent: true };
    const el = await mount(false);
    const find = findIn(el) as unknown as {
      ask: boolean;
      askUnavailable: string;
    } | null;
    expect(find?.ask ?? false).to.equal(false);
    expect(
      el.shadowRoot!.querySelector(
        'preloop-agent-panel, [data-testid=agent-indicator]'
      )
    ).to.equal(null);
    expect(
      fetchStub.getCalls().some((c) => String(c.args[0]).includes('/agent/'))
    ).to.be.false;
    expect(find?.askUnavailable ?? '').to.equal('');
  });

  it('finds only configured Help choices and opens a link without routing', async () => {
    (window as any).BRAND_CONFIG.docs_url = 'https://example.com/docs';
    const el = await mount(true);
    const find = findIn(el)!;
    const sessionSearch = sinon.stub().resolves([]);
    find.sessionSearch = sessionSearch;
    await find.open();
    const input = find.shadowRoot!.querySelector('input')!;
    input.value = 'help';
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    const choices = find.shadowRoot!.querySelectorAll('[role=option]');
    expect(choices).to.have.length(1);
    expect(choices[0].textContent).to.contain('Documentation');
    expect(
      find.shadowRoot!.querySelector('footer .primary')?.textContent?.trim()
    ).to.equal('Open');
    expect(sessionSearch.called).to.be.false;
    const open = sinon.stub(window, 'open');
    const go = sinon.stub(Router, 'go');
    try {
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
      expect(
        open.calledOnceWithExactly(
          'https://example.com/docs',
          '_blank',
          'noopener'
        )
      ).to.be.true;
      expect(go.called).to.be.false;
      expect(find.isOpen).to.be.false;
    } finally {
      go.restore();
      open.restore();
    }
  });

  it('does not open a Help destination withdrawn after Find opened', async () => {
    (window as any).BRAND_CONFIG.docs_url = 'https://example.com/docs';
    const find = findIn(await mount(true))!;
    await find.open();
    const input = find.shadowRoot!.querySelector('input')!;
    input.value = 'help';
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    const open = sinon.stub(window, 'open');
    try {
      (window as any).BRAND_CONFIG.docs_url = 'data:text/plain,example';
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
      expect(open.called).to.be.false;
    } finally {
      open.restore();
    }
  });

  it('keeps Help out of Find when the person menu has no destinations', async () => {
    const find = findIn(await mount(true))!;
    expect(findGroups('help', find.pages, find.actions)).to.be.empty;
  });

  it('opens Find with Cmd/Ctrl+K', async () => {
    const el = await mount(true);
    await waitUntil(() => findIn(el));
    el.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'k', metaKey: true, bubbles: true })
    );
    await waitUntil(() => findIn(el)!.isOpen, 'Find did not open');
    findIn(el)!.close();
  });

  it('keeps focus on Inbox when the previous page finishes after the phone bar takes focus', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await mount(true);
    const bar = el.shadowRoot!.querySelector('console-bottom-bar')!;
    await bar.updateComplete;
    const link = bar.shadowRoot!.querySelector<HTMLAnchorElement>(
      'a[href="/console/inbox"]'
    )!;
    const shell = el as HTMLElement & { _pendingFocusPath: string | null };
    shell._pendingFocusPath = location.pathname;
    link.focus();
    expect(bar.shadowRoot!.activeElement === link).to.be.true;
    expect(shell._pendingFocusPath).to.equal(null);
  });

  it('opens the same Find from the phone bar', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await mount(true);
    await waitUntil(() => findIn(el));
    const bar = el.shadowRoot!.querySelector('console-bottom-bar')!;
    await (bar as any).updateComplete;
    const button = [...bar.shadowRoot!.querySelectorAll('button')].find((b) =>
      b.textContent!.includes('Find or ask')
    )!;
    button.click();
    await waitUntil(() => findIn(el)!.isOpen, 'Find did not open');
    expect(
      el.shadowRoot!.querySelectorAll('console-find-dialog')
    ).to.have.length(1);
    // Visible and full screen, though the top bar hides Find's field here.
    const dialog = findIn(el)!.shadowRoot!.querySelector('dialog')!;
    expect(Math.round(dialog.getBoundingClientRect().width)).to.equal(390);
    const trigger = findIn(el)!.shadowRoot!.querySelector('button.trigger')!;
    expect(getComputedStyle(trigger).display).to.equal('none');
    findIn(el)!.close();
  });

  it('mounts Add and Find only in the new frame', async () => {
    const old = await mount(false);
    expect(findIn(old)).to.equal(null);
    expect(old.shadowRoot!.querySelector('console-add-menu')).to.equal(null);
  });
});

it('keeps one personal sign-in when management actions or the Tools route are absent', () => {
  const catalogue = {
    actions: ['agent.connect', 'connection.signin'].map((id) => ({
      id,
      title: 'Connect an agent',
      phrases: [],
      aliases: [],
      addable: true,
    })),
  } as unknown as import('../services/action-catalogue').ActionCatalogue;
  const admin = launchers(access()).actions;
  expect(catalogueActions(admin, catalogue).map((a) => a.id)).to.deep.equal([
    'agent.connect',
  ]);
  expect(catalogueActions([], catalogue).map((a) => a.href)).to.deep.equal([
    '/console?dialog=connect',
  ]);
  catalogue.actions.shift();
  expect(catalogueActions(admin, catalogue).map((a) => a.id)).to.deep.equal([
    'connection.signin',
  ]);
  expect(catalogueActions([], undefined)).to.be.empty;
});

describe('security settings in Find', () => {
  const first = (query: string, pages: FindResult[]) =>
    findGroups(query, pages, []).flatMap((g) => g.results)[0]?.href;
  const SSO = '/console/settings/account?tab=sso';
  const SECURITY = '/console/settings/personal/security';
  const KEYS = '/console/settings/integrations/api-keys';

  it('answers the usual words for sign-on, second factor and keys', () => {
    const { pages } = launchers(access());
    for (const [query, href] of [
      ['sso', SSO],
      ['saml', SSO],
      ['2fa', SECURITY],
      ['mfa', SECURITY],
      ['passkey', SECURITY],
      ['token', KEYS],
      ['api key', KEYS],
    ])
      expect(first(query, pages), query).to.equal(href);
  });

  it('gives no sign-on row to a person who may not open it', () => {
    const { pages } = launchers(access(['view_flows']));
    const rows = findGroups('sso', pages, []).flatMap((g) => g.results);
    expect(rows.map((row) => row.href)).not.to.include(SSO);
    expect(first('2fa', pages)).to.equal(SECURITY);
  });
});
