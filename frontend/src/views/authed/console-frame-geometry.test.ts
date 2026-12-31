import { quiet } from '../../utils/when-quiet';
import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys, setViewport } from '@web/test-runner-commands';

import {
  currentUserProfile,
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
  onApiCachesInvalidated,
} from '../../api';
import { CI_ACTIONS } from '../../ci-administration-api';
import { router, LOCATION_CHANGED } from '../../router';
import { SessionCostAccess } from '../../controllers/session-cost-access';
import { memberToken, renewMember } from '../../test-helpers/member-token';
import { readAgentAccess } from './agent-spend';
import type { ConsoleFindDialog } from '../../components/console-launchers';
import {
  navOwner,
  navigationFoot,
  navigationTree,
  type NavAccess,
} from '../../components/console-navigation';
import {
  getConsolePreferences,
  isNewConsole,
  loadConsolePreferences,
  loadNavigation,
  prepareConsoleFrame,
  setConsoleFramesAvailable,
  setNewConsole,
  CONSOLE_FRAME_HINT_KEY,
  CONSOLE_BADGE_HINT_KEY,
  CONSOLE_NAVIGATION_HINT_KEY,
} from '../../utils/console-preferences';
import './console-shell';
import { newFrameOffset, type ConsoleShell } from './console-shell';
import {
  inboxBreakdown,
  pendingDecision,
  refreshInboxCount,
  refreshInboxPolicies,
} from '../../console-inbox-item';
import { policyPreview } from '../../console-inbox-policy';
import {
  consoleSessionReady,
  currentConsoleSession,
  matchesConsoleReader,
  setConsoleSession,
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
let hidden: string[] = [];
let showEverything = false;
let scope = 'synthetic-scope';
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
  hidden = [];
  showEverything = false;
  scope = 'synthetic-scope';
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
      for (const [id, hide] of Object.entries(patch.hidden ?? {}))
        hidden = hide
          ? [...new Set([...hidden, id])].sort()
          : hidden.filter((entry) => entry !== id);
      revision++;
    }
    return json({
      scope,
      revision: String(revision),
      impersonating: false,
      new_console: choice,
      revealed,
      hidden,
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
      scope,
      permission_revision: scope === 'synthetic-scope' ? 'p1' : 'p2',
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

/** Pages that load on demand can need longer than the default second. */
const SLOW = 5000;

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
      ['/console', '/console/map', 'home'],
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
  const policyPage = '/api/v1/policies/proposals?offset=0&decidable=true';

  beforeEach(async () => {
    quiet.ms = 0;
    // Each test is the first visit of this browser.
    localStorage.removeItem(CONSOLE_FRAME_HINT_KEY);
    localStorage.removeItem(CONSOLE_NAVIGATION_HINT_KEY);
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
          (url === policyPage && (init?.method ?? 'GET') === 'GET') ||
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
    quiet.ms = 2_500;
    localStorage.removeItem(CONSOLE_FRAME_HINT_KEY);
    localStorage.removeItem(CONSOLE_NAVIGATION_HINT_KEY);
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

  /** The bar at the bottom holds the only Menu of a phone. */
  function openMenu(el: ConsoleShell): void {
    el.shadowRoot!.querySelector('console-bottom-bar')!
      .shadowRoot!.querySelector<HTMLButtonElement>('[aria-label="Menu"]')!
      .click();
  }

  function nav(el: ConsoleShell) {
    return el.shadowRoot!.querySelector('console-navigation')!;
  }

  /**
   * Switch to Classic once the sidebar has saved what this visit revealed.
   *
   * That save runs in the background and moves the revision. A switch that was
   * asked for before it lands is refused on purpose ("Confirm the current
   * view"), which on a slow machine is every switch right after a page change.
   */
  async function openClassic(el: ConsoleShell): Promise<void> {
    await el.updateComplete;
    const sidebar = nav(el);
    if (sidebar) {
      await sidebar.updateComplete;
      await waitUntil(
        () =>
          sidebar['_loadFailed'] ||
          (sidebar['_ready'] &&
            !sidebar['_saving'] &&
            (sidebar['_saveFailed'] || !sidebar['_sidebar'].additions.length)),
        'sidebar saved'
      );
    }
    await setNewConsole(false);
  }

  it('keeps the console and an unsaved flow when the person stays with it', async () => {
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
    // The page asked whether to give up the edits, and the answer was no.
    const asked = sinon.stub(router, 'mayRebuild').resolves(false);
    for (const enabled of [true, true]) {
      expect(await setNewConsole(enabled)).to.equal(false);
      expect(isNewConsole()).to.equal(false);
      await el.updateComplete;
      await form.updateComplete;
      expect(form.isConnected).to.equal(true);
      expect(form.flow.name).to.equal('Draft');
      expect(form.flow.prompt_template).to.equal('Review changes');
      expect(location.search + location.hash).to.equal(
        '?preset_id=preset#draft'
      );
    }
    expect(asked.callCount).to.equal(2);
    asked.restore();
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
    await openClassic(el);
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
    ).to.deep.equal(['Rules', 'Sensitive data', 'Policy file']);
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
      '/console/rules/tools-seen'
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
      '/console/inbox/approval-routes'
    );
    expect(nav(el).owner).to.equal('inbox');
    await openClassic(el);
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

  it('loads the authorized name and one mask only on switching to the new frame', async () => {
    const el = await mount();
    const child = el.firstElementChild;
    const count = (path: string): number =>
      fetchStub.getCalls().filter((call) => String(call.args[0]).endsWith(path))
        .length;
    expect(count('/account/details')).to.equal(0);
    expect(count('/console/navigation')).to.equal(0);
    await setNewConsole(true);
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('.frame-account')
        ?.textContent?.includes('Example Org')
    );
    await nav(el).updateComplete;
    expect(el.firstElementChild).to.equal(child);
    expect(count('/account/details')).to.equal(1);
    expect(count('/console/navigation')).to.equal(1);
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

  describe('hiding the navigation', () => {
    const KEY = 'preloop.console.navigation';
    const toggle = (el: ConsoleShell) =>
      el.shadowRoot!.querySelector<HTMLButtonElement>('.frame-nav-toggle')!;
    const side = (el: ConsoleShell) =>
      nav(el).shadowRoot!.querySelector<HTMLElement>('aside.static')!;
    const main = (el: ConsoleShell) =>
      el.shadowRoot!.querySelector<HTMLElement>('.main-view')!;
    /** Where the page starts, from the shell's own left edge. */
    const start = (el: ConsoleShell) =>
      main(el).getBoundingClientRect().left - el.getBoundingClientRect().left;
    /**
     * The button and the account name, measured from the main view. The name
     * arrives after the frame. Until then its box is only as high as the icon,
     * so its top is about 1 px lower, though nothing visible moves.
     */
    const spot = async (el: ConsoleShell) => {
      await waitUntil(
        () =>
          el
            .shadowRoot!.querySelector('[slot=account-switcher]')
            ?.textContent?.trim(),
        'account name'
      );
      const from = main(el).getBoundingClientRect();
      return [
        toggle(el),
        el.shadowRoot!.querySelector('[slot=account-switcher]')!,
      ].map((node) => {
        const { left, top, width } = node.getBoundingClientRect();
        return [left - from.left, top - from.top, width];
      });
    };
    /** Compared as a boolean: a failed comparison would print the page. */
    const focused = (el: ConsoleShell, node: Element) =>
      el.shadowRoot!.activeElement === node;
    beforeEach(() => {
      localStorage.removeItem(KEY);
      choice = true;
    });
    afterEach(() => localStorage.removeItem(KEY));

    for (const [width, full] of [
      [1440, 232],
      [1024, 64],
    ] as const) {
      it(`gives the page the whole ${width} px and remembers it`, async () => {
        await setViewport({ width, height: 800 });
        let el = await mount();
        const button = toggle(el);
        const place = await spot(el);
        // The bar's first item. Its lines start 3 px inside the icon, so they
        // start on the 24 px inset of the bar.
        expect(button.assignedSlot!.name).to.equal('nav-toggle');
        const icon = button.querySelector('sl-icon')!.getBoundingClientRect();
        expect(icon.left - main(el).getBoundingClientRect().left).to.equal(21);
        expect(icon.top + icon.height / 2).to.equal(
          el.getBoundingClientRect().top + 28
        );
        expect(button.getAttribute('aria-expanded')).to.equal('true');
        expect(button.getAttribute('aria-label')).to.equal('Hide navigation');
        expect(nav(el).id).to.equal(button.getAttribute('aria-controls'));
        expect(start(el)).to.equal(full);

        button.focus();
        await sendKeys({ press: 'Enter' });
        await waitUntil(() => start(el) === 0);
        expect(side(el).getBoundingClientRect().width).to.equal(0);
        expect(main(el).getBoundingClientRect().width).to.equal(
          el.getBoundingClientRect().width
        );
        expect(el.style.getPropertyValue('--console-main-offset')).to.equal(
          '0px'
        );
        expect(button.getAttribute('aria-expanded')).to.equal('false');
        expect(button.getAttribute('aria-label')).to.equal('Show navigation');
        expect(await spot(el)).to.deep.equal(place);

        // Another visit, with the navigation still hidden.
        el.remove();
        el = await mount();
        expect(start(el)).to.equal(0);
        expect(await spot(el)).to.deep.equal(place);
        toggle(el).click();
        await waitUntil(() => start(el) === full);
        expect(localStorage.getItem(KEY)).to.equal('shown');
      });
    }

    for (const width of [1440, 1920]) {
      it(`keeps the page at its width and centred at ${width} px`, async () => {
        await setViewport({ width, height: 900 });
        const el = await mount();
        // Real views import the console styles, which declare the token again.
        await import('./agents-view');
        el.replaceChildren(document.createElement('agents-view'));
        const page = () => {
          const area = main(el).getBoundingClientRect();
          const box = el.firstElementChild!.getBoundingClientRect();
          return {
            width: box.width,
            off: box.left - area.left - (area.right - box.right),
          };
        };
        const room = () => main(el).getBoundingClientRect().width - 64;
        expect(page()).to.eql({ width: Math.min(1280, room()), off: 0 });
        toggle(el).click();
        await waitUntil(() => start(el) === 0);
        expect(page()).to.eql({ width: 1280, off: 0 });
      });
    }

    it('starts the logo with the icons and headings, on the middle of the bar', async () => {
      await setViewport({ width: 1440, height: 800 });
      const el = await mount();
      const find = (selector: string) =>
        side(el).querySelector<HTMLElement>(selector)!;
      await waitUntil(() => side(el).querySelector('.nav-label'));
      const from = side(el).getBoundingClientRect().left;
      const logo = find('.logo logo-component').getBoundingClientRect();
      const heading = find('.nav-label');
      // The drawing starts 1 px inside the file, and 1 px low.
      expect(logo.left - from + 1).to.equal(20);
      expect(
        find('a.nav-item sl-icon').getBoundingClientRect().left - from
      ).to.equal(20);
      expect(
        heading.getBoundingClientRect().left -
          from +
          parseFloat(getComputedStyle(heading).paddingLeft)
      ).to.equal(20);
      const button = toggle(el).getBoundingClientRect();
      expect(logo.top + logo.height / 2 + 1).to.equal(
        button.top + button.height / 2
      );
    });

    it('is hidden from the first paint on, without a transition', async () => {
      await setViewport({ width: 1440, height: 800 });
      localStorage.setItem(KEY, 'hidden');
      const widths: number[] = [];
      let watching = true;
      const watch = () => {
        const shell = document.querySelector('console-shell');
        const aside = shell && nav(shell)?.shadowRoot?.querySelector('.static');
        if (aside) widths.push(aside.getBoundingClientRect().width);
        if (watching) requestAnimationFrame(watch);
      };
      watch();
      const el = await mount();
      await waitUntil(() => widths.length > 2);
      watching = false;
      expect([...new Set(widths)]).to.deep.equal([0]);
      expect(getComputedStyle(side(el)).transitionDuration).to.equal('0s');
      expect(el.style.getPropertyValue('--console-main-offset')).to.equal(
        '0px'
      );
    });

    it('never leaves focus or a tab stop in the hidden part', async () => {
      await setViewport({ width: 1440, height: 800 });
      const el = await mount();
      await waitUntil(() => side(el).querySelector('a.nav-item'));
      side(el).querySelector<HTMLElement>('a.nav-item')!.focus();
      expect(focused(el, nav(el))).to.equal(true);
      // Safari does not focus a button it clicks; neither does click().
      toggle(el).click();
      await el.updateComplete;
      await nav(el).updateComplete;
      expect(focused(el, toggle(el))).to.equal(true);
      expect(side(el).inert).to.equal(true);
      await sendKeys({ press: 'Shift+Tab' });
      expect(focused(el, nav(el))).to.equal(false);
      toggle(el).click();
      await el.updateComplete;
      await nav(el).updateComplete;
      expect(side(el).inert).to.equal(false);
      toggle(el).focus();
      await sendKeys({ press: 'Shift+Tab' });
      expect(focused(el, nav(el))).to.equal(true);
    });

    it('shows the Inbox count on the button while it is hidden', async () => {
      await setViewport({ width: 1440, height: 800 });
      localStorage.setItem(KEY, 'hidden');
      fetchStub
        .withArgs(sinon.match(/\/console\/inbox\/count$/))
        .callsFake(async () =>
          json({ scope: 'synthetic-scope', waiting: 1251, count: 1251 })
        );
      const el = await mount();
      await waitUntil(() => nav(el).waiting === 1251);
      await el.updateComplete;
      expect(toggle(el).getAttribute('aria-label')).to.equal(
        'Show navigation, 1251 waiting in Inbox'
      );
      expect(toggle(el).textContent!.trim()).to.equal('99+');
      const count = toggle(el).querySelector('.count')!.getBoundingClientRect();
      const account = el
        .shadowRoot!.querySelector('[data-testid=frame-account] sl-icon')!
        .getBoundingClientRect();
      expect(count.right).to.be.below(account.left);
      const place = await spot(el);
      toggle(el).click();
      await el.updateComplete;
      expect(toggle(el).getAttribute('aria-label')).to.equal('Hide navigation');
      expect(toggle(el).textContent!.trim()).to.equal('');
      await waitUntil(() => start(el) === 232);
      expect(await spot(el)).to.deep.equal(place);
    });

    it('leaves the phone and Classic as they are', async () => {
      localStorage.setItem(KEY, 'hidden');
      await setViewport({ width: 390, height: 844 });
      const el = await mount();
      expect(getComputedStyle(toggle(el)).display).to.equal('none');
      openMenu(el);
      await waitUntil(() => nav(el).shadowRoot!.querySelector('aside.vnav'));
      expect(
        nav(el).shadowRoot!.querySelector<HTMLElement>('aside.vnav')!.inert
      ).to.equal(false);
      await setViewport({ width: 1440, height: 800 });
      await openClassic(el);
      await el.updateComplete;
      expect(!!toggle(el)).to.equal(false);
      await waitUntil(
        () =>
          el.shadowRoot!.querySelector('.sidebar')!.getBoundingClientRect()
            .width === 250
      );
    });
  });

  it('reserves the rail badge before the count arrives', async () => {
    await setViewport({ width: 820, height: 900 });
    choice = true;
    const navigation = nav(await mount());
    await navigation.updateComplete;
    const icon = () =>
      navigation
        .shadowRoot!.querySelector('.static [data-entry="inbox"] sl-icon')!
        .getBoundingClientRect();
    navigation.waiting = 0;
    await navigation.updateComplete;
    const before = icon();
    navigation.waiting = 2751;
    await navigation.updateComplete;
    expect([icon().left, icon().top]).to.deep.equal([before.left, before.top]);
  });

  it('keeps the phone Inbox label in place when the count arrives', async () => {
    await setViewport({ width: 390, height: 844 });
    const bar = await fixture<HTMLElementTagNameMap['console-bottom-bar']>(
      html`<console-bottom-bar></console-bottom-bar>`
    );
    const label = bar.shadowRoot!.querySelector(
      'a[href="/console/inbox"] > span'
    )!;
    const left = label.getBoundingClientRect().left;
    bar.waiting = 2751;
    await bar.updateComplete;
    expect(label.getBoundingClientRect().left).to.equal(left);
    const count = bar.shadowRoot!.querySelector('.navcount')!;
    bar.waiting = 12500;
    bar.partial = true;
    await bar.updateComplete;
    expect(count.textContent).to.equal('12500+');
    expect(label.closest('a')!.getAttribute('aria-label')).to.equal(
      'Inbox, at least 12500 waiting'
    );
    expect(count.scrollWidth).to.be.at.most(count.clientWidth);
    expect(count.getBoundingClientRect().right).to.be.at.most(
      label.closest('a')!.getBoundingClientRect().right
    );
  });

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
    navigation.outcomes = ['review', 'approve'];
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
    await openClassic(el);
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
    await save;
    await el.updateComplete;
    expect(nav(el)).to.exist;
    release(json({ id: 'account-1', organization_name: 'Selected account' }));
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('.frame-account')
        ?.textContent?.includes('Selected account')
    );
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
      await waitUntil(
        () =>
          el
            .shadowRoot!.querySelector('.frame-account')
            ?.textContent?.trim() === 'Example Org'
      );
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

  it('starts the unified badge on an unrelated page without approval access', async () => {
    choice = true;
    await setViewport({ width: 820, height: 900 });
    window.history.replaceState({}, '', '/console/flows');
    fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
      json({
        id: 'member-1',
        account_id: 'account-1',
        permissions: ['view_flows'],
      })
    );
    fetchStub
      .withArgs(sinon.match(/\/approval-requests/))
      .callsFake(async () => new Response('{}', { status: 403 }));
    const read = fetchStub
      .withArgs('/api/v1/console/inbox/count')
      .callsFake(async () =>
        json({
          waiting: 1200,
          mine: 0,
          decided: 0,
          partial: true,
          by_kind: { failures: 1200 },
        })
      );
    const el = await mount();
    const badge = () =>
      nav(el).shadowRoot!.querySelector<HTMLElement>('.badge');
    await waitUntil(() => badge()?.textContent?.trim() === '1200+');
    expect(read.called).to.be.true;
    expect(badge()!.getAttribute('aria-label')).to.equal(
      'At least 1200 waiting'
    );
    expect(badge()!.scrollWidth).to.be.at.most(badge()!.clientWidth);
    const icon = badge()!.parentElement!.querySelector('sl-icon')!;
    expect(icon.getBoundingClientRect().bottom).to.be.at.most(
      badge()!.getBoundingClientRect().top
    );
    const bottom = el.shadowRoot!.querySelector('console-bottom-bar')!;
    expect(bottom.shadowRoot!.querySelector('.navcount')?.textContent).to.equal(
      '1200+'
    );
    currentConsoleSession()!.cache.dispose();
    await el.updateComplete;
    await nav(el).updateComplete;
    expect(badge()).not.to.exist;
  });

  /** What a reload keeps is only what the browser stored. */
  const reloadPage = async (el: Element): Promise<void> => {
    const kept = localStorage.getItem(CONSOLE_BADGE_HINT_KEY)!;
    expect(kept).to.contain('"waiting":5');
    el.remove();
    setConsoleSession(null);
    invalidateApiCaches();
    localStorage.setItem(CONSOLE_BADGE_HINT_KEY, kept);
  };

  it('shows the last known badge until the count arrives, never 0', async () => {
    choice = true;
    window.history.replaceState({}, '', '/console/flows');
    const held = Promise.withResolvers<Response>();
    const count = fetchStub.withArgs('/api/v1/console/inbox/count');
    count.callsFake(async () =>
      json({ waiting: 5, mine: 0, decided: 0, by_kind: {} })
    );
    let el = await mount();
    const badge = () =>
      nav(el).shadowRoot!.querySelector('.badge')?.textContent?.trim();
    await waitUntil(() => badge() === '5');
    await reloadPage(el);
    count.callsFake(() => held.promise);
    el = await mount();
    await waitUntil(() => badge() === '5', 'last known number');
    held.resolve(json({ waiting: 3, mine: 0, decided: 0, by_kind: {} }));
    await waitUntil(() => badge() === '3', 'live number');
  });

  it('drops the last known badge when the count fails', async () => {
    choice = true;
    window.history.replaceState({}, '', '/console/flows');
    const count = fetchStub.withArgs('/api/v1/console/inbox/count');
    count.callsFake(async () =>
      json({ waiting: 5, mine: 0, decided: 0, by_kind: {} })
    );
    let el = await mount();
    const badge = () =>
      nav(el).shadowRoot!.querySelector('.badge')?.textContent?.trim();
    await waitUntil(() => badge() === '5');
    await reloadPage(el);
    count.callsFake(async () => json({}, 500));
    el = await mount();
    await waitUntil(() => badge() === undefined, 'old number gone', {
      timeout: 4_000,
    });
  });

  it('never draws Classic or an account label from a superseded identity', async () => {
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
    await waitUntil(() => nav(el));
    expect(Boolean(el.shadowRoot!.querySelector('#console-nav'))).to.be.false;
    expect(
      el.shadowRoot!.querySelector('.frame-account')?.textContent?.trim()
    ).to.equal('');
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

  it('mounts the multi-account trigger with its resolved label without moving Find', async () => {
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
    const find = () => el.shadowRoot!.querySelector('console-find-dialog');
    await waitUntil(find);
    expect(Boolean(el.shadowRoot!.querySelector('account-switcher'))).to.be
      .false;
    const before = find()!.getBoundingClientRect().left;
    resolve(
      json([{ account_id: 'account-1', account_name: 'Selected account' }])
    );
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('account-switcher')
        ?.shadowRoot?.querySelector('.trigger-name')
    );
    expect(find()!.getBoundingClientRect().left).to.equal(before);
    const trigger = el
      .shadowRoot!.querySelector('account-switcher')!
      .shadowRoot!.querySelector('[data-testid="account-trigger"]')!;
    expect(trigger.getBoundingClientRect().width).to.be.at.most(240);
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
      .callsFake(async () =>
        json({ scope: 'synthetic-scope', waiting: 1250, count: 1249 })
      );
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
    expect(currentConsoleSession()?.waiting).to.equal(1249);
  });

  it('keeps the review summary in step with scoped advisories and retry', async () => {
    choice = true;
    let waiting = 8;
    fetchStub
      .withArgs(sinon.match(/inbox\/count$/))
      .callsFake(async () =>
        json({ scope: 'synthetic-scope', waiting, count: 0 })
      );
    fetchStub
      .withArgs(sinon.match(/approval-requests\?/))
      .onFirstCall()
      .resolves(new Response('{}', { status: 503 }))
      .onSecondCall()
      .resolves(json([]));
    const el = await mount();
    const cache = currentConsoleSession()!.cache;
    const header = el.shadowRoot!.querySelector('console-header')!.shadowRoot!;
    const summary = (): string =>
      header.querySelector('sl-dialog .no-items')?.textContent?.trim() ?? '';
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
    expect(policyPreview(cache)).to.eql({ count: 0, partial: false });
    expect(
      header.querySelector('sl-dialog a[slot=footer]')?.getAttribute('href')
    ).to.equal('/console/inbox');
    expect(inboxBreakdown(cache)).to.eql({ decisions: 0, others: 8 });
    const restore = pendingDecision();
    expect(inboxBreakdown(cache)).to.be.undefined;
    restore(true);
    waiting = 1;
    await refreshInboxCount();
    await waitUntil(() => summary().includes('1 other item waiting.'));
    waiting = 0;
    await refreshInboxCount();
    await waitUntil(() => summary() === 'No approvals to decide.');
  });

  it('never counts decisions beyond the preview limit as other items', async () => {
    choice = true;
    fetchStub
      .withArgs(sinon.match(/inbox\/count$/))
      .callsFake(async () =>
        json({ scope: 'synthetic-scope', waiting: 13, count: 12 })
      );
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

  it('counts a policy-only review separately and drops it on refusal', async () => {
    choice = true;
    let release!: () => void;
    const pending = new Promise<void>((resolve) => (release = resolve));
    fetchStub.withArgs('/api/v1/console/inbox/count').callsFake(async () => {
      await pending;
      return json({ scope, waiting: 0, count: 0 });
    });
    const proposals = fetchStub.withArgs(policyPage);
    proposals.callsFake(async () =>
      json([
        {
          id: 'change-1',
          kind: 'policy_change',
          status: 'pending',
          expires_at: new Date(Date.now() + 60_000).toISOString(),
        },
      ])
    );
    const el = await mount();
    const session = currentConsoleSession()!;
    // The shell can republish the same cache before the header gets its count.
    setConsoleSession({ ...session });
    release();
    const header = el.shadowRoot!.querySelector('console-header')!.shadowRoot!;
    const summary = (): string | undefined =>
      header.querySelector('sl-dialog .no-items')?.textContent?.trim();
    header.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
    await waitUntil(() => summary() === '1 rule review waiting.');
    expect(nav(el).waiting).to.equal(1);
    expect(currentConsoleSession()?.cache).to.equal(session.cache);
    expect(currentConsoleSession()?.waiting).to.equal(0);
    expect(inboxBreakdown(session.cache)).to.eql({ decisions: 0, others: 0 });
    expect(header.querySelector('sl-dialog .approval-item')).to.be.null;

    proposals.callsFake(async () => new Response(null, { status: 403 }));
    await refreshInboxPolicies(session.cache);
    await waitUntil(() => summary() === 'No approvals to decide.');
    expect(policyPreview(session.cache)).to.be.undefined;
    expect(nav(el).waiting).to.equal(0);
  });

  it('warns about malformed and failed policy reads alongside routed work', async () => {
    choice = true;
    fetchStub
      .withArgs('/api/v1/console/inbox/count')
      .callsFake(async () => json({ scope, waiting: 1, count: 0 }));
    const proposals = fetchStub.withArgs(policyPage);
    proposals.callsFake(async () => json({}));
    const el = await mount();
    const cache = currentConsoleSession()!.cache;
    const header = el.shadowRoot!.querySelector('console-header')!.shadowRoot!;
    header.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
    const summary = (): string | undefined =>
      header.querySelector('sl-dialog .no-items')?.textContent?.trim();
    const warning = '1 other item waiting. Could not check rule reviews.';
    await waitUntil(() => summary() === warning);
    expect(nav(el).partial).to.be.true;

    proposals.callsFake(async () => json([]));
    await refreshInboxPolicies(cache);
    await waitUntil(
      () => summary() === 'No approvals to decide. 1 other item waiting.'
    );
    expect(nav(el).partial).to.be.false;

    proposals.callsFake(async () => new Response(null, { status: 503 }));
    await refreshInboxPolicies(cache);
    await waitUntil(() => summary() === warning);
    expect(nav(el).partial).to.be.true;
    expect(inboxBreakdown(cache)).to.eql({ decisions: 0, others: 1 });
  });

  it('omits a split for partial, expired and inconsistent Inbox counts', async () => {
    choice = true;
    const counts = fetchStub.withArgs(sinon.match(/inbox\/count$/));
    let extra: object = { partial: true };
    counts.callsFake(async () =>
      json({ scope: 'synthetic-scope', waiting: 4, count: 2, ...extra })
    );
    const el = await mount();
    await waitUntil(() => nav(el).waiting === 4);
    const cache = currentConsoleSession()!.cache;
    expect(inboxBreakdown(cache)).to.be.undefined;
    for (extra of [
      // Older replies can lack the scope or decision subtotal.
      { scope: undefined },
      { count: undefined },
      { count: 5 },
      { count: -1 },
      { next_expiry: '2000-01-01T00:00:00Z' },
    ]) {
      await refreshInboxCount();
      expect(inboxBreakdown(cache)).to.be.undefined;
    }
    extra = {};
    await refreshInboxCount();
    expect(inboxBreakdown(cache)).to.eql({ decisions: 2, others: 2 });
    await openClassic(el);
    expect(inboxBreakdown(cache)).to.be.undefined;
  });

  it('loads Add in parallel and waits for navigation before showing permitted forms', async () => {
    choice = true;
    window.history.replaceState({}, '', '/console/flows');
    fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).callsFake(async () =>
      json({
        id: 'member-1',
        account_id: 'account-1',
        permissions: ['view_flows', 'create_flows', 'create_ai_models'],
      })
    );
    const catalogue = fetchStub.withArgs('/api/v1/actions');
    catalogue.callsFake(async () =>
      json({
        version: 2,
        visibility_revision: 'v1',
        actions: [
          {
            id: 'flow.create',
            title: 'New flow',
            aliases: [],
            phrases: [],
            addable: true,
          },
          {
            id: 'model.add',
            title: 'Add a model',
            aliases: ['model.create'],
            phrases: [],
            addable: true,
          },
        ],
      })
    );
    let release!: (r: Response) => void;
    fetchStub
      .withArgs(sinon.match(/console\/navigation$/))
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    const el = await mount();
    const add = el.shadowRoot!.querySelector('console-add-menu')!;
    await add.updateComplete;
    const trigger =
      add.shadowRoot!.querySelector<HTMLButtonElement>('button.add')!;
    expect(catalogue.callCount).to.equal(1);
    expect(trigger.disabled).to.be.true;
    expect(trigger.getAttribute('aria-busy')).to.equal('true');
    trigger.click();
    expect(add.actions).to.be.empty;
    expect(add.shadowRoot!.querySelectorAll('[role=menu]')).to.have.length(0);
    const left = trigger.getBoundingClientRect().left;
    release(consoleApi('/api/v1/console/navigation')!);
    await waitUntil(() => nav(el).shadowRoot!.querySelector('.foot a'));
    await waitUntil(() => !trigger.disabled);
    expect(add.actions.map((action) => action.id)).to.eql(['flow.create']);
    expect(catalogue.callCount).to.equal(1);
    expect(trigger.getBoundingClientRect().left).to.equal(left);
  });

  it('withdraws pending Add when the navigation read fails', async () => {
    choice = true;
    const catalogue = fetchStub.withArgs('/api/v1/actions');
    catalogue.callsFake(async () =>
      json({
        version: 2,
        visibility_revision: 'v1',
        actions: [
          {
            id: 'flow.create',
            title: 'New flow',
            aliases: [],
            phrases: [],
            addable: true,
          },
        ],
      })
    );
    let release!: (r: Response) => void;
    fetchStub
      .withArgs(sinon.match(/console\/navigation$/))
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    const el = await mount();
    const add = el.shadowRoot!.querySelector('console-add-menu')!;
    await waitUntil(() => add.pending);
    release(new Response(null, { status: 503 }));
    await waitUntil(() => !add.pending);
    expect(add.actions).to.be.empty;
    expect(add.shadowRoot!.querySelectorAll('button.add')).to.have.length(0);
    expect(el.shadowRoot!.querySelector('console-find-dialog')!.actions).to.be
      .empty;
  });

  it('offers one Menu on a phone, in the bar at the bottom', async () => {
    await setViewport({ width: 390, height: 844 });
    choice = true;
    const el = await mount();
    const roots = [
      el.shadowRoot!,
      el.shadowRoot!.querySelector('console-header')!.shadowRoot!,
      el.shadowRoot!.querySelector('console-bottom-bar')!.shadowRoot!,
    ];
    const menus = roots.flatMap((r) =>
      [...r.querySelectorAll<HTMLElement>('button[aria-label="Menu"]')].filter(
        (b) => b.checkVisibility()
      )
    );
    expect(menus).to.have.length(1);
    menus[0].click();
    await waitUntil(() => nav(el).shadowRoot!.querySelector('aside.vnav'));
  });

  it('keeps Emergency stop in view beside an open Settings group', async () => {
    await setViewport({ width: 390, height: 480 });
    choice = true;
    showEverything = true;
    const el = await mount();
    openMenu(el);
    const root = nav(el).shadowRoot!;
    const inMenu = (selector: string) =>
      root.querySelector<HTMLElement>('aside.vnav ' + selector)!;
    await waitUntil(() => inMenu('[aria-label="More Settings pages"]'));
    inMenu('[aria-label="More Settings pages"]').click();
    await waitUntil(() => inMenu('#vnav-group-settings'));
    await waitUntil(
      () =>
        inMenu('.foot-list').scrollHeight > inMenu('.foot-list').clientHeight,
      'the open group needs scrolling'
    );
    const stop = inMenu('[data-entry="emergency"]');
    const box = stop.getBoundingClientRect();
    // Under the scrolling part, not inside it: no scroll can move it.
    expect(stop.closest('.foot-list')).to.equal(null);
    expect(box.top).to.be.at.least(
      inMenu('.foot-list').getBoundingClientRect().bottom - 1
    );
    expect(box.bottom).to.be.at.most(480);
  });

  it('keeps the account row at full height in a crowded phone drawer', async () => {
    await setViewport({ width: 390, height: 844 });
    choice = true;
    showEverything = true;
    const el = await mount();
    openMenu(el);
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
      .callsFake(async () =>
        json({ scope: 'synthetic-scope', waiting: 1, count: 0 })
      );
    const el = await mount();
    await waitUntil(() => currentConsoleSession()?.waiting === 0);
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
      .callsFake(async () =>
        json({ scope: 'synthetic-scope', waiting: 1251, count: 1251 })
      );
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
      .callsFake(async () =>
        json({ scope: 'synthetic-scope', waiting: 3, count: 3 })
      );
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

  it('moves an entry to More, keeps it there on reload and a visit, and pins it back', async () => {
    await setViewport({ width: 1440, height: 900 });
    choice = true;
    revealed = ['flows', 'reports'];
    window.history.replaceState({}, '', '/console');
    let el = await mount();
    let navigation = nav(el);
    const shownIds = () =>
      [
        ...navigation.shadowRoot!.querySelectorAll(
          'aside.static .navmain [data-entry]'
        ),
      ].map((item) => item.getAttribute('data-entry'));
    await waitUntil(() => shownIds().includes('reports'), 'reports shown');
    const more = () =>
      navigation.shadowRoot!.querySelector<HTMLElement>('aside.static .more')!;
    more().click();
    await waitUntil(
      () =>
        navigation
          .shadowRoot!.querySelector('navigation-more')
          ?.shadowRoot?.querySelector('.edit-sidebar'),
      'Edit sidebar'
    );
    const menu = () =>
      navigation.shadowRoot!.querySelector('navigation-more')!.shadowRoot!;
    menu().querySelector<HTMLButtonElement>('.edit-sidebar')!.click();
    await waitUntil(() =>
      menu().querySelector('[aria-label="Move Reports to More"]')
    );
    menu()
      .querySelector<HTMLButtonElement>('[aria-label="Move Reports to More"]')!
      .click();
    await waitUntil(() => hidden.includes('reports'), 'stored');
    await waitUntil(() => !shownIds().includes('reports'), 'moved');
    // A reload keeps it under More.
    el.remove();
    await setConsoleFramesAvailable(false);
    el = await mount();
    navigation = nav(el);
    await waitUntil(() => shownIds().includes('flows'), 'reloaded');
    expect(shownIds()).not.to.include('reports');
    // Visiting its page marks More and saves nothing.
    const before = revision;
    window.history.pushState({}, '', '/console/reports/delivery');
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await el.updateComplete;
    await navigation.updateComplete;
    await waitUntil(() => more().getAttribute('aria-current') === 'page');
    expect(shownIds()).not.to.include('reports');
    expect(revision).to.equal(before);
    expect(hidden).to.eql(['reports']);
    // Pin from More brings it back in one write.
    more().click();
    await waitUntil(() =>
      navigation
        .shadowRoot!.querySelector('navigation-more')
        ?.shadowRoot?.querySelector('[aria-label="Pin Reports"]')
    );
    expect(menu().textContent).to.contain('You are here');
    menu()
      .querySelector<HTMLButtonElement>('[aria-label="Pin Reports"]')!
      .click();
    await waitUntil(() => hidden.length === 0, 'pinned');
    await waitUntil(() => shownIds().includes('reports'));
    expect(revision).to.equal(before + 1);
  });

  it('expands sidebar groups independently and keeps them across navigation', async () => {
    await setViewport({ width: 1440, height: 900 });
    choice = true;
    window.history.replaceState({}, '', '/console/flows/trackers');
    const el = await mount();
    const navigation = nav(el);
    await navigation.updateComplete;
    const root = navigation.shadowRoot!;
    const chevrons = () => [
      ...root.querySelectorAll<HTMLButtonElement>('aside.static .expand'),
    ];
    // The group of the current page does not open by itself: the sidebar
    // keeps its length while the person moves. Closed, the entry is current.
    const flows = () =>
      root.querySelector<HTMLElement>('aside.static [data-entry="flows"]')!;
    expect(
      root
        .querySelector('aside.static [data-entry="flows"] + .expand')
        ?.getAttribute('aria-expanded')
    ).to.equal('false');
    expect(root.querySelectorAll('aside.static .more-panel')).to.have.length(0);
    expect(flows().getAttribute('aria-current')).to.equal('page');
    // Opened, the sub-page carries the marker instead.
    root
      .querySelector<HTMLButtonElement>(
        'aside.static [data-entry="flows"] + .expand'
      )!
      .click();
    await navigation.updateComplete;
    expect(
      root
        .querySelector(
          'aside.static .more-panel a[href="/console/flows/trackers"]'
        )
        ?.getAttribute('aria-current')
    ).to.equal('page');
    expect(flows().hasAttribute('aria-current')).to.be.false;
    root
      .querySelector<HTMLButtonElement>(
        'aside.static [data-entry="flows"] + .expand'
      )!
      .click();
    await navigation.updateComplete;
    expect(flows().getAttribute('aria-current')).to.equal('page');
    const ids = chevrons()
      .filter((b) => b.getAttribute('aria-expanded') === 'false')
      .slice(0, 3)
      .map((b) => b.previousElementSibling!.getAttribute('data-entry')!);
    expect(ids).to.have.length(3);
    const button = (id: string) =>
      root.querySelector<HTMLButtonElement>(
        `aside.static [data-entry="${id}"] + .expand`
      )!;
    const states = () =>
      ids.map((id) => button(id).getAttribute('aria-expanded') === 'true');
    const toggle = async (id: string) => {
      root
        .querySelector<HTMLButtonElement>(
          `aside.static [data-entry="${id}"] + .expand`
        )!
        .click();
      await navigation.updateComplete;
    };
    for (const id of ids) await toggle(id);
    expect(states()).to.eql([true, true, true]);
    expect(root.querySelectorAll('aside.static .more-panel')).to.have.length(3);
    // Each chevron names the panel it controls.
    for (const id of ids) {
      const panel = root.getElementById(
        button(id).getAttribute('aria-controls')!
      );
      expect(panel?.classList.contains('more-panel')).to.be.true;
    }
    // Collapsing one leaves the others open, whichever it is.
    await toggle(ids[1]!);
    expect(states()).to.eql([true, false, true]);
    await toggle(ids[0]!);
    expect(states()).to.eql([false, false, true]);
    // Keyboard: Enter and Space on the chevron toggle it.
    button(ids[1]!).focus();
    await sendKeys({ press: 'Enter' });
    await navigation.updateComplete;
    expect(states()).to.eql([false, true, true]);
    // A route change inside the scope keeps the choices and opens nothing
    // else, so the sidebar keeps its length; Back keeps them too.
    const panelLinks = () =>
      root.querySelectorAll('aside.static .more-panel a').length;
    const rows = panelLinks();
    window.history.pushState({}, '', '/console/spend/gateway');
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await el.updateComplete;
    await navigation.updateComplete;
    expect(states()).to.eql([false, true, true]);
    expect(
      root
        .querySelector('aside.static [data-entry="spend"] + .expand')
        ?.getAttribute('aria-expanded')
    ).to.equal('false');
    expect(panelLinks()).to.equal(rows);
    window.history.back();
    await new Promise((r) =>
      window.addEventListener('popstate', r, { once: true })
    );
    await el.updateComplete;
    await navigation.updateComplete;
    expect(states()).to.eql([false, true, true]);
  });

  it('keeps expanded groups in the phone drawer and shares them with the sidebar', async () => {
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
    const root = navigation.shadowRoot!;
    const drawerChevrons = () => [
      ...root.querySelectorAll<HTMLButtonElement>('aside.vnav .expand'),
    ];
    expect(drawerChevrons().length).to.be.at.least(2);
    drawerChevrons()[0]!.click();
    await navigation.updateComplete;
    drawerChevrons()[1]!.click();
    await navigation.updateComplete;
    expect(root.querySelectorAll('aside.vnav .more-panel')).to.have.length(2);
    const ids = new Set(
      [...root.querySelectorAll('.more-panel')].map((p) => p.id)
    );
    // Panel ids stay unique between the rail and the drawer.
    expect(ids.size).to.equal(root.querySelectorAll('.more-panel').length);
    navigation.dispatchEvent(
      new CustomEvent('console-nav-close', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    await navigation.updateComplete;
    navigation.dispatchEvent(
      new CustomEvent('console-nav-open', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    await navigation.updateComplete;
    expect(root.querySelectorAll('aside.vnav .more-panel')).to.have.length(2);
  });

  /** Visible px of `el` inside the nav scroll container that holds it. */
  function shown(el: Element): number {
    const box = el.closest('.navmain')!.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    return Math.max(
      0,
      Math.min(r.bottom, box.bottom) - Math.max(r.top, box.top)
    );
  }

  const frame = () => new Promise((r) => requestAnimationFrame(r));

  it('scrolls a newly expanded group into view inside the sidebar only', async () => {
    await setViewport({ width: 1280, height: 560 });
    choice = true;
    showEverything = true;
    window.history.replaceState({}, '', '/console');
    const el = await mount();
    const navigation = nav(el);
    await navigation.updateComplete;
    const root = navigation.shadowRoot!;
    const scroller = root.querySelector<HTMLElement>('aside.static .navmain')!;
    expect(scroller.scrollHeight).to.be.greaterThan(scroller.clientHeight);
    const before = window.scrollY;
    const closed = [
      ...root.querySelectorAll<HTMLButtonElement>('aside.static .expand'),
    ].filter(
      (b) =>
        b.getAttribute('aria-expanded') === 'false' && b.closest('.navmain')
    );
    // Pointer: open several groups, the last one far below the fold.
    for (const button of [closed[0]!, closed[1]!, closed.at(-1)!]) {
      // Keyboard: focus scrolls only the chevron itself into view.
      button.focus();
      await sendKeys({ press: 'Enter' });
      await navigation.updateComplete;
      await frame();
      const panel = root.getElementById(button.getAttribute('aria-controls')!)!;
      // The list scrolls only once the group has finished opening.
      await waitUntil(() => panel.dataset.disclose === undefined, 'opened');
      await frame();
      // The chevron and the whole short panel are in view.
      expect(shown(button)).to.equal(button.getBoundingClientRect().height);
      expect(shown(panel)).to.be.closeTo(
        panel.getBoundingClientRect().height,
        1
      );
      expect(root.activeElement).to.equal(button);
    }
    expect(window.scrollY).to.equal(before);
    // Groups opened earlier stay open.
    expect(root.querySelectorAll('aside.static .more-panel')).to.have.length(3);
    // Collapsing a group, even one out of view, does not scroll.
    scroller.scrollTop = 0;
    closed.at(-1)!.click();
    await navigation.updateComplete;
    await frame();
    expect(scroller.scrollTop).to.equal(0);
  });

  it('waits once for a group whose motion ended before its mark was removed', async () => {
    choice = true;
    showEverything = true;
    window.history.replaceState({}, '', '/console');
    const navigation = nav(await mount());
    await navigation.updateComplete;
    const root = navigation.shadowRoot!;
    const button = root.querySelector<HTMLButtonElement>(
      'aside.static .navmain .expand[aria-expanded="false"]'
    )!;
    button.click();
    await navigation.updateComplete;
    const panel = root.getElementById(button.getAttribute('aria-controls')!)!;
    panel.dataset.disclose = 'opening';
    const animations = sinon.stub(panel, 'getAnimations').callsFake(() => {
      // Let a repeated wait end, so that it fails here and does not hang.
      if (animations.callCount > 20) delete panel.dataset.disclose;
      return [];
    });
    navigation['_revealGroup'](panel.id);
    await frame();
    expect(animations.callCount).to.equal(1);
  });

  it('keeps the chevron and the start of a tall group in view on a short screen', async () => {
    await setViewport({ width: 820, height: 260 });
    choice = true;
    showEverything = true;
    window.history.replaceState({}, '', '/console');
    const el = await mount();
    const navigation = nav(el);
    await navigation.updateComplete;
    navigation.dispatchEvent(
      new CustomEvent('console-nav-open', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    await navigation.updateComplete;
    const root = navigation.shadowRoot!;
    const scroller = root.querySelector<HTMLElement>('aside.vnav .navmain')!;
    // A landscape phone with a large text size leaves less room than a group.
    Object.assign(scroller.style, { flex: '0 0 80px', minHeight: '0' });
    const chevrons = [
      ...root.querySelectorAll<HTMLButtonElement>(
        'aside.vnav .navmain .expand'
      ),
    ];
    const people = root.querySelector<HTMLButtonElement>(
      'aside.vnav [data-entry="audit"] + .expand'
    )!;
    // Rapid pointer changes in one task: the last opening wins.
    scroller.scrollTop = 0;
    chevrons[0]!.click();
    chevrons.at(-1)!.click();
    people.click();
    await navigation.updateComplete;
    await frame();
    const panel = root.getElementById(people.getAttribute('aria-controls')!)!;
    const row = people.getBoundingClientRect();
    expect(panel.getBoundingClientRect().bottom - row.top).to.be.greaterThan(
      scroller.clientHeight
    );
    expect(shown(people)).to.equal(row.height);
    expect(shown(panel.querySelector('a')!)).to.be.greaterThan(0);
    // Reopening the drawer keeps every group open.
    navigation.dispatchEvent(
      new CustomEvent('console-nav-close', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    navigation.dispatchEvent(
      new CustomEvent('console-nav-open', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    await navigation.updateComplete;
    expect(root.querySelectorAll('aside.vnav .more-panel')).to.have.length(3);
  });

  it('reloads access for a new scope from another tab instead of failing', async () => {
    choice = true;
    window.history.replaceState({}, '', '/console');
    const el = await mount();
    await waitUntil(
      () => nav(el)?.shadowRoot?.querySelector('aside.static [data-entry]'),
      'navigation ready'
    );
    const reads = () =>
      fetchStub
        .getCalls()
        .filter((c) => String(c.args[0]).endsWith('/auth/users/me')).length;
    const before = reads();
    scope = 'synthetic-scope-2';
    window.dispatchEvent(
      new StorageEvent('storage', { key: 'preloop.console.changed' })
    );
    window.history.pushState({}, '', '/console/rules');
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await waitUntil(
      () => getConsolePreferences().scope === 'synthetic-scope-2',
      'new scope read'
    );
    await waitUntil(
      () =>
        !el.shadowRoot!.querySelector('permission-denied') &&
        nav(el)?.shadowRoot?.querySelector('aside.static [data-entry]'),
      'navigation restored'
    );
    await waitUntil(() => el.canRenderChildren(), 'access reloaded');
    // The profile was read again, once, not carried over from the old scope.
    await new Promise((r) => setTimeout(r, 200));
    expect(reads() - before).to.equal(1);
    expect(el.canRenderChildren()).to.be.true;
    expect(currentConsoleSession()?.cache.scope.scope).to.equal(
      'synthetic-scope-2'
    );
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

  describe('Find trigger during a permission revision', () => {
    async function revise(
      width: number,
      profileFirst: boolean,
      whilePending?: () => void | Promise<void>
    ): Promise<HTMLButtonElement> {
      choice = true;
      revealed = ['rules'];
      await setViewport({ width, height: 844 });
      const profile = {
        id: 'member-1',
        person_id: 'person-1',
        account_id: 'account-1',
        permissions: ['view_policies', 'manage_policies'],
      };
      const reader = fetchStub.withArgs('/api/v1/auth/users/me');
      reader.callsFake(async () => json(profile));
      const shell = await mount();
      const root = shell.shadowRoot!;
      const find = (): ConsoleFindDialog =>
        root.querySelector('console-find-dialog')!;
      const trigger = (): HTMLButtonElement => {
        const bar =
          width < 768 ? root.querySelector('console-bottom-bar')! : find();
        return [...bar.shadowRoot!.querySelectorAll('button')].find((button) =>
          button.textContent?.includes('Find or ask')
        )!;
      };
      await waitUntil(() => find()?.scope);
      const first = trigger();
      first.focus();
      expect(first.matches(':focus')).to.be.true;
      profile.permissions = ['view_policies'];
      if (profileFirst) {
        invalidateUserProfileCache();
        await getUserProfile();
        await shell.updateComplete;
        expect(first.matches(':focus')).to.be.true;
      }

      const mask = await consoleApi('/api/v1/console/navigation')!.json();
      fetchStub
        .withArgs('/api/v1/console/navigation')
        .callsFake(async () => json({ ...mask, permission_revision: 'p2' }));
      let release!: () => void;
      const pending = new Promise<void>((resolve) => (release = resolve));
      reader.callsFake(async () => {
        await pending;
        return json(profile);
      });
      await loadNavigation();
      await shell.updateComplete;
      expect(first.isConnected).to.be.false;
      expect(currentConsoleSession() === null).to.be.true;
      await whilePending?.();
      release();
      await waitUntil(() => find()?.scope);
      expect(currentConsoleSession()?.permissions).to.eql(['view_policies']);
      expect(find().isOpen).to.be.false;
      return trigger();
    }

    it('restores the phone Find button after the profile arrives first', async () => {
      const button = await revise(390, true);
      expect(button.matches(':focus')).to.be.true;
    });

    it('restores the header Find button after navigation arrives first', async () => {
      const button = await revise(1440, false);
      expect(button.matches(':focus')).to.be.true;
    });

    it('respects a later focus move even if that control disappears', async () => {
      const button = await revise(1440, true, () => {
        const other = document.createElement('button');
        document.body.append(other);
        other.focus();
        other.remove();
      });
      expect(button.matches(':focus')).to.be.false;
      expect(document.activeElement === document.body).to.be.true;
    });

    it('leaves focus alone after navigation to a different address', async () => {
      const button = await revise(390, false, () => {
        history.replaceState({}, '', '/console/tools');
      });
      expect(button.matches(':focus')).to.be.false;
    });

    it('does not transfer focus to a different bar after a resize', async () => {
      const button = await revise(1440, false, async () => {
        await setViewport({ width: 390, height: 844 });
      });
      expect(button.checkVisibility()).to.be.false;
      expect(document.activeElement === document.body).to.be.true;
    });

    it('cancels the return on a pointer interaction without a focus move', async () => {
      const button = await revise(390, true, () => {
        document.body.dispatchEvent(new PointerEvent('pointerdown'));
      });
      expect(button.matches(':focus')).to.be.false;
    });

    it('does not carry Find focus across a second withdrawal', async () => {
      const button = await revise(1440, false, async () => {
        const mask = await consoleApi('/api/v1/console/navigation')!.json();
        fetchStub
          .withArgs('/api/v1/console/navigation')
          .callsFake(async () => json({ ...mask, permission_revision: 'p3' }));
        await loadNavigation();
      });
      expect(button.matches(':focus')).to.be.false;
    });
  });

  // A new permission revision withdraws the header during the profile check.
  // Repeat the search in the replacement dialog once access is verified.
  async function reopenFind(
    shell: ConsoleShell,
    previous: ConsoleFindDialog,
    query: string
  ): Promise<ConsoleFindDialog> {
    const current = () =>
      shell.shadowRoot!.querySelector('console-find-dialog');
    await waitUntil(
      () => !previous.isConnected && current()?.scope,
      'Find after permission recheck'
    );
    const find = current()!;
    await find.open();
    const input = find.shadowRoot!.querySelector('input')!;
    expect(input.value).to.equal('');
    input.value = query;
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    return find;
  }

  it('opens the permitted activity overlay from Find after fresh reads and tears it down on access loss', async () => {
    choice = true;
    await setViewport({ width: 820, height: 900 });
    let permitted = true;
    const nav = fetchStub
      .withArgs('/api/v1/console/navigation')
      .callsFake(async () =>
        json({
          scope: 'synthetic-scope',
          permission_revision: permitted ? 'p1' : 'p2',
          children: permitted
            ? { home: ['briefing', 'map'], agents: ['agents'] }
            : { home: ['briefing'] },
          exists: {},
          sections: [],
        })
      );
    const catalogue = fetchStub
      .withArgs('/api/v1/actions')
      .callsFake(async () =>
        json({ version: 2, visibility_revision: 'v1', actions: [] })
      );
    const outcomes = fetchStub
      .withArgs('/api/v1/console/outcomes')
      .callsFake(async () => json({ can_edit: true, landing: 'briefing' }));
    fetchStub
      .withArgs(sinon.match(/\/fleet\/code-activity/))
      .callsFake(async () => json({ flows: [], items: [] }));
    const graph = fetchStub
      .withArgs(sinon.match(/\/fleet\/map\?/))
      .callsFake(async () =>
        json({
          nodes: [],
          edges: [],
          unavailable: [],
          clusters: [],
          truncated: false,
        })
      );
    const shell = await mount();
    const root = shell.shadowRoot!;
    const find = root.querySelector('console-find-dialog')!;
    await waitUntil(() => find.pages.some((result) => result.label === 'Map'));
    await find.open();
    const activity = (dialog = find) =>
      dialog.actions.find((result) => result.label === 'Work activity map');
    await waitUntil(() => !!activity());
    expect(root.querySelector('console-add-menu')!.actions).to.be.empty;
    expect(graph.called).to.be.false;
    const input = find.shadowRoot!.querySelector('input')!;
    input.value = 'fleet map';
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    const address = location.href;
    const reads = [nav.callCount, catalogue.callCount, outcomes.callCount];
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    const overlay = () => root.querySelector('fleet-map-launcher');
    await waitUntil(
      () => overlay()?.shadowRoot?.querySelector('fleet-map'),
      'page loaded',
      { timeout: SLOW }
    );
    expect(location.href).to.equal(address);
    expect(overlay()?.shadowRoot?.querySelector('dialog')?.open).to.be.true;
    expect(graph.calledOnce).to.be.true;
    [nav, catalogue, outcomes].forEach((read, i) =>
      expect(read.callCount).to.be.greaterThan(reads[i])
    );
    permitted = false;
    await loadNavigation();
    await waitUntil(() => !overlay());
    const refreshed = await reopenFind(shell, find, 'fleet map');
    expect(activity(refreshed)).to.equal(undefined);
    expect(refreshed.pages.some((result) => result.label === 'Map')).to.be
      .false;
  });

  it('withholds the activity overlay for personal Home, phones, and stale launch authorization', async () => {
    choice = true;
    await setViewport({ width: 390, height: 844 });
    const nav = fetchStub
      .withArgs('/api/v1/console/navigation')
      .callsFake(async () =>
        json({
          scope: 'synthetic-scope',
          permission_revision: 'p1',
          children: { home: ['briefing', 'map'], agents: ['agents'] },
          exists: {},
          sections: [],
        })
      );
    const actions = fetchStub
      .withArgs('/api/v1/actions')
      .callsFake(async () =>
        json({ version: 2, visibility_revision: 'v1', actions: [] })
      );
    let landing = 'member';
    const outcomes = fetchStub
      .withArgs('/api/v1/console/outcomes')
      .callsFake(async () => json({ can_edit: true, landing }));
    const graph = fetchStub.withArgs(sinon.match(/\/fleet\/map\?/));
    const shell = await mount();
    const find = shell.shadowRoot!.querySelector('console-find-dialog')!;
    await waitUntil(() => find.pages.some((result) => result.label === 'Map'));
    const activity = () =>
      find.actions.find((result) => result.label === 'Work activity map');
    await find.open();
    expect(activity()).to.equal(undefined);
    expect(outcomes.called).to.be.false;
    find.close();
    await setViewport({ width: 1280, height: 900 });
    await find.open();
    await waitUntil(() => outcomes.called);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(activity()).to.equal(undefined);
    find.close();
    landing = 'briefing';
    await find.open();
    await waitUntil(() => !!activity());
    const id = activity()!.id;
    find.close();
    actions.callsFake(async () => new Response(null, { status: 500 }));
    await find.launch!(id);
    expect(graph.called).to.be.false;
    actions.callsFake(async () =>
      json({ version: 2, visibility_revision: 'v2', actions: [] })
    );
    nav.callsFake(async () =>
      json({
        scope: 'synthetic-scope',
        permission_revision: 'p2',
        children: { home: ['briefing'] },
        exists: {},
        sections: [],
      })
    );
    await find.launch!(id);
    expect(graph.called).to.be.false;
    expect(shell.shadowRoot!.querySelector('fleet-map-launcher')).to.equal(
      null
    );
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
    // Find also lists the Help links, which need no permission.
    const forms = () =>
      find()
        .actions.map((row) => row.id)
        .filter((id) => !id.startsWith('help.'));
    await waitUntil(() => add()?.actions.length === 1);
    expect(add().actions[0]).to.include({
      id: 'model.add',
      href: '/console/models',
    });
    expect(find().actions[0].phrases).to.include('connect a model');
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    await el.updateComplete;
    expect(add().actions.map((row) => row.id)).to.eql(['model.add']);
    expect(forms()).to.eql(['model.add']);
    catalogue.callsFake(async () => new Response(null, { status: 403 }));
    await find().open();
    await waitUntil(() => add().actions.length === 0);
    expect(forms()).to.be.empty;
    await openClassic(el);
    expect(find()).to.equal(null);
  });

  it('rechecks the catalogue before routing, including offline and late decisions', async () => {
    choice = true;
    const actions = fetchStub.withArgs('/api/v1/actions');
    const allowed = {
      version: 2,
      visibility_revision: 'a',
      actions: [
        {
          id: 'model.add',
          title: 'Add a model',
          aliases: ['model.create'],
          phrases: [],
          addable: true,
        },
      ],
    };
    actions.callsFake(async () => json(allowed));
    const el = await mount();
    const add = el.shadowRoot!.querySelector('console-add-menu')!;
    await waitUntil(() => add.actions.length === 1);
    const navigate = sinon.stub(router, 'render').resolves();
    try {
      actions.callsFake(async () => new Response(null, { status: 503 }));
      await add.launch!('model.add');
      expect(navigate.called).to.be.false;
      actions.callsFake(async () => json({ ...allowed, actions: [] }));
      await add.launch!('model.add');
      expect(navigate.called).to.be.false;
      await waitUntil(() => add.actions.length === 0);
      actions.callsFake(async () => json(allowed));
      await el['_refreshActions']();
      let resolve!: (value: Response) => void;
      actions.callsFake(
        () => new Promise<Response>((done) => (resolve = done))
      );
      const pending = add.launch!('model.add');
      await waitUntil(() => !!resolve);
      await openClassic(el);
      resolve(json(allowed));
      await pending;
      expect(navigate.called).to.be.false;
    } finally {
      navigate.restore();
    }
  });

  it('finds pages and New session without searching the session history', async () => {
    choice = true;
    const names = fetchStub
      .withArgs('/api/v1/console/search')
      .callsFake(async () => json([]));
    const el = await mount();
    const find = el.shadowRoot!.querySelector('console-find-dialog')!;
    await find.open();
    const root = find.shadowRoot!;
    const input = root.querySelector('input')!;
    for (const [i, words] of ['rules', 'new session'].entries()) {
      input.value = words;
      input.dispatchEvent(new Event('input'));
      await waitUntil(() => names.callCount === i + 1);
      expect(
        root.querySelector('[aria-selected=true]')?.textContent?.toLowerCase()
      ).to.include(words);
      expect(fetchStub.withArgs('/api/v1/sessions/query').called).to.be.false;
      expect(location.href).not.to.include('new%20session');
    }
    const launch = sinon.stub().resolves();
    find.launch = launch;
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    expect(launch.calledOnceWith('session.start')).to.be.true;
  });

  it('only offers Help support with its feature and a ready assistant', async () => {
    choice = true;
    fetchStub
      .withArgs(sinon.match(/\/features$/))
      .callsFake(async () =>
        json({ features: { policies_console: true, cloud_support: true } })
      );
    const el = await mount();
    const find = el.shadowRoot!.querySelector('console-find-dialog')!;
    const assistant = document.createElement('support-assistant');
    const support = async () => {
      const input = find.shadowRoot!.querySelector('input')!;
      input.value = 'help';
      input.dispatchEvent(new Event('input'));
      await find.updateComplete;
      return find.shadowRoot!.textContent!.includes('Ask Preloop support');
    };
    await find.open();
    expect(await support()).to.be.false;
    document.body.append(assistant);
    try {
      expect(await support()).to.be.false;
      Object.defineProperty(assistant, 'available', { value: true });
      expect(await support()).to.be.true;
    } finally {
      assistant.remove();
    }
    expect(await support()).to.be.false;
  });

  it('drops stale New session choices when a required permission disappears', async () => {
    choice = true;
    const el = await mount();
    const find = el.shadowRoot!.querySelector('console-find-dialog')!;
    const allowed = [
      'view_runtime_sessions',
      'control_managed_agent',
      'view_flows',
      'execute_flows',
    ];
    await find.open();
    const input = find.shadowRoot!.querySelector('input')!;
    input.value = 'new session';
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    const stale =
      find.shadowRoot!.querySelector<HTMLElement>('[data-kind=action]')!;
    expect(stale.textContent).to.contain('New session');
    const launch = sinon.stub().resolves();
    find.launch = launch;
    for (const omitted of allowed) {
      (el as any)._applyProfile({
        id: 'member-1',
        account_id: 'account-1',
        permissions: allowed.filter((p) => p !== omitted),
      });
      await el.updateComplete;
      await find.updateComplete;
      expect(
        find.shadowRoot!.querySelector('[data-kind=action]'),
        omitted
      ).to.equal(null);
      stale.click();
      expect(launch.called).to.be.false;
    }
  });

  it('requires control for New session and rechecks access before opening it', async () => {
    choice = true;
    const el = await mount();
    const find = el.shadowRoot!.querySelector('console-find-dialog')!;
    await find.open();
    const root = find.shadowRoot!;
    const input = root.querySelector('input')!;
    input.value = 'new session';
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    expect(root.querySelector('[data-kind=action]')).to.exist;
    const navigate = sinon.stub(router, 'render').resolves();
    try {
      await find.launch!('session.start');
      expect(navigate.calledOnceWith('/console/sessions?dialog=new-session')).to
        .be.true;
      fetchStub.withArgs('/api/v1/console/navigation').callsFake(async () =>
        json({
          scope: 'synthetic-scope',
          permission_revision: 'p2',
          children: { home: ['briefing'] },
          exists: {},
          sections: [],
        })
      );
      await find.launch!('session.start');
      expect(navigate.calledOnce).to.be.true;
      const refreshed = await reopenFind(el, find, 'new session');
      expect(refreshed.sessionSearch === null).to.be.true;
      const dialog = refreshed.shadowRoot!;
      expect(dialog.querySelector('.search-sessions')).to.equal(null);
      expect(dialog.querySelector('[data-kind=action]')).to.equal(null);
    } finally {
      navigate.restore();
    }
  });

  it('reopens New session in the mounted collection without rerunning its search', async () => {
    choice = true;
    await import('./runtime-sessions-view');
    const { SessionsCollection } = await import('./sessions-collection');
    const open = sinon
      .stub(SessionsCollection.prototype, 'startSession')
      .resolves();
    const navigate = sinon.stub(router, 'render').resolves();
    try {
      history.replaceState({}, '', '/console/sessions?status=ended');
      const reads = fetchStub
        .withArgs('/api/v1/sessions/query')
        .callsFake(async () =>
          json({ items: [], total: 0, next_cursor: null })
        );
      const el = await fixture<ConsoleShell>(html`
        <console-shell
          ><runtime-sessions-view></runtime-sessions-view
        ></console-shell>
      `);
      await waitUntil(() => reads.called);
      const count = reads.callCount;
      const find = el.shadowRoot!.querySelector('console-find-dialog')!;
      await find.launch!('session.start');
      await find.launch!('session.start');
      expect(open.calledTwice).to.be.true;
      expect(navigate.called).to.be.false;
      expect(reads.callCount).to.equal(count);
      expect(location.search).to.equal('?status=ended');
    } finally {
      open.restore();
      navigate.restore();
    }
  });

  it('offers session search without New session to a reader', async () => {
    history.replaceState({}, '', '/console/sessions');
    choice = true;
    fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).callsFake(async () =>
      json({
        id: 'member-1',
        account_id: 'account-1',
        permissions: ['view_runtime_sessions'],
      })
    );
    const el = await mount();
    const find = el.shadowRoot!.querySelector('console-find-dialog')!;
    await find.open();
    const root = find.shadowRoot!;
    const input = root.querySelector('input')!;
    input.value = 'new session';
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    expect(root.querySelector('.search-sessions')).to.exist;
    expect(root.querySelector('[data-kind=action]')).to.equal(null);
  });

  it('keeps equally named sessions distinct during a partial search failure', async () => {
    choice = true;
    fetchStub.withArgs('/api/v1/sessions/query').callsFake(async () =>
      json({
        items: ['first', 'second'].map((id) => ({
          id: 'session-' + id,
          runtime_session_id: 'session-' + id,
          display_title: 'Same title',
          agent_name: 'Checks',
          state: 'idle',
          last_activity_at: '2026-10-12T08:03:00Z',
        })),
      })
    );
    fetchStub
      .withArgs('/api/v1/console/search')
      .callsFake(async () => new Response(null, { status: 503 }));
    const shell = await mount();
    const find = shell.shadowRoot!.querySelector('console-find-dialog')!;
    await find.open();
    const root = find.shadowRoot!;
    const input = root.querySelector('input')!;
    input.value = 'Same title';
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    root.querySelector<HTMLButtonElement>('.search-sessions')!.click();
    await waitUntil(() =>
      root.querySelector('[data-testid=find-server-error]')
    );
    const matches = [...root.querySelectorAll('[data-kind=object]')];
    expect(matches).to.have.length(2);
    expect(matches[0].textContent).not.to.equal(matches[1].textContent);
    expect(root.textContent).not.to.contain('No matches.');
    const link = root.querySelector<HTMLAnchorElement>('.session-window')!;
    const id = new URL(link.href).pathname.split('/').pop();
    expect(id).to.match(/^session-(first|second)$/);
    expect(find.account).not.to.equal('');
    const popup = sinon.stub(window, 'open').returns(null);
    try {
      const focus = sinon.spy();
      const media = sinon
        .stub(window, 'matchMedia')
        .returns({ matches: false } as MediaQueryList);
      try {
        popup.returns({ focus, closed: true } as unknown as Window);
        link.click();
        expect(popup.firstCall.args.slice(0, 2)).to.eql([
          '/console/sessions/' + id + '?window=1&mode=live',
          'preloop-session-' + find.account + '-' + id,
        ]);
        expect(focus.calledOnce).to.equal(true);
        expect(find.isOpen).to.equal(false);
      } finally {
        media.restore();
      }
    } finally {
      popup.restore();
      find.close();
    }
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
            agent_name: 'Checks',
            last_activity_at: '2026-10-12T08:03:00Z',
            state: 'idle',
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
      .withArgs('/api/v1/console/search')
      .callsFake(async () => json([]));
    const el = await mount();
    const find = el.shadowRoot!.querySelector('console-find-dialog')!;
    await find.open();
    const input = find.shadowRoot!.querySelector('input')!;
    input.value = 'build';
    input.dispatchEvent(new Event('input'));
    await find.updateComplete;
    find
      .shadowRoot!.querySelector<HTMLButtonElement>('.search-sessions')!
      .click();
    const links = (dialog = find) => [
      ...dialog.shadowRoot!.querySelectorAll<HTMLElement>(
        '[data-kind="object"]'
      ),
    ];
    await waitUntil(() => links().length === 2);
    expect(links()[0].textContent).to.contain('Tab · Build');
    expect(links()[0].textContent).to.contain('Session · Checks · ');
    expect(links()[0].textContent).to.contain(' · Idle');
    expect(links().map((row) => row.dataset.href)).to.eql([
      '/console/sessions/runtime-1?mode=live',
      '/console/sessions/thread-2?mode=live',
    ]);
    const sessionWindow = () =>
      find.shadowRoot!.querySelector<HTMLAnchorElement>('.session-window')!;
    expect(new URL(sessionWindow().href).pathname).to.equal(
      '/console/sessions/runtime-1'
    );
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown' }));
    await find.updateComplete;
    expect(new URL(sessionWindow().href).pathname).to.equal(
      '/console/sessions/thread-2'
    );
    expect(JSON.parse(sessions.firstCall.args[1].body)).to.include({
      query: 'build',
      find_scope: 'synthetic-scope',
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
    await find.updateComplete;
    find
      .shadowRoot!.querySelector<HTMLButtonElement>('.search-sessions')!
      .click();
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
    const refreshed = await reopenFind(el, find, 'builds');
    expect(refreshed.search === null).to.be.true;
    expect(refreshed.sessionSearch === null).to.be.true;
    expect(refreshed.pages.map((row) => row.href)).not.to.include(
      '/console/sessions'
    );
    expect(links(refreshed)).to.be.empty;
  });

  it('publishes a scoped session for the new frame and disposes it on leave', async () => {
    choice = true;
    const el = await mount();
    await waitUntil(() => currentConsoleSession()?.enabled, 'session');
    const session = currentConsoleSession()!;
    expect(session.cache.scope.scope).to.equal('synthetic-scope');
    await openClassic(el);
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
    it(`shows personal access at ${path} without directory reads in either frame`, async () => {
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
      const personal = () =>
        shell.firstElementChild!.shadowRoot!.querySelector('my-access-view');
      const reads = () =>
        fetchStub
          .getCalls()
          .filter((c) =>
            /\/(access-grants|subaccounts|users|teams)$/.test(String(c.args[0]))
          );
      expect(reads()).to.have.length(0);
      expect(personal()).to.exist;
      expect(shell.shadowRoot!.querySelector('slot:not([name])')).to.exist;
      await openClassic(shell);
      await shell.updateComplete;
      expect(reads()).to.have.length(0);
      expect(personal()).to.exist;
      await setNewConsole(true);
      await shell.updateComplete;
      expect(personal()).to.exist;
      expect(shell.firstElementChild!.shadowRoot!.querySelector('form')).not.to
        .exist;
    });
  }

  async function memberAccess(path: string): Promise<ConsoleShell> {
    await import('./hierarchy/access-grants-view');
    choice = true;
    history.replaceState({}, '', path);
    fetchStub
      .withArgs(sinon.match(/\/features$/))
      .callsFake(async () =>
        json({ features: { user_management: true, account_hierarchy: true } })
      );
    fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).callsFake(async () =>
      json({
        id: 'member-1',
        account_id: 'account-1',
        permissions: ['view_approvals'],
      })
    );
    const shell = await fixture<ConsoleShell>(
      html`<console-shell
        ><access-grants-view></access-grants-view
      ></console-shell>`
    );
    await waitUntil(() => currentConsoleSession()?.enabled);
    await shell.updateComplete;
    return shell;
  }

  for (const [path, message] of [
    ['/console/people/access?status=mine', 'Waiting for an admin'],
    ['/console/settings/access-grants?status=mine', 'Waiting for an admin'],
    ['/console/people/access?ask=case', 'was refused'],
    ['/console/settings/access-grants?request=approval:case', 'was refused'],
  ] as const) {
    it(`opens only the personal dialog at ${path}`, async () => {
      fetchStub
        .withArgs('/api/v1/access-requests/mine')
        .callsFake(async () =>
          json({ id: 'mine', case_id: 'case', state: 'pending' })
        );
      fetchStub
        .withArgs('/api/v1/me/effective-access?case_id=case')
        .callsFake(async () => json({ tool: 'Lookup', case_id: 'case' }));
      const shell = await memberAccess(path);
      const root = shell.firstElementChild!.shadowRoot!;
      expect(
        shell.shadowRoot!.querySelectorAll('permission-denied')
      ).to.have.length(0);
      await waitUntil(() =>
        root
          .querySelector('access-request-dialog')
          ?.shadowRoot?.textContent?.includes(message)
      );
      expect(root.querySelectorAll('access-directory, form')).to.have.length(0);
      expect(shell.canReadAccessGrants).to.be.false;
      expect(nav(shell).tree.some((entry) => entry.id === 'people')).to.be
        .false;
      await openClassic(shell);
      await shell.updateComplete;
      expect(shell.shadowRoot!.querySelector('permission-denied')).to.exist;
      expect(root.querySelector('access-request-dialog')).not.to.exist;
      expect(
        fetchStub.calledWithMatch(
          sinon.match(
            /\/(access-directory|access-grants|subaccounts|preview|tool-sets)(\?|$)/
          )
        )
      ).to.be.false;
    });
  }

  it('keeps management links closed to a member without directory access', async () => {
    const shell = await memberAccess(
      '/console/people/access?request=review#subaccounts'
    );
    expect(shell.shadowRoot!.querySelector('permission-denied')).to.exist;
    expect(
      shell.firstElementChild!.shadowRoot!.querySelectorAll(
        'access-directory, access-request-dialog'
      )
    ).to.have.length(0);
    expect(
      fetchStub.calledWithMatch(
        sinon.match(
          /\/(access-directory|access-grants|access-requests|subaccounts)\b/
        )
      )
    ).to.be.false;
  });

  it('leaves a direct personal link on the access Inbox when the dialog closes', async () => {
    const shell = await memberAccess('/console/people/access?status=mine');
    const root = shell.firstElementChild!.shadowRoot!;
    await waitUntil(() => root.querySelector('access-request-dialog'));
    const render = sinon.stub(router, 'render').resolves();
    try {
      root
        .querySelector('access-request-dialog')!
        .dispatchEvent(new CustomEvent('access-close'));
      const target = '/console/inbox?kind=access&state=decided';
      expect(location.pathname + location.search).to.equal(target);
      expect(render.calledWith(target, { history: 'replace' })).to.be.true;
    } finally {
      render.restore();
    }
  });

  it('refreshes directory authority on a replacement session and ignores the prior reply', async () => {
    await import('./hierarchy/access-grants-view');
    choice = true;
    history.replaceState(
      {},
      '',
      '/console/people/access?q=sample&source=users'
    );
    let manage = true;
    fetchStub
      .withArgs(sinon.match(/\/features$/))
      .callsFake(async () => json({ features: { user_management: true } }));
    fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).callsFake(async () =>
      json({
        id: 'member-1',
        account_id: 'account-1',
        permissions: manage ? ['view_users', 'manage_users'] : ['view_users'],
      })
    );
    const page = (can_manage: boolean): Response =>
      json({ can_manage, items: [], next_cursor: null });
    let finish!: (value: Response) => void;
    let firstSignal!: AbortSignal;
    let restore!: (value: Response) => void;
    let pages = 0;
    let counts = 0;
    fetchStub
      .withArgs(sinon.match(/\/access-directory\?/))
      .callsFake(async (url: string, init: RequestInit) => {
        const params = new URL(url, location.origin).searchParams;
        if (params.get('q') !== 'sample' || params.get('source') !== 'users')
          return new Response(null, { status: 400 });
        if (params.has('count')) {
          counts++;
          return json({ matched: 0, total: 0 });
        }
        if (++pages === 1) {
          firstSignal = init.signal!;
          return new Promise<Response>((resolve) => (finish = resolve));
        }
        if (manage)
          return new Promise<Response>((resolve) => (restore = resolve));
        return page(false);
      });
    const shell = await fixture<ConsoleShell>(
      html`<console-shell
        ><access-grants-view></access-grants-view
      ></console-shell>`
    );
    await waitUntil(() => !!finish);
    const directory = () =>
      shell.firstElementChild!.shadowRoot!.querySelector('access-directory')
        ?.shadowRoot;
    const action = () =>
      directory()
        ?.querySelector('console-route-skeleton')
        ?.shadowRoot?.querySelector('.primary');
    const refresh = (): void => {
      window.dispatchEvent(
        new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
      );
    };
    manage = false;
    refresh();
    await waitUntil(
      () =>
        firstSignal.aborted &&
        directory()?.textContent?.includes('cannot give access')
    );
    finish(page(true));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(action()).not.to.exist;
    manage = true;
    refresh();
    await waitUntil(() => !!restore);
    expect(action()).not.to.exist;
    restore(page(true));
    await waitUntil(() => action()?.textContent?.includes('Give access'));
    expect(pages).to.equal(3);
    expect(counts).to.equal(3);
  });

  it('keeps self-service Access without opening hierarchy grants', async () => {
    await import('./hierarchy/access-grants-view');
    choice = true;
    history.replaceState({}, '', '/console/people/access');
    fetchStub
      .withArgs(sinon.match(/\/features$/))
      .callsFake(async () =>
        json({ features: { user_management: true, account_hierarchy: true } })
      );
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
    await waitUntil(() =>
      shell.firstElementChild?.shadowRoot?.querySelector('access-directory')
    );
    expect(shell.shadowRoot!.querySelector('permission-denied')).not.to.exist;
    expect(
      fetchStub.calledWithMatch(sinon.match(/\/(access-grants|subaccounts)$/))
    ).to.be.false;
  });

  it('retires the grants response when manage_users is revoked during the read', async () => {
    await import('./hierarchy/access-grants-view');
    choice = true;
    history.replaceState({}, '', '/console/people/access');
    fetchStub
      .withArgs(sinon.match(/\/features$/))
      .callsFake(async () => json({ features: { account_hierarchy: true } }));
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
    fetchStub.withArgs(sinon.match(/auth\/users\/me$/)).callsFake(async () =>
      json({
        id: 'member-1',
        person_id: 'person-1',
        account_id: 'account-1',
        permissions: [],
      })
    );
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    await waitUntil(
      () =>
        !!shell.firstElementChild!.shadowRoot!.querySelector('my-access-view')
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

  for (const frame of ['New', 'Classic', 'Classic without preferences']) {
    it(`renews the mounted policy reader in ${frame}`, async () => {
      await import('./policies-view');
      choice = frame === 'New';
      revealed = ['rules'];
      if (frame === 'Classic without preferences')
        fetchStub
          .withArgs('/api/v1/console/me')
          .callsFake(async () => new Response(null, { status: 404 }));
      history.replaceState(
        {},
        '',
        choice ? '/console/rules' : '/console/policies'
      );
      const read = ['view_policies', 'view_tools'];
      const manage = [...read, 'manage_policies'];
      let permissions = manage;
      fetchStub
        .withArgs('/api/v1/auth/users/me')
        .callsFake(async () =>
          json({ id: 'member-1', account_id: 'account-1', permissions })
        );
      fetchStub
        .withArgs('/api/v1/features')
        .callsFake(async () =>
          json({ features: { policies_console: true, rbac: true } })
        );
      fetchStub
        .withArgs('/api/v1/policies/proposals/mine?offset=0')
        .callsFake(async () =>
          json([
            {
              id: 'personal',
              kind: 'policy_change',
              status: 'pending',
              submitted_at: new Date().toISOString(),
              expires_at: new Date(Date.now() + 60_000).toISOString(),
              targets: ['Personal target'],
              summary: { added: 1, removed: 0, changed: 0, loosens: false },
              can_withdraw: true,
            },
          ])
        );
      fetchStub.withArgs('/api/v1/tools/rules').callsFake(async () => json([]));
      fetchStub
        .withArgs('/api/v1/policies/model-io-rules')
        .callsFake(async () =>
          json({
            rules: ['Sample', 'Other'].map((id) => ({
              id,
              target: 'model.response',
              conditions: [{ action: 'deny' }],
            })),
          })
        );
      fetchStub
        .withArgs('/api/v1/policies/export?format=yaml')
        .callsFake(async () => new Response('version: "1.0"'));
      fetchStub
        .withArgs(sinon.match(/\/console\/rules\/index\?/))
        .callsFake(async (url: string) =>
          json(
            url.includes('count=')
              ? { matched: 1, total: 1 }
              : {
                  items: [
                    {
                      id: 'sample',
                      name: 'Sample',
                      tool_name: 'read',
                      source: 'Store',
                      action: 'deny',
                      priority: 0,
                      is_enabled: true,
                    },
                  ],
                  nextCursor: null,
                }
          )
        );
      const shell = await fixture<ConsoleShell>(
        html`<console-shell><policies-view></policies-view></console-shell>`
      );
      const page = shell.querySelector('policies-view')!;
      const root = (): ShadowRoot =>
        choice
          ? page.shadowRoot!.querySelector('rule-directory')!.shadowRoot!
          : page.shadowRoot!;
      const renew = async (next: string[]): Promise<void> => {
        permissions = next;
        invalidateUserProfileCache();
        await getUserProfile();
        await shell.updateComplete;
        await page.updateComplete;
      };
      const entry = () =>
        root().querySelector<HTMLElementTagNameMap['sl-button']>(
          '#generate-policy'
        );
      await consoleSessionReady();
      await page.updateComplete;
      await waitUntil(() => entry()?.disabled === false);
      expect(root().querySelector('policy-proposals')).to.exist;
      if (!choice)
        expect(root().querySelectorAll('.rule-menu')).to.have.length(2);
      entry()!.focus();
      await sendKeys({ press: 'Enter' });
      const dialog = root().querySelector('policy-generate-dialog')!;
      await waitUntil(() => dialog.open && !!dialog.shadowRoot?.activeElement);
      await renew([...manage].reverse());
      expect(dialog.open).to.be.true;
      await renew(read);
      expect(shell.canReadPolicies).to.be.true;
      expect(shell.firstElementChild).to.equal(page);
      expect(dialog.open).to.be.false;
      expect(root().querySelectorAll('policy-proposals')).to.have.length(1);
      const personal = root().querySelector('policy-proposals')!.shadowRoot!;
      await waitUntil(() => personal.textContent?.includes('Personal target'));
      expect(personal.querySelector('.diff')).to.be.null;
      expect(personal.textContent).not.to.include('decisions would change');
      expect(
        Array.from(personal.querySelectorAll('.actions sl-button'), (button) =>
          button.textContent?.trim()
        )
      ).to.eql(['Withdraw']);
      await waitUntil(() => entry()?.disabled === false);
      expect(root().querySelector('policy-generate-dialog')!.proposalOnly).to.be
        .true;
      if (choice) {
        await waitUntil(() =>
          root()
            .querySelector('tool-directory-list')
            ?.shadowRoot?.textContent?.includes('Sample')
        );
        expect(root().textContent).to.include('Propose rule');
      } else {
        await waitUntil(() => root().activeElement === entry());
        const search = root().querySelector<HTMLElementTagNameMap['sl-input']>(
          'sl-input[data-testid=rule-search]'
        )!;
        search.value = 'Sample';
        search.dispatchEvent(new CustomEvent('sl-input'));
        await page.updateComplete;
        expect(root().querySelectorAll('.access-rule-card')).to.have.length(1);
        expect(root().querySelector('.rule-menu')).to.be.null;
        expect(root().textContent).to.include('Propose change');
      }
      await renew(['view_tools']);
      expect(shell.canReadPolicies).to.be.false;
      expect(
        page.shadowRoot!.querySelector(
          'rule-directory, .access-rule-card, policy-proposals'
        )
      ).to.be.null;
      await renew(manage);
      await waitUntil(() => entry()?.disabled === false);
      expect(root().querySelector('policy-proposals')).to.exist;
      expect(root().querySelector('policy-generate-dialog')!.open).to.be.false;
      if (!choice)
        expect(root().querySelectorAll('.rule-menu')).to.have.length(1);
    });
  }

  it('does not reuse a pending Classic rule list after view access returns', async () => {
    await import('./policies-view');
    history.replaceState({}, '', '/console/policies');
    const read = ['view_policies'];
    let permissions = read;
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .callsFake(async () =>
        json({ id: 'member-1', account_id: 'account-1', permissions })
      );
    const models = (id: string) =>
      json({
        rules: [
          { id, target: 'model.response', conditions: [{ action: 'deny' }] },
        ],
      });
    let finish!: (response: Response) => void;
    const list = fetchStub.withArgs('/api/v1/policies/model-io-rules');
    list
      .onFirstCall()
      .callsFake(() => new Promise<Response>((resolve) => (finish = resolve)));
    list.callsFake(async () => models('Current'));
    const shell = await fixture<ConsoleShell>(
      html`<console-shell><policies-view></policies-view></console-shell>`
    );
    const page = shell.querySelector('policies-view')!;
    await waitUntil(() => !!finish);
    for (permissions of [[], read]) {
      invalidateUserProfileCache();
      await getUserProfile();
      await shell.updateComplete;
      await page.updateComplete;
    }
    finish(models('Retired'));
    await waitUntil(
      () => !!page.shadowRoot!.querySelector('.access-rule-card')
    );
    expect(list.callCount).to.equal(2);
    expect(
      page.shadowRoot!.querySelector('.access-rule-name')?.textContent
    ).to.equal('Current');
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
      preference: 'missing' | null | boolean = 'missing'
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

    describe('withdrawn route', () => {
      const url = gateway + '?range=7d#usage';
      let render: sinon.SinonSpy;

      async function visit(enabled: boolean): Promise<void> {
        choice = enabled;
        revealed = ['spend', 'flows'];
        version = 1;
        localStorage.setItem('accessToken', memberToken(version));
        history.replaceState({}, '', url);
        profileRead = fetchStub.withArgs('/api/v1/auth/users/me');
        profileRead.callsFake(async () =>
          json({ ...member, permissions: grant })
        );
        const outlet = await fixture(html`<main></main>`);
        router.setOutlet(outlet);
        await router.setRoutes([
          {
            path: '/console',
            component: 'console-shell',
            action: async () => {
              await prepareConsoleFrame();
            },
            children: [
              { path: 'cost/gateway', component: 'section' },
              { path: 'flows', component: 'article' },
            ],
          },
        ]);
        shell = outlet.querySelector<ConsoleShell>('console-shell')!;
        render = sinon.spy(router, 'render');
        expect(currentConsoleSession()?.enabled).to.equal(enabled);
      }

      afterEach(async () => {
        render?.restore();
        router.setOutlet(null);
        await router.setRoutes([], true);
        router.unsubscribe();
        router.location = null;
        expect(
          fetchStub
            .getCalls()
            .every(({ args }) => (args[1]?.method ?? 'GET') === 'GET')
        ).to.be.true;
      });

      for (const enabled of [false, true]) {
        it(`returns once on a verified grant (new frame ${enabled})`, async () => {
          await visit(enabled);
          const first = shell.querySelector('section')!;
          await renew(reduced);
          expect(shell.firstElementChild === first).to.be.true;
          expect(first.assignedSlot).to.be.null;
          await renew(undefined);
          expect(first.isConnected).to.be.false;
          expect(currentConsoleSession()).to.be.null;
          await renew(reduced);
          expect(shell.firstElementChild).to.be.null;
          expect(shell.shadowRoot!.querySelector('permission-denied')).to.exist;
          expect(render.callCount).to.equal(0);

          await renew(grant);
          await waitUntil(
            () => shell.querySelector('section'),
            'missing route'
          );
          const restored = shell.firstElementChild!;
          expect(restored === first).to.be.false;
          expect(restored.assignedSlot).to.exist;
          await renew(grant);
          expect(shell.firstElementChild === restored).to.be.true;
          expect(render.calledOnceWithExactly(url, { history: 'replace' })).to
            .be.true;
          expect(currentConsoleSession()?.enabled).to.equal(enabled);
        });
      }

      it('leaves a navigation waiting for the frame choice in charge', async () => {
        await visit(true);
        await renew(null);
        window.dispatchEvent(
          new StorageEvent('storage', { key: 'preloop.console.changed' })
        );
        let release!: (response: Response) => void;
        const path = '/api/v1/console/me';
        const choiceRead = fetchStub.withArgs(path);
        choiceRead.resetHistory();
        choiceRead.returns(
          new Promise<Response>((resolve) => (release = resolve))
        );
        const moving = router.render('/console/flows', { history: 'push' });
        await waitUntil(() => choiceRead.called);
        await renew(grant);
        release(consoleApi(path)!);
        await moving;
        expect(render.callCount).to.equal(1);
        expect(shell.firstElementChild?.localName).to.equal('article');
      });
    });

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

    it('rejects historical omission even on the first Classic read', async () => {
      localStorage.setItem('accessToken', memberToken(1));
      fetchStub
        .withArgs(sinon.match(/auth\/users\/me$/))
        .callsFake(async () => json(member));
      shell = await fixture<ConsoleShell>(
        html`<console-shell><div></div></console-shell>`
      );
      await consoleSessionReady();
      await shell.updateComplete;
      expect(shell.canRenderChildren()).to.be.false;
      expect(shell.firstElementChild).to.be.null;
      expect(matchesConsoleReader(await getUserProfile())).to.be.false;
      expect(currentConsoleSession()).to.be.null;
    });

    it('keeps explicit OSS null only until a list is established', async () => {
      await openFrame(null);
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

    function changedLogin(): string {
      return (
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
    }

    it('cannot keep the old grant on a failed renewal under another login', async () => {
      await openFrame(grant);
      profileRead.callsFake(async () => new Response(null, { status: 503 }));
      renewMember(changedLogin());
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

    it('rejects a previous login’s pending choice even for the same member', async () => {
      localStorage.setItem('accessToken', memberToken(1));
      let finish!: (response: Response) => void;
      const choiceRead = fetchStub
        .withArgs(sinon.match(/console\/me$/))
        .returns(new Promise<Response>((resolve) => (finish = resolve)));
      profileRead = fetchStub.withArgs(sinon.match(/auth\/users\/me$/));
      profileRead.callsFake(async () =>
        json({ ...member, permissions: grant })
      );
      shell = await fixture<ConsoleShell>(
        html`<console-shell><div></div></console-shell>`
      );
      await waitUntil(() => choiceRead.called);
      renewMember(changedLogin());
      finish(consoleApi('/api/v1/console/me')!);
      await consoleSessionReady();
      await shell.updateComplete;
      expect(shell.canRenderChildren()).to.be.false;
      expect(shell.firstElementChild).to.be.null;
      expect(currentConsoleSession()).to.be.null;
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
      // The link has a read of its own, which mounting does not wait for.
      await waitUntil(ciLink, 'CI identities link');
      const first = currentConsoleSession()!;
      first.waiting = 3;
      shell['_pendingApprovalsCount'] = 5;
      shell['_partialInbox'] = true;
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
      expect(shell['_pendingApprovalsCount']).to.equal(0);
      expect(shell['_partialInbox']).to.be.false;
      await renew(grant);
      expectCost(true);
      expect(next.cache.disposed).to.be.true;
    });

    it('retires the New scope on omission and observes recovery once after retries', async () => {
      await openFrame(null, true);
      const initial = currentConsoleSession()!;
      expect(initial.enabled).to.be.true;
      const child = shell.firstElementChild!;
      await renew(grant);
      const granted = currentConsoleSession()!;
      expect(initial.cache.disposed).to.be.true;
      expect(shell['_deniedPermissionForPath']('/console/spend')).to.be.null;
      await renew(grant);
      expect(currentConsoleSession()?.cache === granted.cache).to.be.true;
      expect(shell.firstElementChild === child).to.be.true;
      granted.waiting = 3;
      shell['_pendingApprovalsCount'] = 5;
      shell['_partialInbox'] = true;
      await renew(reduced);
      const restricted = currentConsoleSession()!;
      expect(granted.cache.disposed).to.be.true;
      expect(restricted.waiting).not.to.equal(3);
      expect(shell['_pendingApprovalsCount']).to.equal(0);
      expect(shell['_partialInbox']).to.be.false;
      expect(shell['_deniedPermissionForPath']('/console/spend')).to.equal(
        'view_cost'
      );
      await renew(undefined);
      expect(restricted.cache.disposed).to.be.true;
      expect(child.isConnected).to.be.false;
      expect(shell.canRenderChildren()).to.be.false;
      expect(shell['_scope']).to.equal('');
      expect(shell['_actionCache']).to.be.undefined;
      expect(currentConsoleSession()).to.be.null;

      for (const permissions of [null, reduced]) {
        const before = profileRead.callCount;
        profileRead.callsFake(async () => json({ ...member, permissions }));
        shell['_retryProfile']();
        await consoleSessionReady();
        await shell.updateComplete;
        expect(profileRead.callCount).to.equal(before + 1);
        expect(shell.canRenderChildren()).to.equal(permissions !== null);
      }
      const next = currentConsoleSession()!;
      expect(next.enabled).to.be.true;
      expect(next.permissions).to.eql(reduced);
      const reconcile = sinon.spy(
        shell as unknown as { _reconcileProfile: () => void },
        '_reconcileProfile'
      );
      try {
        await renew(grant);
        expect(reconcile.callCount).to.equal(1);
        expect(next.cache.disposed).to.be.true;
        expect(currentConsoleSession()?.permissions).to.eql(grant);
      } finally {
        reconcile.restore();
      }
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
          // The verified profile now precedes the choice and account label.
          await consoleSessionReady();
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
        person_id: 'person-1',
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

  for (const enabled of [false, true]) {
    it(`keeps the custom role in the live outlet only through a verified renewal (new frame ${enabled})`, async () => {
      const { RolesView } = await import('./settings/roles-view');
      choice = enabled;
      const path = enabled
        ? '/console/people/roles?editor=custom'
        : '/console/settings/roles';
      history.replaceState({}, '', path);
      localStorage.setItem('accessToken', memberToken(1));
      let permissions = ['view_users', 'view_tools'];
      fetchStub
        .withArgs('/api/v1/features')
        .callsFake(async () =>
          json({ plugins: [], features: { rbac: true, user_management: true } })
        );
      fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
        json({
          id: 'member',
          person_id: 'person',
          account_id: 'account',
          permissions,
        })
      );
      const catalog = fetchStub
        .withArgs('/api/v1/roles?include_permissions=true')
        .callsFake(async () =>
          json({
            can_manage: true,
            roles: [
              {
                id: 'one',
                name: 'Custom',
                is_system_role: false,
                permissions: ['view_tools'],
              },
            ],
            permissions: [{ name: 'view_tools', category: 'tools' }],
          })
        );
      const shell = await mount();
      const session = currentConsoleSession()!;
      expect(session.enabled).to.equal(enabled);
      const page = new RolesView();
      shell.replaceChildren(page);
      const root = page.shadowRoot!;
      await waitUntil(() => !!root.querySelector('[data-edit]'));
      root.querySelector<HTMLElement>('[data-edit]')!.click();
      await page.updateComplete;
      const name = root.querySelector<HTMLInputElement>('#name')!;
      name.value = 'Custom observer';
      name.focus();
      name.setSelectionRange(2, 6);
      renewMember(memberToken(2));
      await waitUntil(() => catalog.callCount === 2);
      await shell.updateComplete;
      await page.updateComplete;
      expect(currentConsoleSession()?.cache === session.cache).to.be.true;
      expect(root.activeElement === name).to.be.true;
      expect([
        name.value,
        name.selectionStart,
        name.selectionEnd,
      ]).to.deep.equal(['Custom observer', 2, 6]);
      permissions = [];
      renewMember(memberToken(3));
      await waitUntil(() => session.cache.disposed);
      await page.updateComplete;
      expect(root.querySelector('form')).to.equal(null);
    });
  }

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
    await openClassic(el);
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
      'first page warmed',
      { timeout: SLOW }
    );
  });

  for (const width of [820, 1200, 1440])
    it(`keeps Find in place as the account name arrives at ${width}`, async () => {
      await setViewport({ width, height: 900 });
      choice = true;
      const details = Promise.withResolvers<Response>();
      fetchStub
        .withArgs(
          sinon.match((url: unknown) =>
            String(url).endsWith('/account/details')
          )
        )
        .returns(details.promise);
      // The page does not wait for the name.
      const el = await mount();
      const root = el.shadowRoot!;
      const find = () => root.querySelector('console-find-dialog');
      await waitUntil(find);
      // Add shows while its actions load and takes room from Find. It has none
      // here, so it goes away again, whether or not the name has arrived.
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((call) => String(call.args[0]).endsWith('/api/v1/actions')) &&
          !root.querySelector('console-add-menu')!.pending,
        'Add settled'
      );
      await root.querySelector('console-add-menu')!.updateComplete;
      const before = find()!.getBoundingClientRect();
      const name = 'Example organization with a long account name';
      details.resolve(json({ id: 'account-1', organization_name: name }));
      await waitUntil(() =>
        root.querySelector('.frame-account')?.textContent?.includes(name)
      );
      const after = find()!.getBoundingClientRect();
      expect([after.left, after.width]).to.eql([before.left, before.width]);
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
    await openClassic(el);
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="frame-account"]')
    ).to.equal(null);
  });
});
