import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';

import {
  currentUserProfile,
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
  onApiCachesInvalidated,
} from '../../api';
import { CI_ACTIONS } from '../../ci-administration-api';
import { SessionCostAccess } from '../../controllers/session-cost-access';
import { memberToken, renewMember } from '../../test-helpers/member-token';
import { readAgentAccess } from './agent-spend';
import { LOCATION_CHANGED } from '../../router';
import {
  navOwner,
  navigationFoot,
  navigationTree,
  type NavAccess,
} from '../../components/console-navigation';
import {
  getConsolePreferences,
  isNewConsole,
  loadNavigation,
  setConsoleFramesAvailable,
  setNewConsole,
} from '../../utils/console-preferences';
import './console-shell';
import { newFrameOffset, type ConsoleShell } from './console-shell';
import {
  consoleSessionReady,
  currentConsoleSession,
  matchesConsoleReader,
  publishInboxAdvisories,
} from '../../console-session';
import { resetPricingContentForTests } from '../../utils/pricing-content';

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

function access(overrides: Partial<NavAccess> = {}): NavAccess {
  return {
    can: () => true,
    feature: () => true,
    capability: () => true,
    fleetAllowed: true,
    superuser: false,
    ciSetup: true,
    ...overrides,
  };
}

// The person's saved console state on the synthetic server.
let choice: boolean | null = null;
let revision = 0;
let revealed: string[] = [];
let showEverything = false;
const revealable = [
  'agents',
  'people',
  'devices',
  'tools',
  'models',
  'rules',
  'flows',
  'runs',
  'sessions',
  'spend',
  'reports',
];

function resetConsoleServer(): void {
  choice = null;
  revision = 0;
  revealed = [];
  showEverything = false;
}

/** GET/PATCH /console/me and GET /console/navigation, or null. */
function consoleApi(url: string, init?: RequestInit): Response | null {
  if (url.endsWith('/api/v1/console/me')) {
    if (init?.method === 'PATCH') {
      const patch = JSON.parse(String(init.body));
      if (patch.revision !== undefined && patch.revision !== String(revision))
        return new Response('{}', { status: 409 });
      if ('new_console' in patch) choice = patch.new_console;
      if ('show_everything' in patch) showEverything = patch.show_everything;
      if (patch.revealed)
        revealed = [...new Set([...revealed, ...patch.revealed])];
      revision++;
    }
    return json({
      scope: 'synthetic-scope',
      revision: String(revision),
      impersonating: false,
      new_console: choice,
      revealed,
      show_everything: showEverything,
      sections: {},
      home_tab: null,
    });
  }
  if (url.endsWith('/api/v1/account/details')) {
    return json({ id: 'account-1', organization_name: 'Example Org' });
  }
  if (url.endsWith('/api/v1/console/navigation')) {
    return json({
      scope: 'synthetic-scope',
      permission_revision: 'p1',
      children: {
        home: ['briefing'],
        inbox: ['attention', 'approvals'],
        agents: ['agents'],
        people: ['members', 'teams', 'invitations', 'grants'],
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
      sections: [],
    });
  }
  return null;
}

describe('console navigation tree', () => {
  it('keeps the fixed order and its section headings', () => {
    expect(navigationTree(access()).map((e) => e.id)).to.eql([
      'home',
      'inbox',
      'agents',
      'people',
      'devices',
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
    expect(navigationFoot(access()).map((e) => e.id)).to.eql([
      'invite',
      'settings',
      'emergency',
    ]);
  });

  it('gates entries by permission and capability', () => {
    const reader = access({
      can: (perms) => perms.includes('view_audit_logs'),
      capability: () => false,
      feature: () => false,
    });
    expect(navigationTree(reader).map((e) => e.id)).to.eql([
      'home',
      'inbox',
      'audit',
    ]);
    const foot = navigationFoot(reader);
    // No kill switch permission: no Emergency stop; Settings opens Personal.
    expect(foot.map((e) => e.id)).to.eql(['settings']);
    expect(foot[0]!.href).to.equal('/console/settings/personal');
    expect(
      navigationFoot(
        access({ can: (p) => p.includes('manage_kill_switch') })
      ).some((e) => e.id === 'emergency')
    ).to.equal(true);
    // Devices needs the capability and the fleet read.
    expect(
      navigationTree(access({ fleetAllowed: false })).some(
        (e) => e.id === 'devices'
      )
    ).to.equal(false);
    // Rules needs the console flag or an instance admin.
    expect(
      navigationTree(access({ feature: (n) => n !== 'policies_console' })).some(
        (e) => e.id === 'rules'
      )
    ).to.equal(false);
  });

  it('opens Settings on Account when allowed', () => {
    expect(
      navigationFoot(access()).find((e) => e.id === 'settings')!.href
    ).to.equal('/console/settings/account');
  });

  it('marks the same owner for both path sets', () => {
    const pairs: Array<[string, string, string]> = [
      ['/console/policies', '/console/rules', 'rules'],
      ['/console/ai-models/m-1', '/console/models/m-1', 'models'],
      ['/console/settings/users', '/console/people', 'people'],
      ['/console/flows/executions/e-1', '/console/runs/e-1', 'runs'],
      ['/console/trackers/t-1', '/console/flows/trackers/t-1', 'flows'],
      ['/console/settings/runners', '/console/flows/runners', 'flows'],
      ['/console/cost/spend', '/console/spend', 'spend'],
      ['/console/settings/records', '/console/audit/records', 'audit'],
      ['/console/delivery-reports', '/console/reports/delivery', 'reports'],
      [
        '/console/settings/compliance',
        '/console/reports/compliance',
        'reports',
      ],
      ['/console/attention', '/console/inbox', 'inbox'],
      ['/console/approval/r-1', '/console/approvals/r-1', 'inbox'],
      ['/console/settings/emergency', '/console/emergency', 'emergency'],
      ['/console/settings/profile', '/console/settings/personal', 'settings'],
      ['/console/settings/device-fleet', '/console/devices', 'devices'],
      [
        '/console/settings/ci-identities',
        '/console/agents/connections/ci',
        'agents',
      ],
    ];
    for (const [legacy, next, owner] of pairs) {
      expect(navOwner(legacy), legacy).to.equal(owner);
      expect(navOwner(next), next).to.equal(owner);
    }
    // Old Talk links stay with Sessions; a typo has no owner.
    expect(navOwner('/console/agents/a-1/talk')).to.equal('sessions');
    expect(navOwner('/console/no-such-page')).to.equal(null);
  });

  it('publishes the in-flow offset by width', () => {
    const cases: Array<[number, number]> = [
      [360, 0],
      [390, 0],
      [767, 0],
      [768, 64],
      [820, 64],
      [1199, 64],
      [1200, 232],
      [1280, 232],
      [1439, 232],
      [1440, 232],
    ];
    for (const [width, offset] of cases) {
      expect(newFrameOffset(width), String(width)).to.equal(offset);
    }
  });
});

describe('console frame in the shell', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(async () => {
    resetPricingContentForTests();
    await setConsoleFramesAvailable(false);
    resetConsoleServer();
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
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const consoleReply = consoleApi(url, init);
        if (consoleReply) return consoleReply;
        if (url.endsWith('/api/v1/features')) {
          return json({ plugins: [], features: { policies_console: true } });
        }
        if (url.endsWith('/api/v1/auth/users/me')) {
          return json({
            id: 'member-1',
            person_id: 'person-1',
            account_id: 'account-1',
            username: 'test',
            email: 'test@example.com',
            email_verified: true,
            permissions: null,
          });
        }
        if (
          url.startsWith('/api/v1/flows/executions') ||
          url.startsWith('/api/v1/approval-requests') ||
          url.endsWith('/api/v1/trackers')
        ) {
          return json([]);
        }
        return json({});
      }
    );
    window.history.replaceState({}, '', '/console/rules');
  });

  afterEach(async () => {
    await setConsoleFramesAvailable(false);
    fetchStub.restore();
    localStorage.removeItem('accessToken');
    window.history.replaceState({}, '', '/');
    await setViewport({ width: 1280, height: 800 });
  });

  async function mount(): Promise<ConsoleShell> {
    const el = await fixture<ConsoleShell>(
      html`<console-shell><div class="routed-child">child</div></console-shell>`
    );
    await waitUntil(
      () => el.shadowRoot!.querySelector('slot:not([name])'),
      'outlet ready'
    );
    await el.updateComplete;
    return el;
  }

  function nav(el: ConsoleShell) {
    return el.shadowRoot!.querySelector('console-navigation')!;
  }

  it('keeps the selected preset and unsaved flow name when switching back', async () => {
    const { PreloopFlowForm } =
      await import('../../components/preloop-flow-form');
    fetchStub
      .withArgs(
        sinon.match((url: unknown) => String(url).includes('/flows/presets'))
      )
      .callsFake(async () =>
        json([
          {
            id: 'preset',
            name: 'Review',
            prompt_template: 'Review changes',
            trigger_event_types: [],
            allowed_mcp_tools: [],
            agent_type: 'codex',
            agent_config: {},
          },
        ])
      );
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          /\/(agents|organizations)\b/.test(String(url))
        )
      )
      .callsFake(async () => json({ items: [] }));
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          /\/(ai-models|tools|mcp-servers|runners|flows\/summary|harness-options)\b/.test(
            String(url)
          )
        )
      )
      .callsFake(async () => json([]));
    history.replaceState({}, '', '/console/flows/new?preset_id=preset#draft');
    const el = await mount();
    const form = new PreloopFlowForm();
    el.replaceChildren(form);
    await waitUntil(() => form.flow.prompt_template === 'Review changes');
    await form.updateComplete;
    const field = form.shadowRoot!.querySelector<
      HTMLElementTagNameMap['sl-input']
    >('sl-input[data-field="name"]')!;
    field.value = 'Draft';
    field.dispatchEvent(new CustomEvent('sl-input'));
    for (const enabled of [true, false]) {
      await setNewConsole(enabled);
      await el.updateComplete;
      await form.updateComplete;
      expect(form.isConnected).to.equal(true);
      expect(form.flow.name).to.equal('Draft');
      expect(form.flow.prompt_template).to.equal('Review changes');
      expect(location.search + location.hash).to.equal(
        '?preset_id=preset#draft'
      );
    }
  });

  for (const route of ['runs', 'sessions']) {
    it(`focuses the ${route} title quietly on a direct list visit`, async () => {
      await import('../../components/view-header');
      choice = true;
      history.replaceState({}, '', '/console/' + route);
      const el = await mount();
      const header = document.createElement('view-header');
      header.headerText = route;
      el.firstElementChild!.attachShadow({ mode: 'open' }).append(header);
      await header.updateComplete;
      const title = header.shadowRoot!.querySelector('h1')!;
      await waitUntil(() => title.matches(':focus'));
      expect(getComputedStyle(title).outlineStyle).to.equal('none');
    });
  }

  it('keeps focus in a control used while the initial title was loading', async () => {
    await import('../../components/view-header');
    choice = true;
    history.replaceState({}, '', '/console/sessions');
    const el = await mount();
    const root = el.firstElementChild!.attachShadow({ mode: 'open' });
    const filter = document.createElement('input');
    root.append(filter);
    filter.focus();
    const header = document.createElement('view-header');
    header.headerText = 'Sessions';
    root.append(header);
    await header.updateComplete;
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
    );
    expect(root.activeElement === filter).to.be.true;
  });

  it('pins the active Sessions list before changing a bare URL’s default', async () => {
    history.replaceState({}, '', '/console/sessions?range=7d#item');
    const el = await mount();
    el.replaceChildren(document.createElement('agent-sessions-view'));
    await setNewConsole(true);
    await el.updateComplete;
    expect(location.search + location.hash).to.equal(
      '?range=7d&view=continue#item'
    );
    history.replaceState({}, '', '/console/sessions?range=7d#item');
    el.replaceChildren(document.createElement('runtime-sessions-view'));
    await setNewConsole(false);
    await el.updateComplete;
    expect(location.pathname + location.search + location.hash).to.equal(
      '/console/runtime-sessions?range=7d#item'
    );
  });

  it('keeps the mounted header and draft through a frame switch and wraps the permitted route links', async () => {
    await import('../../components/view-header');
    const el = await mount();
    const root = el.firstElementChild!.attachShadow({ mode: 'open' });
    const header = document.createElement('view-header');
    header.headerText = 'Policies';
    const draft = document.createElement('input');
    draft.value = 'pending';
    root.append(header, draft);
    await header.updateComplete;
    expect(header.shadowRoot!.querySelector('nav')).not.to.exist;
    await setNewConsole(true);
    await el.updateComplete;
    await header.updateComplete;
    const tabs = header.shadowRoot!.querySelector<HTMLElement>('nav.tabs')!;
    expect(
      [...tabs.querySelectorAll<HTMLAnchorElement>(':scope > a')].map((a) =>
        a.textContent?.trim()
      )
    ).to.deep.equal([
      'Rules',
      'Approval workflows',
      'Sensitive data',
      'Policy file',
    ]);
    expect(
      header.shadowRoot!.querySelector('h1')!.textContent!.trim()
    ).to.equal('Rules');
    expect(document.title).to.match(/^Rules/);
    for (const width of [360, 390, 767, 768, 820, 1199, 1200, 1280, 1440]) {
      await setViewport({ width, height: 800 });
      expect(tabs.scrollWidth).to.be.at.most(tabs.clientWidth);
      for (const link of tabs.querySelectorAll<HTMLAnchorElement>(
        ':scope > a'
      )) {
        link.focus();
        expect(header.shadowRoot!.activeElement).to.equal(link);
        expect(link.getBoundingClientRect().height).to.be.at.least(
          width < 768 ? 44 : 32
        );
      }
    }
    const menu = tabs.querySelector('details')!;
    const trigger = menu.querySelector('summary')!;
    trigger.click();
    expect(menu.open).to.equal(true);
    const toolsSeen = menu.querySelector('a')!;
    expect(toolsSeen.getAttribute('href')).to.equal(
      '/console/rules?tab=tools-seen'
    );
    toolsSeen.focus();
    toolsSeen.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
    );
    expect(menu.open).to.equal(false);
    expect(header.shadowRoot!.activeElement).to.equal(trigger);
    history.replaceState({}, '', '/console/tools?tab=workflows#item');
    window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
    await el.updateComplete;
    await header.updateComplete;
    expect(tabs.querySelector('[aria-current]')?.getAttribute('href')).to.equal(
      '/console/rules/approval-workflows'
    );
    expect(nav(el).owner).to.equal('rules');
    await setNewConsole(false);
    await el.updateComplete;
    await header.updateComplete;
    expect(header.shadowRoot!.querySelector('nav')).not.to.exist;
    expect(
      header.shadowRoot!.querySelector('h1')!.textContent!.trim()
    ).to.equal('Policies');
    expect(draft.isConnected && draft.value).to.equal('pending');
    expect(location.hash).to.equal('#item');
  });

  it('keeps the old frame when the choice is unset', async () => {
    expect(isNewConsole()).to.equal(false);
    const el = await mount();
    expect(el.shadowRoot!.querySelector('#console-nav')).to.exist;
    expect(nav(el)).to.equal(null);
    // The old frame marks Policies active on the new Rules path.
    const active = el.shadowRoot!.querySelector('a.sidebar-link.active');
    expect(active?.getAttribute('href')).to.equal('/console/policies');
  });

  for (const [width, side] of [
    [1440, 232],
    [1280, 232],
    [1200, 232],
    [1199, 64],
    [820, 64],
    [768, 64],
    [767, 0],
    [390, 0],
    [360, 0],
  ] as const) {
    it(`lays out the new frame at ${width} px`, async () => {
      await setViewport({ width, height: 800 });
      choice = true;
      const el = await mount();
      const navigation = nav(el);
      await navigation.updateComplete;
      const aside =
        navigation.shadowRoot!.querySelector<HTMLElement>('aside.static')!;
      expect(Math.round(aside.getBoundingClientRect().width)).to.equal(side);
      expect(el.style.getPropertyValue('--console-main-offset')).to.equal(
        `${side}px`
      );
      const bar =
        el.shadowRoot!.querySelector<HTMLElement>('console-bottom-bar')!;
      expect(getComputedStyle(bar).display === 'none').to.equal(width >= 768);
      const header = el.shadowRoot!.querySelector('console-header')!;
      await header.updateComplete;
      const top =
        header.shadowRoot!.querySelector<HTMLElement>('.header-container')!;
      expect(Math.round(top.getBoundingClientRect().height)).to.equal(
        width >= 768 ? 56 : 54
      );
      if (width >= 768) {
        const row = navigation.shadowRoot!.querySelector<HTMLElement>(
          'aside.static a.nav-item'
        )!;
        expect(Math.round(row.getBoundingClientRect().height)).to.equal(33);
      } else {
        for (const target of bar.shadowRoot!.querySelectorAll<HTMLElement>(
          'a, button'
        )) {
          const box = target.getBoundingClientRect();
          expect(box.width).to.be.at.least(44);
          expect(box.height).to.be.at.least(44);
        }
      }
    });
  }

  it('reserves the account actions without links while navigation is pending', async () => {
    choice = true;
    await setViewport({ width: 1440, height: 900 });
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => (finish = resolve));
    const path = '/api/v1/console/navigation';
    fetchStub.withArgs(sinon.match(/console\/navigation$/)).returns(pending);
    const el = await mount();
    const navigation = nav(el);
    await navigation.updateComplete;
    const footer = navigation.shadowRoot!.querySelector('aside.static .foot')!;
    const before = footer.getBoundingClientRect();
    expect(footer.querySelector('a,button,[data-entry]')).to.be.null;
    finish(consoleApi(path)!);
    await waitUntil(() => footer.querySelector('a'));
    const after = footer.getBoundingClientRect();
    expect(after.height).to.be.greaterThan(32);
    expect(before.height).to.equal(after.height);
    expect(before.y).to.equal(after.y);
  });

  it('marks the current owner and prints only headed sections', async () => {
    choice = true;
    const el = await mount();
    const root = nav(el).shadowRoot!;
    await nav(el).updateComplete;
    const current = root.querySelectorAll('aside.static [aria-current="page"]');
    expect(current.length).to.equal(1);
    expect(current[0]!.getAttribute('data-entry')).to.equal('rules');
    const labels = [...root.querySelectorAll('aside.static .nav-label')].map(
      (n) => n.textContent!.trim()
    );
    // Only the visited Rules page and the permanent Audit log need headings.
    expect(labels).to.eql(['May use', 'Record']);
    const foot = [...root.querySelectorAll('aside.static .foot a')].map((a) =>
      a.getAttribute('data-entry')
    );
    expect(foot).to.include('settings');
    expect(foot.at(-1)).to.equal('emergency');
  });

  it('keeps pins and committed visits when Show everything is reversed', async () => {
    choice = true;
    const el = await mount();
    const navigation = nav(el);
    const root = navigation.shadowRoot!;
    const trigger = (): HTMLButtonElement => root.querySelector('button.more')!;
    const visible = (): string[] =>
      [...root.querySelectorAll('.navmain [data-entry]')].map((e) =>
        e.getAttribute('data-entry')!
      );
    async function more(): Promise<ShadowRoot> {
      trigger().focus();
      trigger().click();
      await navigation.updateComplete;
      const menu = root.querySelector('navigation-more')!;
      await menu.updateComplete;
      return menu.shadowRoot!;
    }
    await navigation.updateComplete;
    expect(visible()).to.eql(['home', 'inbox', 'rules', 'audit']);
    const first = await more();
    const buttons = first.querySelectorAll('.destination');
    expect(buttons.length).to.equal(
      Number(trigger().querySelector('.count')!.textContent)
    );
    expect(first.querySelector('[data-entry="devices"]')).to.equal(null);
    expect(first.textContent).to.contain('Start something new');
    first
      .querySelector<HTMLButtonElement>('[aria-label="Pin Sessions"]')!
      .click();
    await waitUntil(() => visible().includes('sessions'));
    expect(first.querySelector('dialog')!.open).to.be.true;
    expect(first.activeElement?.getAttribute('data-entry')).to.equal('spend');
    first.querySelector<HTMLButtonElement>('.command:last-of-type')!.click();
    await waitUntil(
      () =>
        visible().includes('flows') && !root.querySelector('navigation-more')
    );
    expect(trigger().querySelector('.count')).to.equal(null);
    expect(root.activeElement).to.equal(trigger());
    window.history.replaceState(
      {},
      '',
      '/console/flows/executions/example?filter=open#row'
    );
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await waitUntil(() => getConsolePreferences().revealed.includes('runs'));
    const commands = await more();
    expect(commands.querySelector('.row')).to.equal(null);
    commands.querySelector<HTMLButtonElement>('.command:last-of-type')!.click();
    await waitUntil(() => !visible().includes('flows'));
    expect(visible()).to.eql([
      'home',
      'inbox',
      'rules',
      'runs',
      'sessions',
      'audit',
    ]);
    expect(
      root.querySelector('[aria-current="page"]')?.getAttribute('data-entry')
    ).to.equal('runs');
  });

  it('persists combined outcome additions and keeps secondary pages reachable', async () => {
    window.history.replaceState({}, '', '/console');
    choice = true;
    const el = await mount();
    const navigation = nav(el);
    navigation.outcomes = ['review', 'tools'];
    await waitUntil(() => getConsolePreferences().revealed.includes('spend'));
    navigation.outcomes = [];
    await navigation.updateComplete;
    expect(getConsolePreferences().revealed).to.eql([
      'agents',
      'tools',
      'rules',
      'flows',
      'runs',
      'spend',
    ]);
    const root = navigation.shadowRoot!;
    root
      .querySelector<HTMLButtonElement>('[aria-label="More Flows pages"]')!
      .click();
    await navigation.updateComplete;
    expect(root.querySelector('.more-panel a[href="/console/flows/trackers"]'))
      .to.exist;
    expect(root.querySelector('a[href="/console/flows"]')).to.exist;
  });

  it('ignores a cancelled history traversal and old-frame routes', async () => {
    const el = await mount();
    window.history.replaceState({}, '', '/console/tools');
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await el.updateComplete;
    expect(getConsolePreferences().revealed).to.eql([]);
    await setNewConsole(true);
    await waitUntil(() => getConsolePreferences().revealed.includes('tools'));
    window.history.replaceState({}, '', '/console/models');
    window.dispatchEvent(new PopStateEvent('popstate'));
    await el.updateComplete;
    await nav(el).updateComplete;
    expect(getConsolePreferences().revealed).to.eql(['tools']);
  });

  it('switches frames in place without replacing the routed child', async () => {
    const el = await mount();
    const child = el.querySelector('.routed-child');
    const main = el.shadowRoot!.querySelector('#console-main');
    await setNewConsole(true);
    await el.updateComplete;
    expect(nav(el)).to.exist;
    expect(el.querySelector('.routed-child')).to.equal(child);
    expect(el.shadowRoot!.querySelector('#console-main')).to.equal(main);
    await setNewConsole(false);
    await el.updateComplete;
    expect(nav(el)).to.equal(null);
    expect(el.querySelector('.routed-child')).to.equal(child);
    expect(el.shadowRoot!.querySelector('#console-main')).to.equal(main);
  });

  it('resolves the account once on confirmed opt-in without moving Find', async () => {
    let release!: (response: Response) => void;
    const account = fetchStub
      .withArgs(sinon.match(/account\/details$/))
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    const mask = fetchStub
      .withArgs(sinon.match(/console\/navigation$/))
      .callsFake(async () => consoleApi('/api/v1/console/navigation')!);
    const el = await mount();
    expect(account.called || mask.called).to.be.false;
    const save = setNewConsole(true);
    await waitUntil(() => account.called && mask.called);
    expect(nav(el)).to.equal(null);
    release(json({ id: 'account-1', organization_name: 'Selected account' }));
    await save;
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('.frame-account')?.textContent?.trim()
    ).to.equal('Selected account');
    expect(mask.callCount).to.equal(1);
    expect(account.callCount).to.equal(1);
  });

  for (const status of [403, 404, 503]) {
    it(`retains verified Classic access without stale preferences (${status})`, async () => {
      choice = false;
      const el = await mount();
      const previous = currentConsoleSession()!;
      const read = fetchStub.withArgs(sinon.match(/console\/me$/));
      read.resetHistory();
      read.resolves(new Response(null, { status }));
      window.dispatchEvent(
        new StorageEvent('storage', { key: 'preloop.console.changed' })
      );
      await loadConsolePreferences();
      window.dispatchEvent(new Event(LOCATION_CHANGED));
      await el.updateComplete;
      expect(read.callCount).to.equal(1);
      expect(previous.cache.disposed).to.be.true;
      expect(currentConsoleSession() === null).to.be.true;
      expect(getConsolePreferences().scope).to.equal('');
      expect(el.shadowRoot!.querySelector('#console-nav')).to.exist;
      expect(el.shadowRoot!.querySelector('slot:not([name])')).to.exist;
      expect(nav(el)).to.equal(null);
      read.callsFake(async () => consoleApi('/api/v1/console/me')!);
      choice = true;
      await loadConsolePreferences();
      await el.updateComplete;
      expect(nav(el)).to.exist;
      expect(
        el.shadowRoot!.querySelector('.frame-account')?.textContent?.trim()
      ).to.equal('Example Org');
    });
  }

  it('does not restore access to a denied route when the preference fails', async () => {
    fetchStub
      .withArgs(sinon.match(/auth\/users\/me$/))
      .callsFake(async () =>
        json({ id: 'member-1', account_id: 'account-1', permissions: [] })
      );
    const el = await fixture<ConsoleShell>(
      html`<console-shell></console-shell>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('permission-denied'));
    fetchStub
      .withArgs(sinon.match(/console\/me$/))
      .resolves(new Response(null, { status: 403 }));
    await loadConsolePreferences();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('permission-denied')).to.exist;
    expect(el.shadowRoot!.querySelector('slot:not([name])')).to.equal(null);
  });

  it('opens the drawer, makes the page inert, and returns focus on Escape', async () => {
    await setViewport({ width: 820, height: 800 });
    choice = true;
    const el = await mount();
    const navigation = nav(el);
    await navigation.updateComplete;
    const trigger = navigation.shadowRoot!.querySelector<HTMLButtonElement>(
      'aside.static .compact'
    )!;
    trigger.focus();
    trigger.click();
    await el.updateComplete;
    await navigation.updateComplete;
    const drawer =
      navigation.shadowRoot!.querySelector<HTMLElement>('aside.vnav')!;
    expect(drawer.getAttribute('role')).to.equal('dialog');
    expect(drawer.getAttribute('aria-label')).to.equal('Menu');
    expect(
      el.shadowRoot!.querySelector<HTMLElement>('.main-view')!.inert
    ).to.equal(true);
    await waitUntil(
      () =>
        navigation.shadowRoot!.activeElement === drawer.querySelector('.close'),
      'focus moves to Close'
    );
    drawer.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'Escape',
        bubbles: true,
        composed: true,
      })
    );
    await el.updateComplete;
    await navigation.updateComplete;
    expect(navigation.shadowRoot!.querySelector('aside.vnav')).to.equal(null);
    expect(navigation.shadowRoot!.activeElement).to.equal(trigger);
  });

  it('never draws the old frame or an account label from a superseded identity', async () => {
    choice = true;
    let finish!: (response: Response) => void;
    const delayed = new Promise<Response>((resolve) => (finish = resolve));
    const account = fetchStub
      .withArgs(sinon.match(/account\/details$/))
      .onFirstCall()
      .returns(delayed)
      .onSecondCall()
      .resolves(
        json({ id: 'account-1', organization_name: 'Current account' })
      );
    const el = await fixture<ConsoleShell>(
      html`<console-shell></console-shell>`
    );
    await waitUntil(() => account.called);
    expect(
      el.shadowRoot!.querySelector(
        'console-header,#console-nav,console-navigation'
      )
    ).to.be.null;
    window.dispatchEvent(new CustomEvent('auth-change'));
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('.frame-account')
        ?.textContent?.includes('Current account')
    );
    finish(json({ id: 'account-1', organization_name: 'Previous account' }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).not.to.contain('Previous account');
    expect(
      el.shadowRoot!.querySelector('.frame-account')?.textContent?.trim()
    ).to.equal('Current account');
  });

  it('mounts the multi-account trigger with its resolved label before Find moves', async () => {
    choice = true;
    fetchStub
      .withArgs(sinon.match(/\/features$/))
      .callsFake(async () => json({ features: { multi_account: true } }));
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>((done) => (resolve = done));
    const memberships = fetchStub
      .withArgs(sinon.match(/\/me\/memberships$/))
      .returns(pending);
    const el = await fixture<ConsoleShell>(
      html`<console-shell></console-shell>`
    );
    await waitUntil(() => memberships.called);
    try {
      expect(Boolean(el.shadowRoot!.querySelector('console-find-dialog'))).to.be
        .false;
    } finally {
      resolve(
        json([{ account_id: 'account-1', account_name: 'Selected account' }])
      );
    }
    await waitUntil(() => el.shadowRoot!.querySelector('console-find-dialog'));
    const label = el
      .shadowRoot!.querySelector('account-switcher')
      ?.shadowRoot?.querySelector('.trigger-name');
    expect(label?.textContent?.trim()).to.equal('Selected account');
    expect(memberships.callCount).to.equal(1);
  });

  it('shows the routed waiting count on Inbox', async () => {
    choice = true;
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).endsWith('/console/inbox/count')
        )
      )
      .callsFake(async () => json({ scope: 'synthetic-scope', count: 1250 }));
    const el = await mount();
    await waitUntil(() => nav(el).waiting === 1250);
    expect(
      el.shadowRoot!.querySelector('console-bottom-bar')!.waiting
    ).to.equal(1250);
    expect(
      el
        .shadowRoot!.querySelector('console-header')!
        .shadowRoot!.querySelector('.notification-button')
    ).to.be.null;
    expect(
      fetchStub
        .getCalls()
        .some((call) =>
          String(call.args[0]).includes('approval-requests?status=pending')
        )
    ).to.be.false;
    await el.updateComplete;
    await nav(el).updateComplete;
    const count = nav(el).shadowRoot!.querySelector(
      'aside.static [data-entry="inbox"] .count'
    );
    expect(count?.textContent?.trim()).to.equal('1250');
    const session = currentConsoleSession()!;
    const child = el.firstElementChild as HTMLElement;
    publishInboxAdvisories(child, session.cache, [
      { kind: 'approval', id: 'example' },
      { kind: 'flow', id: 'failed-flow' },
      { kind: 'flow', id: 'failed-flow' },
    ]);
    await waitUntil(() => nav(el).waiting === 1251);
    expect(
      el.shadowRoot!.querySelector('console-bottom-bar')!.waiting
    ).to.equal(1251);
    expect(currentConsoleSession()?.waiting).to.equal(1250);
    publishInboxAdvisories(child, undefined, []);
    expect(currentConsoleSession()?.advisories).to.equal(1);
    publishInboxAdvisories(child, session.cache, []);
    await waitUntil(() => nav(el).waiting === 1250);
  });

  it('keeps the review summary in step with scoped advisories and retry', async () => {
    choice = true;
    fetchStub
      .withArgs(sinon.match(/inbox\/count$/))
      .callsFake(async () => json({ scope: 'synthetic-scope', count: 0 }));
    fetchStub
      .withArgs(sinon.match(/approval-requests\?/))
      .onFirstCall()
      .resolves(new Response('{}', { status: 503 }))
      .onSecondCall()
      .resolves(json([]));
    const el = await mount();
    const cache = currentConsoleSession()!.cache;
    const source = el.firstElementChild as HTMLElement;
    const header = el.shadowRoot!.querySelector('console-header')!.shadowRoot!;
    const summary = (): string =>
      header.querySelector('sl-dialog .no-items')?.textContent?.trim() ?? '';
    const items = Array.from({ length: 8 }, (_, id) => ({
      kind: 'agent',
      id: String(id),
    }));
    publishInboxAdvisories(source, cache, items);
    await waitUntil(() => nav(el).waiting === 8);
    window.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'i', altKey: true })
    );
    await waitUntil(() =>
      header.querySelector('sl-dialog [role=alert] sl-button')
    );
    expect(summary()).to.equal('');
    header
      .querySelector<HTMLElement>('sl-dialog [role=alert] sl-button')!
      .click();
    await waitUntil(() => !!summary());
    expect(summary()).to.equal(
      'No approvals to decide. 8 other items waiting.'
    );
    expect(
      header.querySelector('sl-dialog a[slot=footer]')?.getAttribute('href')
    ).to.equal('/console/inbox');
    publishInboxAdvisories(source, cache, items.slice(0, 1));
    publishInboxAdvisories(source, undefined, items);
    await waitUntil(() => summary().includes('1 other item waiting.'));
    publishInboxAdvisories(source, cache, []);
    await waitUntil(() => summary() === 'No approvals to decide.');
  });

  it('never counts decisions beyond the preview limit as other items', async () => {
    choice = true;
    fetchStub
      .withArgs(sinon.match(/inbox\/count$/))
      .callsFake(async () => json({ scope: 'synthetic-scope', count: 12 }));
    fetchStub.withArgs(sinon.match(/approval-requests\?/)).callsFake(async () =>
      json(
        Array.from({ length: 10 }, (_, i) => ({
          id: String(i),
          tool_name: 'Check',
          requested_at: new Date().toISOString(),
          status: 'pending',
        }))
      )
    );
    const el = await mount();
    const cache = currentConsoleSession()!.cache;
    publishInboxAdvisories(el.firstElementChild as HTMLElement, cache, [
      { kind: 'agent', id: 'example' },
    ]);
    const header = el.shadowRoot!.querySelector('console-header')!.shadowRoot!;
    await waitUntil(() => nav(el).waiting === 13);
    header.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
    await waitUntil(() => header.querySelector('sl-dialog .no-items'));
    expect(header.querySelectorAll('sl-dialog .approval-item')).to.have.length(
      10
    );
    expect(
      header.querySelector('sl-dialog .no-items')!.textContent?.trim()
    ).to.equal('12 approvals waiting in Inbox. 1 other item waiting.');
  });

  it('shows only permitted Add actions on the first frame with navigation pending', async () => {
    choice = true;
    window.history.replaceState({}, '', '/console/flows');
    fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).callsFake(async () =>
      json({
        id: 'member-1',
        account_id: 'account-1',
        permissions: ['view_flows', 'create_flows', 'create_ai_models'],
      })
    );
    let release!: (r: Response) => void;
    fetchStub
      .withArgs(sinon.match(/console\/navigation$/))
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    const el = await mount();
    const add = el.shadowRoot!.querySelector('console-add-menu')!;
    await add.updateComplete;
    const trigger = add.shadowRoot!.querySelector('button.add')!;
    expect(add.actions.map((action) => action.id)).to.eql(['flow.create']);
    const left = trigger.getBoundingClientRect().left;
    release(consoleApi('/api/v1/console/navigation')!);
    await waitUntil(() => nav(el).shadowRoot!.querySelector('.foot a'));
    expect(trigger.getBoundingClientRect().left).to.equal(left);
  });

  it('keeps the account row at full height in a crowded phone drawer', async () => {
    await setViewport({ width: 390, height: 844 });
    choice = true;
    showEverything = true;
    const el = await mount();
    el.shadowRoot!.querySelector<HTMLButtonElement>('.frame-menu')!.click();
    const row = (): HTMLElement | null =>
      nav(el).shadowRoot!.querySelector('[data-testid=drawer-account]');
    await waitUntil(() => row());
    expect(row()!.getBoundingClientRect().height).to.be.at.least(44);
  });

  it('shows an agent advisory even when no decision is waiting', async () => {
    choice = true;
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).endsWith('/console/inbox/count')
        )
      )
      .callsFake(async () => json({ scope: 'synthetic-scope', count: 0 }));
    const el = await mount();
    await waitUntil(() => currentConsoleSession()?.waiting === 0);
    publishInboxAdvisories(
      el.firstElementChild as HTMLElement,
      currentConsoleSession()!.cache,
      [{ kind: 'agent', id: 'incomplete' }]
    );
    await waitUntil(() => nav(el).waiting === 1);
    expect(
      el.shadowRoot!.querySelector('console-bottom-bar')!.waiting
    ).to.equal(1);
  });

  it('fits a four-digit waiting count inside the 820 px rail', async () => {
    await setViewport({ width: 820, height: 800 });
    choice = true;
    fetchStub
      .withArgs(sinon.match(/\/console\/inbox\/count$/))
      .callsFake(async () => json({ scope: 'synthetic-scope', count: 1251 }));
    const el = await mount();
    await waitUntil(() => nav(el).waiting === 1251);
    await el.updateComplete;
    await nav(el).updateComplete;
    const root = nav(el).shadowRoot!;
    const row = root.querySelector<HTMLElement>(
      'aside.static [data-entry="inbox"]'
    )!;
    const count = row.querySelector<HTMLElement>('.count')!;
    const rail = root.querySelector<HTMLElement>('aside.static')!;
    const box = count.getBoundingClientRect();
    expect(count.scrollWidth).to.be.at.most(count.clientWidth + 1);
    expect(box.right).to.be.at.most(rail.getBoundingClientRect().right);
    expect(box.left).to.be.at.least(row.getBoundingClientRect().left);
    expect(count.textContent!.replace(/\s/g, '')).to.match(/^1,?251$/);
  });

  it('tints the whole active group row and puts the count at its end', async () => {
    await setViewport({ width: 1440, height: 900 });
    window.history.replaceState({}, '', '/console/inbox');
    choice = true;
    fetchStub
      .withArgs(sinon.match(/\/console\/inbox\/count$/))
      .callsFake(async () => json({ scope: 'synthetic-scope', count: 3 }));
    const el = await mount();
    await waitUntil(() => nav(el).waiting === 3);
    await el.updateComplete;
    const navigation = nav(el);
    await navigation.updateComplete;
    const root = navigation.shadowRoot!;
    const aside = root
      .querySelector<HTMLElement>('aside.static')!
      .getBoundingClientRect();
    const row = root.querySelector<HTMLElement>(
      'aside.static .group-row [data-entry="inbox"]'
    )!;
    expect(row.getAttribute('aria-current')).to.equal('page');
    const box = row.getBoundingClientRect();
    // The tint spans the row from the sidebar's left edge to its hairline.
    expect(Math.round(box.left)).to.equal(Math.round(aside.left));
    expect(box.right).to.be.closeTo(aside.right, 1);
    expect(box.width).to.be.at.least(230);
    const count = row.querySelector('.count')!.getBoundingClientRect();
    const chevron = root
      .querySelector<HTMLElement>(
        'aside.static [data-entry="inbox"] + .expand'
      )!
      .getBoundingClientRect();
    // The count ends right before the chevron, which sits at the row's end.
    expect(chevron.right).to.be.closeTo(box.right, 1);
    expect(count.right).to.be.at.most(chevron.left + 1);
    expect(count.right).to.be.at.least(chevron.left - 6);
  });

  it('shows every group chevron at rest, without hover or focus', async () => {
    await setViewport({ width: 1440, height: 900 });
    choice = true;
    const el = await mount();
    await nav(el).updateComplete;
    const chevrons = [
      ...nav(el).shadowRoot!.querySelectorAll<HTMLElement>(
        'aside.static .expand'
      ),
    ];
    expect(chevrons.length).to.be.greaterThan(0);
    for (const chevron of chevrons) {
      expect(Number(getComputedStyle(chevron).opacity)).to.be.greaterThan(0.4);
      expect(getComputedStyle(chevron).visibility).to.equal('visible');
    }
    // The Inbox group holds the Approvals list; one click shows it.
    const inbox = nav(el).shadowRoot!.querySelector<HTMLButtonElement>(
      'aside.static [data-entry="inbox"] + .expand'
    )!;
    inbox.click();
    await nav(el).updateComplete;
    const links = [
      ...nav(el).shadowRoot!.querySelectorAll('aside.static .more-panel a'),
    ].map((a) => a.getAttribute('href'));
    expect(links).to.include('/console/inbox/approvals');
  });

  it('keeps Tab inside the phone drawer and sizes its logo as a target', async () => {
    await setViewport({ width: 390, height: 844 });
    choice = true;
    const el = await mount();
    const navigation = nav(el);
    await navigation.updateComplete;
    navigation.dispatchEvent(
      new CustomEvent('console-nav-open', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    await navigation.updateComplete;
    const drawer =
      navigation.shadowRoot!.querySelector<HTMLElement>('aside.vnav')!;
    expect(drawer).to.exist;
    const skip = el.shadowRoot!.querySelector<HTMLElement>('a.skip-link')!;
    expect(skip.inert).to.equal(true);
    const logo = drawer.querySelector<HTMLElement>('a.logo')!;
    expect(logo.getBoundingClientRect().height).to.be.at.least(44);
    const targets = [
      ...drawer.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled])'
      ),
    ].filter((t) => t.getClientRects().length > 0);
    const first = targets[0]!;
    const last = targets.at(-1)!;
    last.focus();
    const forward = new KeyboardEvent('keydown', {
      key: 'Tab',
      bubbles: true,
      composed: true,
      cancelable: true,
    });
    last.dispatchEvent(forward);
    expect(forward.defaultPrevented).to.equal(true);
    expect(navigation.shadowRoot!.activeElement).to.equal(first);
    const back = new KeyboardEvent('keydown', {
      key: 'Tab',
      shiftKey: true,
      bubbles: true,
      composed: true,
      cancelable: true,
    });
    first.dispatchEvent(back);
    expect(back.defaultPrevented).to.equal(true);
    expect(navigation.shadowRoot!.activeElement).to.equal(last);
    // Closed again, the skip link is back in the tab order.
    navigation.dispatchEvent(
      new CustomEvent('console-nav-close', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    expect(skip.inert).to.equal(false);
  });

  it('keeps the old top bar and person button size below 768 px', async () => {
    await setViewport({ width: 390, height: 844 });
    await setConsoleFramesAvailable(true);
    choice = false;
    const el = await mount();
    const header = el.shadowRoot!.querySelector('console-header')!;
    await header.updateComplete;
    expect(header.hasAttribute('new-frame')).to.equal(false);
    const trigger =
      header.shadowRoot!.querySelector<HTMLElement>('.user-menu-trigger');
    if (trigger) {
      expect(getComputedStyle(trigger).minHeight).not.to.equal('44px');
    }
  });

  it('keeps the skip link, the main target and the banners', async () => {
    choice = true;
    const el = await mount();
    const root = el.shadowRoot!;
    expect(root.querySelector('a.skip-link')).to.exist;
    expect(root.querySelector('#console-main')).to.exist;
    const order = [
      ...root.querySelectorAll(
        'kill-switch-banner, approval-bypass-banner, runner-policy-banner, usage-nudge-banner'
      ),
    ].map((n) => n.localName);
    expect(order).to.eql([
      'kill-switch-banner',
      'approval-bypass-banner',
      'runner-policy-banner',
      'usage-nudge-banner',
    ]);
  });

  it('draws no navigation in window mode', async () => {
    choice = true;
    window.history.replaceState({}, '', '/console/sessions?window=1');
    const el = await mount();
    expect(nav(el)).to.equal(null);
    expect(el.shadowRoot!.querySelector('console-bottom-bar')).to.equal(null);
  });

  it('gates a new path by the page it mounts', async () => {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const consoleReply = consoleApi(url, init);
        if (consoleReply) return consoleReply;
        if (url.endsWith('/api/v1/features')) {
          return json({ plugins: [], features: { policies_console: true } });
        }
        if (url.endsWith('/api/v1/auth/users/me')) {
          return json({
            id: 'member-1',
            account_id: 'account-1',
            username: 'test',
            email: 'test@example.com',
            email_verified: true,
            permissions: ['view_agents'],
          });
        }
        return json([]);
      }
    );
    window.history.replaceState({}, '', '/console/spend');
    choice = true;
    const el = await fixture<ConsoleShell>(
      html`<console-shell><div>child</div></console-shell>`
    );
    await waitUntil(
      () => el.shadowRoot!.querySelector('permission-denied'),
      'denied like /console/cost/spend'
    );
    expect(getConsolePreferences().revealed).to.eql([]);
    const root = nav(el).shadowRoot!;
    expect(root.querySelector('[aria-current]')).to.equal(null);
    root.querySelector<HTMLButtonElement>('button.more')!.click();
    await nav(el).updateComplete;
    const menu = root.querySelector('navigation-more')!;
    await menu.updateComplete;
    expect(menu.shadowRoot!.textContent).not.to.contain('Start something new');
    expect(menu.shadowRoot!.querySelector('[data-entry="spend"]')).to.equal(
      null
    );
    window.history.replaceState({}, '', '/console/agents');
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await waitUntil(() => el.shadowRoot!.querySelector('slot:not([name])'));
  });

  it('uses the same permitted forms in Find and Add and drops them on access loss', async () => {
    const catalogue = fetchStub.withArgs('/api/v1/actions');
    catalogue.callsFake(async () =>
      json({
        version: 2,
        visibility_revision: 'v1',
        actions: [
          {
            id: 'model.add',
            title: 'Add a model',
            aliases: ['model.create'],
            phrases: ['connect a model'],
            addable: true,
          },
          {
            id: 'flow.create',
            title: 'New flow',
            aliases: [],
            phrases: [],
            addable: false,
          },
        ],
      })
    );
    const el = await mount();
    expect(catalogue.called).to.be.false;
    await setNewConsole(true);
    const add = () => el.shadowRoot!.querySelector('console-add-menu')!;
    const find = () => el.shadowRoot!.querySelector('console-find-dialog')!;
    await waitUntil(() => add()?.actions.length === 1);
    expect(add().actions[0]).to.include({
      id: 'model.add',
      href: '/console/models',
    });
    expect(find().actions[0].phrases).to.include('connect a model');
    expect(find().actions.map((row) => row.id)).to.eql(['model.add']);
    catalogue.callsFake(async () => new Response(null, { status: 403 }));
    await find().open();
    await waitUntil(() => add().actions.length === 0);
    expect(find().actions).to.be.empty;
    await setNewConsole(false);
    expect(find()).to.equal(null);
  });

  it('limits Find to scoped session titles and cancels reads on permission changes', async () => {
    choice = true;
    const sessions = fetchStub.withArgs('/api/v1/sessions/query');
    sessions.callsFake(async () =>
      json({
        items: [
          {
            id: 'runtime-1',
            runtime_session_id: 'runtime-1',
            title: 'Build',
            display_title: 'Tab · Build',
          },
          {
            id: 'thread-2',
            conversation_id: '2',
            title: 'Build logs',
            display_title: 'Build logs',
          },
        ],
      })
    );
    fetchStub
      .withArgs(sinon.match(/\/agents\?/))
      .callsFake(async () => json({ items: [] }));
    const el = await mount();
    const find = el.shadowRoot!.querySelector('console-find-dialog')!;
    await find.open();
    const input = find.shadowRoot!.querySelector('input')!;
    input.value = 'build';
    input.dispatchEvent(new Event('input'));
    const links = () => [
      ...find.shadowRoot!.querySelectorAll<HTMLElement>('[data-kind="object"]'),
    ];
    await waitUntil(() => links().length === 2);
    expect(links()[1].textContent).to.contain('Tab · Build');
    expect(links().map((row) => row.dataset.href)).to.eql([
      '/console/flow-conversations/2/talk',
      '/console/sessions?sessionId=runtime-1',
    ]);
    expect(JSON.parse(sessions.firstCall.args[1].body)).to.include({
      query: 'build',
      limit: 8,
      include_snippet_text: false,
    });
    sessions.callsFake(
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) =>
          init.signal?.addEventListener('abort', () =>
            reject(new DOMException('Cancelled', 'AbortError'))
          )
        )
    );
    input.value = 'builds';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => sessions.callCount === 2);
    const signal = sessions.lastCall.args[1].signal;
    fetchStub.withArgs('/api/v1/console/navigation').callsFake(async () =>
      json({
        scope: 'synthetic-scope',
        permission_revision: 'p2',
        children: { home: ['briefing'] },
        exists: {},
        sections: [],
      })
    );
    await loadNavigation();
    await waitUntil(() => signal.aborted);
    expect(find.search).to.equal(null);
    expect(find.pages.map((row) => row.href)).not.to.include(
      '/console/sessions'
    );
    expect(links()).to.be.empty;
  });

  it('publishes a scoped session for the new frame and disposes it on leave', async () => {
    choice = true;
    const el = await mount();
    await waitUntil(() => currentConsoleSession()?.enabled, 'session');
    const session = currentConsoleSession()!;
    expect(session.cache.scope.scope).to.equal('synthetic-scope');
    await setNewConsole(false);
    await el.updateComplete;
    // Same scope: the cache is kept, only the choice changes.
    expect(currentConsoleSession()?.cache).to.equal(session.cache);
    expect(currentConsoleSession()?.enabled).to.equal(false);
    el.remove();
    expect(session.cache.disposed).to.equal(true);
    expect(currentConsoleSession()).to.equal(null);
  });

  for (const path of [
    '/console/people/access',
    '/console/settings/access-grants',
  ]) {
    it(`refuses ${path} without reading grants until the previous frame is chosen`, async () => {
      await import('./hierarchy/access-grants-view');
      choice = true;
      history.replaceState({}, '', path);
      fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).callsFake(async () =>
        json({
          id: 'member-1',
          account_id: 'account-1',
          permissions: ['view_users'],
        })
      );
      const shell = await fixture<ConsoleShell>(
        html`<console-shell
          ><access-grants-view></access-grants-view
        ></console-shell>`
      );
      await waitUntil(() => currentConsoleSession()?.enabled);
      await shell.updateComplete;
      const denied = () => shell.shadowRoot!.querySelector('permission-denied');
      const reads = () =>
        fetchStub
          .getCalls()
          .filter((c) =>
            /\/(access-grants|subaccounts|users|teams)$/.test(String(c.args[0]))
          );
      expect(reads()).to.have.length(0);
      expect(denied()?.requiredPermission).to.equal('manage_users');
      expect(shell.shadowRoot!.querySelector('slot:not([name])')).not.to.exist;
      await setNewConsole(false);
      await waitUntil(() => reads().length > 0);
      expect(denied()).not.to.exist;
      await setNewConsole(true);
      await shell.updateComplete;
      expect(denied()?.requiredPermission).to.equal('manage_users');
      expect(shell.firstElementChild!.shadowRoot!.querySelector('form')).not.to
        .exist;
    });
  }

  it('retires the grants response when manage_users is revoked during the read', async () => {
    await import('./hierarchy/access-grants-view');
    choice = true;
    history.replaceState({}, '', '/console/people/access');
    let complete!: (value: Response) => void;
    fetchStub.withArgs(sinon.match(/\/access-grants$/)).callsFake(
      () =>
        new Promise<Response>((resolve) => {
          complete = resolve;
        })
    );
    const shell = await fixture<ConsoleShell>(
      html`<console-shell
        ><access-grants-view></access-grants-view
      ></console-shell>`
    );
    await waitUntil(() => !!complete);
    fetchStub
      .withArgs(sinon.match(/auth\/users\/me$/))
      .callsFake(async () =>
        json({ id: 'member-1', account_id: 'account-1', permissions: [] })
      );
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    await waitUntil(
      () => !!shell.shadowRoot!.querySelector('permission-denied')
    );
    complete(
      json({
        items: [
          {
            id: 'g1',
            subject_name: 'Private subject',
            level: 'read',
            target: 'all',
          },
        ],
      })
    );
    await new Promise((resolve) => requestAnimationFrame(resolve));
    const page = shell.firstElementChild!.shadowRoot!;
    expect(page.textContent).not.to.contain('Private subject');
    expect(page.querySelector('form')).not.to.exist;
    expect(fetchStub.calledWithMatch(sinon.match(/\/(users|teams)$/))).to.be
      .false;
  });

  describe('Classic frame renewal', () => {
    const member = { id: 'member', account_id: 'account', person_id: 'person' };
    const grant = ['view_flows', 'view_cost', 'view_projects'];
    const reduced = ['view_flows', 'view_projects'];
    const spend = '/console/cost/spend';
    const gateway = '/console/cost/gateway';
    let profileRead: sinon.SinonStub;
    let shell: ConsoleShell;
    let version: number;

    async function openFrame(
      permissions: unknown,
      preference: 'missing' | null | false = 'missing'
    ): Promise<void> {
      version = 1;
      localStorage.setItem('accessToken', memberToken(version));
      history.replaceState({}, '', gateway);
      if (preference === 'missing') {
        fetchStub
          .withArgs(sinon.match(/console\/me$/))
          .callsFake(async () => new Response(null, { status: 404 }));
      } else choice = preference;
      profileRead = fetchStub.withArgs(sinon.match(/auth\/users\/me$/));
      profileRead.callsFake(async () => json({ ...member, permissions }));
      shell = await mount();
      expect(!!currentConsoleSession()).to.equal(preference !== 'missing');
    }

    async function renew(permissions: unknown): Promise<void> {
      const reads = profileRead.callCount;
      profileRead.callsFake(async () => json({ ...member, permissions }));
      renewMember(memberToken(++version));
      await getUserProfile();
      await shell.updateComplete;
      expect(profileRead.callCount).to.equal(reads + 1);
    }

    function expectCost(allowed: boolean): void {
      const root = shell.shadowRoot!;
      for (const href of [spend, gateway]) {
        expect(!!root.querySelector(`a[href="${href}"]`), href).to.equal(
          allowed
        );
        expect(shell['_deniedPermissionForPath'](href)).to.equal(
          allowed ? null : 'view_cost'
        );
      }
      expect(!!root.querySelector('permission-denied')).to.equal(!allowed);
      expect(!!root.querySelector('#console-main slot')).to.equal(allowed);
    }

    for (const [start, preference] of [
      [null, 'missing'],
      [grant, 'missing'],
      [grant, false],
      [grant, null],
    ] as const) {
      it(`keeps both Cost links and routes out after omission (boot ${start ? 'list' : 'OSS'}, choice ${preference})`, async () => {
        await openFrame(start, preference);
        expectCost(true);
        const first = currentConsoleSession();
        const draft = document.createElement('input');
        shell.firstElementChild!.append(draft);
        draft.value = 'unsaved';
        draft.focus();
        draft.setSelectionRange(2, 6);
        await renew(start);
        expectCost(true);
        expect(currentConsoleSession()?.cache === first?.cache).to.be.true;
        expect(document.activeElement === draft).to.be.true;
        expect([draft.value, draft.selectionStart, draft.selectionEnd]).to.eql([
          'unsaved',
          2,
          6,
        ]);
        const before = currentUserProfile();
        let during: boolean | undefined;
        const stop = onApiCachesInvalidated((reason) => {
          during = reason === 'refresh' && currentUserProfile() === before;
        });
        try {
          await renew(reduced);
        } finally {
          stop();
        }
        expect(during).to.be.true;
        expect(currentUserProfile()?.permissions).to.eql(reduced);
        expectCost(false);
        const restricted = currentConsoleSession();
        if (first) expect(first.cache.disposed).to.be.true;
        await renew(undefined);
        expect(profileRead.callCount).to.equal(4);
        expectCost(false);
        if (restricted) expect(restricted.cache.disposed).to.be.true;
        expect(currentConsoleSession() === null).to.be.true;
        expect(matchesConsoleReader(await getUserProfile())).to.be.false;
      });
    }

    for (const [label, invalid] of [
      ['null', null],
      ['string', 'view_cost'],
      ['object', {}],
      ['mixed list', ['view_cost', false]],
      ['empty name', ['view_cost', ' ']],
    ] as const) {
      it(`withdraws a grant on ${label} and needs a fresh list to recover`, async () => {
        await openFrame(grant);
        await renew(invalid);
        expectCost(false);
        expect(shell['_profileUnavailable']).to.be.true;
        expect(shell['_scope']).to.equal('');
        expect(shell['_profile']).to.equal(null);
        await renew(undefined);
        expectCost(false);
        await renew([]);
        expectCost(false);
        expect(shell['_profileUnavailable']).to.be.false;
        await renew(grant);
        expectCost(true);
      });
    }

    it('keeps historical Classic omission and explicit OSS null until a list is established', async () => {
      await openFrame(undefined);
      expectCost(true);
      await renew(undefined);
      expectCost(true);
      await renew(null);
      expectCost(true);
      await renew([]);
      expectCost(false);
      await renew(null);
      expectCost(false);
    });

    it('follows accepted reads without a choice cache and ignores an invalidated late grant', async () => {
      await openFrame(grant);
      const read = async (permissions: unknown): Promise<void> => {
        profileRead.callsFake(async () => json({ ...member, permissions }));
        invalidateUserProfileCache();
        await getUserProfile();
        await shell.updateComplete;
      };
      await read(reduced);
      expectCost(false);
      let finish!: (response: Response) => void;
      profileRead.returns(
        new Promise<Response>((resolve) => (finish = resolve))
      );
      renewMember(memberToken(++version));
      const pending = getUserProfile();
      await read(undefined);
      expectCost(false);
      finish(json({ ...member, permissions: grant }));
      await pending;
      await shell.updateComplete;
      expectCost(false);
      await read(grant);
      expectCost(true);
      expect(profileRead.callCount).to.equal(5);
    });

    it('never restores a scoped list as OSS when the choice endpoint disappears', async () => {
      await openFrame(grant, null);
      await renew(reduced);
      const cache = currentConsoleSession()!.cache;
      fetchStub
        .withArgs(sinon.match(/console\/me$/))
        .callsFake(async () => new Response(null, { status: 404 }));
      await loadConsolePreferences();
      expect(cache.disposed).to.be.true;
      expect(currentConsoleSession() === null).to.be.true;
      await renew(undefined);
      expectCost(false);
      await renew(grant);
      expectCost(true);
    });

    it('discards a late refusal after a newer accepted read', async () => {
      await openFrame(grant);
      await renew(reduced);
      let finish!: (response: Response) => void;
      profileRead.returns(
        new Promise<Response>((resolve) => (finish = resolve))
      );
      renewMember(memberToken(++version));
      const pending = getUserProfile().catch(() => null);
      invalidateUserProfileCache();
      profileRead.callsFake(async () =>
        json({ ...member, permissions: grant })
      );
      await getUserProfile();
      await shell.updateComplete;
      expectCost(true);
      finish(new Response(null, { status: 403 }));
      await pending;
      await shell.updateComplete;
      expectCost(true);
    });

    it('cannot keep the old grant on a failed renewal under another login', async () => {
      await openFrame(grant);
      profileRead.callsFake(async () => new Response(null, { status: 503 }));
      renewMember(
        'x.' +
          btoa(
            JSON.stringify({
              sub: member.id,
              account_id: member.account_id,
              sid: 'next',
            })
          ) +
          '.x'
      );
      await getUserProfile().catch(() => null);
      await shell.updateComplete;
      expectCost(false);
    });

    it('does not downgrade an accepted list if the login renews during the choice read', async () => {
      localStorage.setItem('accessToken', memberToken(1));
      history.replaceState({}, '', gateway);
      let finish!: (response: Response) => void;
      fetchStub
        .withArgs(sinon.match(/console\/me$/))
        .returns(new Promise<Response>((resolve) => (finish = resolve)));
      profileRead = fetchStub.withArgs(sinon.match(/auth\/users\/me$/));
      profileRead.callsFake(async () =>
        json({ ...member, permissions: reduced })
      );
      shell = await fixture<ConsoleShell>(
        html`<console-shell></console-shell>`
      );
      await getUserProfile();
      profileRead.callsFake(async () => json(member));
      renewMember(memberToken(2));
      finish(new Response(null, { status: 404 }));
      await consoleSessionReady();
      await shell.updateComplete;
      expectCost(false);
      expect(profileRead.callCount).to.equal(2);
    });

    it('keeps the RBAC boundary through a failed profile and replacement cache', async () => {
      fetchStub
        .withArgs(sinon.match(/ci-identities\/capabilities$/))
        .callsFake(async () =>
          json({
            available: true,
            can_view: true,
            supported_actions: CI_ACTIONS,
          })
        );
      await openFrame(grant, false);
      const ciLink = () =>
        shell.shadowRoot!.querySelector(
          'a[href="/console/settings/ci-identities"]'
        );
      expect(ciLink()).to.exist;
      const first = currentConsoleSession()!;
      first.waiting = 3;
      first.advisories = 2;
      profileRead.callsFake(async () => new Response(null, { status: 403 }));
      renewMember(memberToken(++version));
      await getUserProfile().catch(() => null);
      await shell.updateComplete;
      expectCost(false);
      expect(ciLink()).not.to.exist;
      expect(first.cache.disposed).to.be.true;
      expect(currentConsoleSession() === null).to.be.true;
      await renew(null);
      expectCost(false);
      await renew(reduced);
      expectCost(false);
      const next = currentConsoleSession()!;
      expect(next.permissions).to.eql(reduced);
      expect(next.waiting).to.be.undefined;
      expect(next.advisories).to.be.undefined;
      await renew(grant);
      expectCost(true);
      expect(next.cache.disposed).to.be.true;
    });

    it('keeps a reduced Classic frame through a transient error and rejects omission on retry', async () => {
      await openFrame(grant);
      await renew(reduced);
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
        shouldClearNativeTimers: true,
      });
      try {
        profileRead.onCall(2).resolves(new Response(null, { status: 503 }));
        profileRead.onCall(3).resolves(json(member));
        renewMember(memberToken(++version));
        await getUserProfile().catch(() => null);
        await clock.tickAsync(0);
        expectCost(false);
        expect(shell['_permissions']).to.eql(reduced);
        await clock.tickAsync(1000);
        expect(profileRead.callCount).to.equal(4);
        await getUserProfile();
        await shell.updateComplete;
        expectCost(false);
        expect(shell['_profileUnavailable']).to.be.true;
        await renew(grant);
        expectCost(true);
      } finally {
        clock.restore();
      }
    });

    for (const change of [
      { id: 'different' },
      { account_id: 'different' },
      { person_id: 'different' },
    ]) {
      it(`rejects a changed ${Object.keys(change)[0]} during renewal even after withdrawal`, async () => {
        await openFrame(grant);
        await renew(undefined);
        expectCost(false);
        profileRead.callsFake(async () =>
          json({ ...member, ...change, permissions: grant })
        );
        renewMember(memberToken(++version));
        await getUserProfile();
        await shell.updateComplete;
        expectCost(false);
        await renew(reduced);
        expect(shell['_permissions']).to.eql(reduced);
      });
    }

    it('does not reclassify the cached omission when the same login reopens Classic', async () => {
      await openFrame(grant);
      await renew(reduced);
      await renew(undefined);
      expectCost(false);
      const reopen = async (): Promise<void> => {
        shell = await fixture<ConsoleShell>(
          html`<console-shell></console-shell>`
        );
        await consoleSessionReady();
        await shell.updateComplete;
      };
      shell.remove();
      await reopen();
      expectCost(false);
      await renew(grant);
      expectCost(true);

      shell.remove();
      localStorage.removeItem('accessToken');
      window.dispatchEvent(new Event('auth-change'));
      profileRead.callsFake(async () => json({ ...member, permissions: null }));
      renewMember(memberToken(++version));
      await reopen();
      expectCost(true);
    });

    it('clears the old page across account, person and sign-out boundaries', async () => {
      await openFrame(grant);
      await renew(reduced);
      const old = shell.firstElementChild!;
      const other = { ...member, account_id: 'other' };
      profileRead.callsFake(async () => json({ ...other, permissions: null }));
      renewMember(memberToken(++version, member.id, other.account_id));
      await consoleSessionReady();
      await shell.updateComplete;
      expect(old.isConnected).to.be.false;
      expectCost(true);
      const draft = document.createElement('input');
      shell.append(draft);
      profileRead.callsFake(async () =>
        json({ ...other, person_id: 'another', permissions: [] })
      );
      window.dispatchEvent(new Event('auth-change'));
      await consoleSessionReady();
      await shell.updateComplete;
      expect(draft.isConnected).to.be.false;
      expectCost(false);
      localStorage.removeItem('accessToken');
      window.dispatchEvent(new Event('auth-change'));
      await shell.updateComplete;
      expect(shell.shadowRoot!.querySelector('console-header')).not.to.exist;
      profileRead.callsFake(async () => json({ ...member, permissions: null }));
      renewMember(memberToken(++version));
      await consoleSessionReady();
      await shell.updateComplete;
      expectCost(true);
    });
  });

  describe('warm Classic cost permissions', () => {
    const viewer = {
      id: 'member',
      account_id: 'account',
      person_id: 'person',
      permissions: ['view_agents', 'view_runtime_sessions', 'view_ai_models'],
    };
    const team = {
      ...viewer,
      permissions: [...viewer.permissions, 'view_cost'],
    };
    let profileRead: sinon.SinonStub;
    let shell: ConsoleShell;
    let clock: sinon.SinonFakeTimers;

    beforeEach(async () => {
      choice = false;
      history.replaceState({}, '', '/console/agents');
      localStorage.setItem('accessToken', memberToken(1));
      profileRead = fetchStub.withArgs(sinon.match(/auth\/users\/me$/));
      profileRead.callsFake(async () => json(viewer));
      shell = await mount();
      profileRead.resetHistory();
      clock = sinon.useFakeTimers({ now: Date.now(), toFake: ['Date'] });
    });

    afterEach(() => clock.restore());

    it('reconciles a fresh team grant and removal without replacing the draft', async () => {
      const original = currentConsoleSession()!;
      const draft = document.createElement('input');
      draft.value = 'unsaved';
      shell.firstElementChild!.append(draft);
      const costs = new SessionCostAccess(shell);
      profileRead.callsFake(async () => json(team));
      expect((await readAgentAccess()).canSpend).to.be.false;
      expect(profileRead.callCount).to.equal(0);
      clock.tick(46000);
      const [access] = await Promise.all([readAgentAccess(), getUserProfile()]);
      expect(access.canSpend).to.be.true;
      await waitUntil(() => costs.allowed);
      const granted = currentConsoleSession()!;
      expect(original.cache.disposed).to.be.true;
      expect(granted.cache.scope.accessRevision).to.contain('view_cost');
      expect(profileRead.callCount).to.equal(1);
      clock.tick(46000);
      profileRead.callsFake(async () => json(viewer));
      await getUserProfile();
      expect(costs.allowed).to.be.false;
      expect(granted.cache.disposed).to.be.true;
      expect((await readAgentAccess()).canSpend).to.be.false;
      expect(profileRead.callCount).to.equal(2);
      expect(draft.isConnected && draft.value).to.equal('unsaved');
    });

    it('uses the returning list read once when it also refreshes the profile', async () => {
      await import('./agents-view');
      clock.tick(46000);
      let finish!: (response: Response) => void;
      profileRead.returns(
        new Promise<Response>((resolve) => (finish = resolve))
      );
      const lists = fetchStub.withArgs(sinon.match(/\/agents\?/));
      lists.callsFake(async () =>
        json({
          items: [
            {
              id: 'mixed',
              display_name: 'Sample mixed',
              agent_kind: 'custom',
              managed_mcp_servers: [],
              total_requests: 2,
              estimated_cost: 12.34,
              cost_unpriced_requests: 1,
              usage_computed: true,
            },
          ],
          total: 1,
        })
      );
      const list = document.createElement('agents-view');
      shell.firstElementChild!.append(list);
      await waitUntil(() => lists.called && profileRead.called);
      finish(json(team));
      await waitUntil(() => list.shadowRoot?.textContent?.includes('$12.34'));
      list.remove();
      expect(lists.callCount).to.equal(1);
      expect(profileRead.callCount).to.equal(1);
    });

    it('keeps the previous scope on a failed read and verifies the next attempt', async () => {
      const previous = currentConsoleSession()!;
      clock.tick(46000);
      profileRead.onFirstCall().resolves(new Response(null, { status: 503 }));
      profileRead.onSecondCall().resolves(json(team));
      expect((await readAgentAccess()).canSpend).to.be.false;
      expect(previous.cache.disposed).to.be.false;
      expect(profileRead.callCount).to.equal(1);
      expect((await readAgentAccess()).canSpend).to.be.true;
      expect(profileRead.callCount).to.equal(2);
    });

    for (const change of [
      { id: 'other' },
      { account_id: 'other' },
      { person_id: 'other' },
      { enroll_only: true },
      { permissions: null },
      { permissions: undefined },
    ]) {
      it(`rejects an incompatible fresh profile (${Object.keys(change)[0]} ${Object.values(change)[0]})`, async () => {
        clock.tick(46000);
        profileRead.callsFake(async () => json({ ...team, ...change }));
        const previous = currentConsoleSession()!;
        expect((await readAgentAccess()).canSpend).to.be.false;
        expect(previous.cache.disposed).to.be.true;
        expect(currentConsoleSession() === null).to.be.true;
      });
    }

    it('does not adopt a late grant after a silent actor change', async () => {
      clock.tick(46000);
      let finish!: (response: Response) => void;
      profileRead.returns(
        new Promise<Response>((resolve) => (finish = resolve))
      );
      const reading = readAgentAccess();
      await waitUntil(() => profileRead.called);
      localStorage.setItem('accessToken', memberToken(2, 'other'));
      finish(json(team));
      expect((await reading).canSpend).to.be.false;
      expect(currentConsoleSession()?.permissions).not.to.include('view_cost');
    });

    for (const claims of [
      { sub: 'other' },
      { account_id: 'other' },
      { sid: 'other' },
      { login_session_id: 'other' },
      { impersonated_by: 'other' },
    ]) {
      it(`rejects a changed ${Object.keys(claims)[0]} before the storage signal`, async () => {
        clock.tick(46000);
        const payload = { sub: 'member', account_id: 'account', ...claims };
        localStorage.setItem(
          'accessToken',
          'x.' + btoa(JSON.stringify(payload)) + '.x'
        );
        profileRead.callsFake(async () => json(team));
        const previous = currentConsoleSession()!;
        expect((await readAgentAccess()).canSpend).to.be.false;
        expect(previous.cache.disposed).to.be.true;
        expect(currentConsoleSession() === null).to.be.true;
        const costs = new SessionCostAccess(shell);
        await getUserProfile();
        await shell.updateComplete;
        expect(costs.allowed).to.be.false;
      });
    }

    it('shares one activity check across mounted readers after expiry', async () => {
      clock.tick(46000);
      profileRead.callsFake(async () => json(team));
      await getUserProfile();
      const readers = [
        new SessionCostAccess(shell),
        new SessionCostAccess(shell),
      ];
      await waitUntil(() => readers.every((reader) => reader.allowed));
      const granted = currentConsoleSession()!.cache;
      profileRead.resetHistory();
      clock.tick(46000);
      shell.requestUpdate();
      await waitUntil(() => readers.every((reader) => reader.allowed));
      expect(profileRead.callCount).to.equal(1);
      expect(granted.disposed).to.be.false;
      clock.tick(46000);
      profileRead.callsFake(async () => json(viewer));
      shell.requestUpdate();
      await waitUntil(() => granted.disposed);
      expect(readers.some((reader) => reader.allowed)).to.be.false;
      expect(profileRead.callCount).to.equal(2);
    });

    it('suspends a grant at expiry and accepts a verified same-login rotation', async () => {
      const costs = new SessionCostAccess(shell);
      await readAgentAccess();
      clock.tick(46000);
      profileRead.callsFake(async () => json(team));
      const access = await readAgentAccess();
      await waitUntil(() => costs.allowed);
      const cache = currentConsoleSession()!.cache;
      clock.tick(46000);
      expect(costs.allowed).to.be.false;
      expect(access.canSpend).to.be.false;
      localStorage.setItem('accessToken', memberToken(2));
      window.dispatchEvent(
        new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
      );
      await waitUntil(() => costs.allowed);
      expect(currentConsoleSession()!.cache === cache).to.be.true;
      expect(profileRead.callCount).to.equal(2);
      cache.dispose();
      expect(costs.allowed).to.be.false;
      expect((await readAgentAccess()).canSpend).to.be.false;
    });
  });

  describe('same-person permission refresh', () => {
    let el: ConsoleShell;
    let clock: sinon.SinonFakeTimers;
    let profileRead: sinon.SinonStub;
    const profile = {
      id: 'member-1',
      account_id: 'account-1',
      person_id: 'person-1',
      permissions: ['view_policies'],
    };

    beforeEach(async () => {
      choice = true;
      history.replaceState({}, '', '/console/rules?tab=active');
      profileRead = fetchStub.withArgs(sinon.match(/auth\/users\/me$/));
      profileRead.callsFake(async () => json(profile));
      el = await mount();
      profileRead.resetHistory();
      clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
        shouldClearNativeTimers: true,
      });
    });

    afterEach(() => clock.restore());

    async function refresh(): Promise<void> {
      window.dispatchEvent(
        new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
      );
      // Join the same in-flight read so the response has been decoded.
      await getUserProfile().catch(() => null);
      await clock.tickAsync(0);
      await el.updateComplete;
    }

    it('keeps the active page through a 503 and applies a revocation on retry', async () => {
      const session = currentConsoleSession()!;
      const frame = nav(el);
      const child = el.firstElementChild;
      profileRead.onFirstCall().resolves(new Response(null, { status: 503 }));
      profileRead
        .onSecondCall()
        .resolves(json({ ...profile, permissions: [] }));
      await refresh();
      expect(profileRead.callCount).to.equal(1);
      expect(currentConsoleSession()?.cache === session.cache).to.be.true;
      expect(session.cache.disposed).to.be.false;
      expect(currentConsoleSession()?.permissions).to.eql(['view_policies']);
      expect(nav(el)).to.equal(frame);
      expect(nav(el).owner).to.equal('rules');
      expect(el.firstElementChild).to.equal(child);
      expect(el.shadowRoot!.querySelector('slot:not([name])')).to.exist;
      expect(location.pathname + location.search).to.equal(
        '/console/rules?tab=active'
      );

      await clock.tickAsync(1000);
      expect(profileRead.callCount).to.equal(2);
      await getUserProfile();
      await el.updateComplete;
      expect(session.cache.disposed).to.be.true;
      expect(currentConsoleSession()?.permissions).to.eql([]);
      expect(el.shadowRoot!.querySelector('permission-denied')).to.exist;
    });

    it('bounds transport retries and accepts the next refresh', async () => {
      const first = currentConsoleSession()!;
      profileRead.rejects(new TypeError('Network unavailable'));
      await refresh();
      await clock.tickAsync(60000);
      expect(profileRead.callCount).to.equal(2);
      expect(currentConsoleSession()?.cache === first.cache).to.be.true;
      profileRead.callsFake(async () => json({ ...profile, permissions: [] }));
      await refresh();
      expect(first.cache.disposed).to.be.true;
    });

    for (const [reason, response] of [
      [
        'unauthorized',
        () => new Response('{"error":"unauthorized"}', { status: 401 }),
      ],
      ['forbidden', () => new Response(null, { status: 403 })],
      [
        'different account',
        () => json({ ...profile, account_id: 'account-2' }),
      ],
      ['different membership', () => json({ ...profile, id: 'member-2' })],
      ['different person', () => json({ ...profile, person_id: 'person-2' })],
      ['missing identity', () => json({})],
      ['malformed response', () => new Response('{')],
    ] as const) {
      it(`fails closed without retry on ${reason}`, async () => {
        const first = currentConsoleSession()!;
        profileRead.callsFake(async () => response());
        await refresh();
        await clock.tickAsync(5000);
        expect(profileRead.callCount).to.equal(1);
        expect(first.cache.disposed).to.be.true;
        expect(currentConsoleSession() === null).to.be.true;
        expect(el.shadowRoot!.querySelector('permission-denied')).to.exist;
      });
    }

    it('keeps access withdrawn when a new permission revision cannot be read', async () => {
      const first = currentConsoleSession()!;
      const mask = await consoleApi('/api/v1/console/navigation')!.json();
      fetchStub
        .withArgs(sinon.match(/console\/navigation$/))
        .callsFake(async () => json({ ...mask, permission_revision: 'p2' }));
      profileRead.rejects(new TypeError('Network unavailable'));
      await loadNavigation();
      await clock.tickAsync(5000);
      expect(first.cache.disposed).to.be.true;
      expect(currentConsoleSession() === null).to.be.true;
      expect(el.shadowRoot!.querySelector('permission-denied')).to.exist;
    });

    it('cancels the scheduled read on sign-out', async () => {
      profileRead.rejects(new TypeError('Network unavailable'));
      await refresh();
      localStorage.removeItem('accessToken');
      window.dispatchEvent(new Event('auth-change'));
      await clock.tickAsync(5000);
      expect(profileRead.callCount).to.equal(1);
      expect(currentConsoleSession() === null).to.be.true;
      expect(el.firstElementChild).to.be.null;
    });

    for (const boundary of ['revocation', 'disconnect', 'sign-out', 'switch']) {
      it(`ignores an in-flight retry after ${boundary}`, async () => {
        let finish!: (response: Response) => void;
        const pending = new Promise<Response>((resolve) => (finish = resolve));
        profileRead.onFirstCall().resolves(new Response(null, { status: 502 }));
        profileRead.onSecondCall().returns(pending);
        await refresh();
        await clock.tickAsync(1000);
        expect(profileRead.callCount).to.equal(2);

        const late = getUserProfile();
        if (boundary === 'revocation') await setConsoleFramesAvailable(false);
        else if (boundary === 'disconnect') el.remove();
        else {
          if (boundary === 'sign-out') localStorage.removeItem('accessToken');
          else
            profileRead.callsFake(async () =>
              json({
                ...profile,
                id: 'member-2',
                account_id: 'account-2',
                permissions: [],
              })
            );
          window.dispatchEvent(new Event('auth-change'));
        }
        if (boundary === 'switch') await getUserProfile();
        await clock.tickAsync(0);
        finish(json(profile));
        await late;
        await clock.tickAsync(0);
        if (boundary === 'switch') {
          expect(currentConsoleSession()?.cache.scope.account).to.equal(
            'account-2'
          );
          expect(currentConsoleSession()?.permissions).to.eql([]);
        } else {
          expect(currentConsoleSession() === null).to.be.true;
        }
      });
    }
  });

  it('drops the old cache and forbidden destinations on a permission recheck', async () => {
    choice = true;
    const el = await mount();
    const first = currentConsoleSession()!;
    fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).callsFake(async () =>
      json({
        id: 'member-1',
        account_id: 'account-1',
        permissions: ['view_agents'],
      })
    );
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    await waitUntil(() => first.cache.disposed);
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('permission-denied')).to.exist;
    expect(el.shadowRoot!.querySelector('console-header')!.inboxScope).to.equal(
      ''
    );
    expect(currentConsoleSession()?.waiting).to.be.undefined;
    expect(currentConsoleSession()?.permissions).to.deep.equal(['view_agents']);
  });

  it('clears the active identity on sign-out without pinning a Sessions URL', async () => {
    choice = true;
    history.replaceState({}, '', '/console/sessions');
    const el = await mount();
    const first = currentConsoleSession()!;
    localStorage.removeItem('accessToken');
    window.dispatchEvent(new CustomEvent('auth-change'));
    await el.updateComplete;
    expect(first.cache.disposed).to.be.true;
    expect(el.shadowRoot!.querySelector('console-header')).to.be.null;
    expect(el.firstElementChild).to.be.null;
    expect(location.search).to.equal('');
  });

  it('keeps the new frame and its cache through a token refresh', async () => {
    choice = true;
    const el = await mount();
    await waitUntil(() => currentConsoleSession()?.enabled, 'session');
    const session = currentConsoleSession()!;
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    await el.updateComplete;
    expect(session.cache.disposed).to.equal(false);
    expect(currentConsoleSession()?.cache).to.equal(session.cache);
    expect(isNewConsole()).to.equal(true);
    expect(el.shadowRoot!.querySelector('console-navigation')).to.exist;
  });

  it('cross-fades a newly routed page only in the new frame', async () => {
    choice = true;
    const el = await mount();
    const page = document.createElement('div');
    const animate = sinon.spy(page, 'animate');
    el.replaceChildren(page);
    window.history.replaceState({}, '', '/console/agents');
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    expect(animate.called).to.equal(!reduced);
    await setNewConsole(false);
    animate.resetHistory();
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    expect(animate.called).to.equal(false);
  });

  it('warms the Flows list on navigation-link intent in the new frame', async () => {
    choice = true;
    revealed = ['flows'];
    const el = await mount();
    await waitUntil(() => currentConsoleSession()?.enabled, 'session');
    const navigation = nav(el);
    await navigation.updateComplete;
    const link = navigation.shadowRoot!.querySelector<HTMLElement>(
      'aside.static a[href="/console/flows"]'
    );
    expect(link, 'Flows link').to.exist;
    link!.dispatchEvent(new Event('pointerenter'));
    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) =>
            String(call.args[0]).includes('/api/v1/flows/summary?skip=0')
          ),
      'first page warmed'
    );
  });

  it('shows the account name in the new top bar with a single membership', async () => {
    choice = true;
    const el = await mount();
    await waitUntil(
      () =>
        el
          .shadowRoot!.querySelector('[data-testid="frame-account"]')
          ?.textContent?.includes('Example Org'),
      'account name'
    );
    await setNewConsole(false);
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="frame-account"]')
    ).to.equal(null);
  });
});
