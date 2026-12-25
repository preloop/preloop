import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import {
  ASK_EVENT,
  askPreloopAgent,
  takePendingAsk,
} from '../../components/agent-ask';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';

import { invalidateApiCaches } from '../../api';
import { PENDING_APPROVALS_EVENT } from '../../components/console-header';
import { LOCATION_CHANGED, Router, router } from '../../router';
import { currentConsoleSession } from '../../console-session';
import { publishAttentionSummary } from '../../utils/attention-summary';
import { historyStateForNavigation } from '../../utils/in-app-history';
import { replaceListFilters } from '../../utils/list-filter-url';
import './console-shell';
import type { ConsoleShell } from './console-shell';
import { resetPricingContentForTests } from '../../utils/pricing-content';
import {
  getNavigation,
  isNewConsole,
  loadNavigation,
  prepareConsoleFrame,
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';

// The pricing content is read once per page; each test is a fresh page.
beforeEach(() => resetPricingContentForTests());

const membership = { id: 'member', account_id: 'account' };
const SIDEBAR_BREAKPOINT = 950;

function createMatchMediaStub(matches: boolean) {
  const listeners: Array<(e: MediaQueryListEvent) => void> = [];
  return {
    matches,
    addEventListener: sinon
      .stub()
      .callsFake((_type: string, fn: (e: MediaQueryListEvent) => void) => {
        listeners.push(fn);
      }),
    removeEventListener: sinon.stub(),
    dispatchChange: (m: boolean) => {
      listeners.forEach((fn) => fn({ matches: m } as MediaQueryListEvent));
    },
  };
}

describe('ConsoleShell', () => {
  let fetchStub: sinon.SinonStub;
  let matchMediaStub: sinon.SinonStub;

  beforeEach(() => {
    invalidateApiCaches();
    (window as any).BRAND_CONFIG = {
      name: 'Preloop',
      domain: 'preloop.ai',
      company: { legal_name: 'Preloop', address: '', city: '' },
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
    localStorage.setItem('accessToken', 'test-access-token');
    const mockMediaQuery = createMatchMediaStub(false); // desktop by default
    matchMediaStub = sinon
      .stub(window, 'matchMedia')
      .callsFake((query: string) => {
        if (query.includes(`${SIDEBAR_BREAKPOINT}`)) {
          return mockMediaQuery as unknown as MediaQueryList;
        }
        return {
          matches: false,
          addEventListener: () => {},
          removeEventListener: () => {},
        } as unknown as MediaQueryList;
      });
    fetchStub = sinon.stub(window, 'fetch');
    // Stub getFeatures (fetchPublic) and _checkTrackers (fetch with auth)
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/features')) {
        return new Response(
          JSON.stringify({
            plugins: [],
            features: { audit_logs: false },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/auth/users/me')) {
        // permissions: null => RBAC inactive, so nav stays unrestricted in tests
        return new Response(
          JSON.stringify({
            ...membership,
            username: 'test',
            email: 'test@example.com',
            email_verified: true,
            permissions: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/trackers')) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.startsWith('/api/v1/flows/executions')) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.startsWith('/api/v1/approval-requests')) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });

  afterEach(() => {
    fetchStub.restore();
    matchMediaStub?.restore();
    localStorage.clear();
    sessionStorage.removeItem('preloop:attention-summary');
    delete (window as any).BRAND_CONFIG;
    invalidateApiCaches();
  });

  it('keeps the deep link after preference failures until Retry succeeds', async () => {
    const start = location.href;
    history.replaceState(null, '', '/console/inbox?kind=approvals');
    resetConsolePreferencesForTest();
    localStorage.setItem(
      'preloop.console.frame',
      JSON.stringify({ owner: membership.id, new: true })
    );
    const choice = fetchStub.withArgs('/api/v1/console/me');
    choice.callsFake(async () => Response.json({}, { status: 503 }));
    try {
      const el = await fixture<ConsoleShell>(
        html`<console-shell></console-shell>`
      );
      await waitUntil(() =>
        el.shadowRoot?.querySelector('permission-denied,console-header')
      );
      const notice = el.shadowRoot!.querySelector('permission-denied');
      expect(el.canRenderChildren()).to.equal(false);
      expect(notice?.querySelector('a')?.href).to.equal(
        location.origin + '/console/inbox?kind=approvals&ui=classic'
      );
      expect(
        notice?.querySelector('a')?.hasAttribute('router-ignore')
      ).to.equal(true);
      expect(choice.callCount).to.equal(2);
      choice.callsFake(async () =>
        Response.json({
          scope: 'test',
          revision: '1',
          new_console: true,
          revealed: [],
          sections: {},
        })
      );
      fetchStub.withArgs('/api/v1/console/navigation').callsFake(async () =>
        Response.json({
          scope: 'test',
          permission_revision: 'p1',
          children: {},
          exists: {},
          sections: [],
        })
      );
      notice!.shadowRoot!.querySelector('sl-button')!.click();
      await waitUntil(() => el.canRenderChildren() && !!getNavigation());
      expect(location.pathname + location.search).to.equal(
        '/console/inbox?kind=approvals'
      );
    } finally {
      history.replaceState(null, '', start);
      resetConsolePreferencesForTest();
    }
  });

  for (const works of [true, false])
    it(`opens New for the visit when the choice cannot be read: ${works}`, async () => {
      const start = location.href;
      history.replaceState(null, '', '/console/inbox');
      resetConsolePreferencesForTest();
      fetchStub
        .withArgs('/api/v1/console/me')
        .callsFake(async () => Response.json({}, { status: 503 }));
      const navigation = fetchStub.withArgs('/api/v1/console/navigation');
      navigation.callsFake(async () =>
        works
          ? Response.json({
              scope: 'test',
              permission_revision: 'p1',
              children: {},
              exists: {},
              sections: [],
            })
          : Response.json({}, { status: 503 })
      );
      try {
        const el = await fixture<ConsoleShell>(
          html`<console-shell></console-shell>`
        );
        const button = (): HTMLElement | null =>
          el.shadowRoot!.querySelector('permission-denied > sl-button');
        await waitUntil(button);
        button()!.click();
        if (works) {
          await waitUntil(() => el.canRenderChildren() && isNewConsole());
          expect(localStorage.getItem('preloop.console.frame')).to.equal(null);
        } else {
          await waitUntil(() => (el as any)._openNewFailed);
          await el.updateComplete;
          expect(button()).to.exist;
          expect(isNewConsole()).to.equal(false);
          expect(
            (el.shadowRoot!.querySelector('permission-denied') as any).message
          ).to.contain('could not load either');
        }
      } finally {
        history.replaceState(null, '', start);
        resetConsolePreferencesForTest();
      }
    });

  it('clears the document title synchronously when replacing the identity', async () => {
    const el = await fixture<ConsoleShell>(
      html`<console-shell></console-shell>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('console-header'));
    const previous = document.title;
    try {
      document.title = 'Session label';
      window.dispatchEvent(
        new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
      );
      expect(document.title).to.equal('Session label');
      window.dispatchEvent(new Event('auth-change'));
      expect(document.title).to.equal('Console · Preloop');
      document.title = 'Another session';
      localStorage.removeItem('accessToken');
      window.dispatchEvent(new Event('auth-change'));
      expect(document.title).to.equal('Console · Preloop');
    } finally {
      document.title = previous;
    }
  });

  it('drops an Ask still waiting for the panel when the identity changes', async () => {
    const el = await fixture<ConsoleShell>(
      html`<console-shell></console-shell>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('console-header'));
    // No panel has mounted yet: the Ask waits in the pending slot.
    const hold = (e: Event) => e.stopImmediatePropagation();
    window.addEventListener(ASK_EVENT, hold, { capture: true });
    try {
      askPreloopAgent({ text: 'Earlier words', fresh: true, scope: 'a:p' });
      window.dispatchEvent(
        new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
      );
      // A token refresh keeps the same person: the Ask still waits.
      expect(takePendingAsk('a:p')?.text).to.equal('Earlier words');
      askPreloopAgent({ text: 'Earlier words', fresh: true, scope: 'a:p' });
      window.dispatchEvent(new Event('auth-change'));
      expect(takePendingAsk('a:p')).to.equal(null);
    } finally {
      window.removeEventListener(ASK_EVENT, hold, { capture: true });
    }
  });

  it('gives Overview sole ownership of Attention and restores header links elsewhere', async () => {
    const el = await fixture<ConsoleShell>(
      html`<console-shell></console-shell>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('console-header'));
    el['_currentPath'] = '/console/';
    await el.updateComplete;
    const header = el.shadowRoot!.querySelector('console-header')!;
    const link = header.shadowRoot!.querySelector(
      'a[href="/console/attention"]'
    )!;
    expect(getComputedStyle(link).display).to.equal('none');
    el['_currentPath'] = '/console/agents';
    await el.updateComplete;
    expect(getComputedStyle(link).display).not.to.equal('none');
  });

  it('pauses advisory polls while hidden and catches up on return', async () => {
    const clock = sinon.useFakeTimers({
      toFake: ['setInterval', 'clearInterval'],
    });
    const visibility = sinon.stub(document, 'visibilityState');
    const paths = [
      '/runner-notices',
      '/runner-compliance/me',
      '/approval-bypasses/status',
    ];
    const reads = (): number[] =>
      paths.map(
        (path) =>
          fetchStub
            .getCalls()
            .filter((call) => String(call.args[0]).endsWith(path)).length
      );
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/features'))
        return Response.json({
          features: { runner_sharing: true, runner_requirement_policy: true },
        });
      if (url.endsWith('/users/me'))
        return Response.json({ ...membership, permissions: null });
      return Response.json([]);
    });
    try {
      visibility.get(() => 'visible');
      const el = await fixture<ConsoleShell>(
        html`<console-shell></console-shell>`
      );
      await waitUntil(() => reads().every((count) => count > 0));
      fetchStub.resetHistory();
      visibility.get(() => 'hidden');
      document.dispatchEvent(new Event('visibilitychange'));
      await clock.tickAsync(61000);
      expect(reads()).to.deep.equal([0, 0, 0]);
      visibility.get(() => 'visible');
      document.dispatchEvent(new Event('visibilitychange'));
      await waitUntil(() => reads().every((count) => count > 0));
      expect(reads()).to.deep.equal([1, 1, 1]);
      el.remove();
      fetchStub.resetHistory();
      document.dispatchEvent(new Event('visibilitychange'));
      await clock.tickAsync(61000);
      expect(reads()).to.deep.equal([0, 0, 0]);
    } finally {
      visibility.restore();
      clock.restore();
    }
  });

  describe('one scroller', () => {
    // Overview, Audit and Spend scrolled to the end lifted the whole shell
    // and left a blank band under it: the hidden status region a view
    // appends after its content was absolutely positioned against the
    // document, so it extended the page behind the shell's own scroller.
    let bodyMargin = '';
    beforeEach(() => {
      // As main.css does for the app; the test page keeps the UA margin.
      bodyMargin = document.body.style.margin;
      document.body.style.margin = '0';
    });
    afterEach(() => {
      document.body.style.margin = bodyMargin;
      window.scrollTo(0, 0);
    });

    it('keeps the document exactly one window tall and reaches the last row', async () => {
      const el = (await fixture(
        html`<console-shell
          ><div class="tall-view">
            <div style="height: 4000px">rows</div>
            <div class="last-row" style="height: 40px">last</div>
            <span
              style="position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)"
              >Overview ready.</span
            >
          </div></console-shell
        >`
      )) as ConsoleShell;
      await waitUntil(
        () => el.shadowRoot?.querySelector('.main-content slot') != null,
        'the view outlet did not render'
      );
      await el.updateComplete;
      const main = el.shadowRoot!.querySelector('.main-content') as HTMLElement;

      main.scrollTop = main.scrollHeight;
      window.scrollTo(0, document.documentElement.scrollHeight);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      expect(document.documentElement.scrollHeight).to.equal(
        window.innerHeight
      );
      expect(window.scrollY).to.equal(0);
      expect(main.scrollHeight).to.be.greaterThan(main.clientHeight);
      const last = el.querySelector('.last-row') as HTMLElement;
      const lastBox = last.getBoundingClientRect();
      const mainBox = main.getBoundingClientRect();
      expect(lastBox.bottom).to.be.at.most(mainBox.bottom + 1);
      expect(lastBox.top).to.be.at.least(mainBox.top);
      expect(Math.round(mainBox.bottom)).to.equal(window.innerHeight);
    });
  });

  describe('window chrome', () => {
    it('drops the sidebar, the header and the bell for ?window=1', async () => {
      const originalUrl = window.location.pathname + window.location.search;
      window.history.replaceState(
        {},
        '',
        '/console/agents/agent-1/talk?window=1'
      );
      try {
        const el = (await fixture(
          html`<console-shell></console-shell>`
        )) as ConsoleShell;
        await waitUntil(
          () => el.shadowRoot?.querySelector('.console-container') !== null,
          'Console container did not render'
        );

        expect(el.shadowRoot!.querySelector('.sidebar-wrapper')).to.not.exist;
        expect(el.shadowRoot!.querySelector('console-header')).to.not.exist;
        expect(el.shadowRoot!.querySelector('approval-bypass-banner')).to.not
          .exist;
        expect(el.shadowRoot!.querySelector('usage-nudge-banner')).to.not.exist;
        // The popup content is the only row and it fills the window.
        expect(el.shadowRoot!.querySelector('.main-view.window-mode')).to.exist;
        expect(el.shadowRoot!.querySelector('.main-content.full-bleed')).to
          .exist;
        // Dialogs centre on the window, not on a sidebar that is not there.
        expect(el.style.getPropertyValue('--console-main-offset')).to.equal(
          '0px'
        );
      } finally {
        window.history.replaceState({}, '', originalUrl);
      }
    });

    it('keeps the full chrome on the same route without the flag', async () => {
      const originalUrl = window.location.pathname + window.location.search;
      window.history.replaceState({}, '', '/console/agents/agent-1/talk');
      try {
        const el = (await fixture(
          html`<console-shell></console-shell>`
        )) as ConsoleShell;
        await waitUntil(
          () => el.shadowRoot?.querySelector('console-header') !== null,
          'Header did not render'
        );
        expect(el.shadowRoot!.querySelector('.sidebar-wrapper')).to.exist;
        // Usage sits with the other banners under the header. It paints
        // nothing of its own until the endpoint answers with a limit.
        expect(el.shadowRoot!.querySelector('usage-nudge-banner')).to.exist;
      } finally {
        window.history.replaceState({}, '', originalUrl);
      }
    });
  });

  it('renders the component', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () => el.shadowRoot?.querySelector('.console-container') !== null,
      'Console container did not render'
    );

    expect(el).to.exist;
    expect(el.shadowRoot).to.exist;
  });

  it('has navigation sidebar structure', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () => el.shadowRoot?.querySelector('nav') !== null,
      'Navigation did not render'
    );

    const sidebar = el.shadowRoot?.querySelector('.sidebar');
    expect(sidebar).to.exist;
    expect(sidebar?.tagName).to.equal('NAV');
    expect(sidebar?.getAttribute('aria-label')).to.equal('Console navigation');
  });

  it('stacks the kill-switch banner above the bypass banner', async () => {
    // A halted account is the most severe governance state, so it reads
    // first when both are active.
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(() => el.shadowRoot!.querySelector('kill-switch-banner'));
    const order = Array.from(
      el.shadowRoot!.querySelectorAll(
        'kill-switch-banner, approval-bypass-banner, usage-nudge-banner'
      )
    ).map((node) => node.localName);
    expect(order).to.eql([
      'kill-switch-banner',
      'approval-bypass-banner',
      'usage-nudge-banner',
    ]);
  });

  it('has main view with header and content area', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () => el.shadowRoot?.querySelector('.main-view') !== null,
      'Main view did not render'
    );

    const mainView = el.shadowRoot?.querySelector('.main-view');
    expect(mainView).to.exist;

    const header = el.shadowRoot?.querySelector('console-header');
    expect(header).to.exist;

    const mainContent = el.shadowRoot?.querySelector('.main-content');
    expect(mainContent).to.exist;
  });

  it('publishes the content offset so dialogs centre on the page, not the window', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () => el.shadowRoot?.querySelector('.main-view') !== null,
      'Main view did not render'
    );

    // Desktop: the sidebar takes 250px out of the window, so a dialog that
    // centres on the window sits 125px left of the content it belongs to.
    expect(el.style.getPropertyValue('--console-main-offset')).to.equal(
      '250px'
    );

    // Closing the sidebar gives the content the full window back.
    (el as any)._sidebarOpen = false;
    await el.updateComplete;
    expect(el.style.getPropertyValue('--console-main-offset')).to.equal('0px');
  });

  it('stops offsetting dialogs when the sidebar overlays the page', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () => el.shadowRoot?.querySelector('.main-view') !== null,
      'Main view did not render'
    );

    (el as any)._isMobile = true;
    (el as any)._sidebarOpen = true;
    await el.updateComplete;

    // On a phone the sidebar floats above the page instead of beside it.
    expect(el.style.getPropertyValue('--console-main-offset')).to.equal('0px');
  });

  it('paints the page from the ladder and sets the compact type scale', async () => {
    // The ladder sheet is loaded by main.css, not by the test page, so pin
    // the rung to a sentinel colour: if the rule stops reading the token the
    // computed colour stops matching. Naming a neutral step here instead is
    // exactly the bug wave 4 removed, because that step inverts in dark.
    document.documentElement.style.setProperty(
      '--console-page',
      'rgb(1, 2, 3)'
    );

    try {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () => el.shadowRoot?.querySelector('.main-content') !== null,
        'Main content did not render'
      );

      const mainContent = el.shadowRoot?.querySelector(
        '.main-content'
      ) as HTMLElement;
      const styles = getComputedStyle(mainContent);

      expect(styles.backgroundColor).to.equal('rgb(1, 2, 3)');
      expect(styles.fontSize).to.equal('14px');
      expect(styles.fontVariantNumeric).to.contain('tabular-nums');
    } finally {
      document.documentElement.style.removeProperty('--console-page');
    }
  });

  it('scrolls the sidebar menu so Settings stays reachable', async () => {
    await setViewport({ width: 1200, height: 600 });
    const el = (await fixture(
      html`<console-shell style="height: 220px"></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () =>
        el.shadowRoot?.querySelector(
          'a[href="/console/settings/notification-preferences"]'
        ) !== null,
      'Settings links did not render'
    );

    const settings = Array.from(
      el.shadowRoot!.querySelectorAll('details.nav-section')
    ).find(
      (section) =>
        section.querySelector('summary .sidebar-label')?.textContent?.trim() ===
        'Settings'
    ) as HTMLDetailsElement;
    settings.open = true;
    await el.updateComplete;

    const menu = el.shadowRoot!.querySelector(
      '#console-nav > ul.nav-list'
    ) as HTMLElement;
    const link = el.shadowRoot!.querySelector(
      'a[href="/console/settings/notification-preferences"]'
    ) as HTMLElement;
    const menuStyle = getComputedStyle(menu);

    expect(menuStyle.overflowY).to.equal('auto');
    expect(menu.scrollHeight).to.be.greaterThan(menu.clientHeight);

    const box = () => menu.getBoundingClientRect();
    expect(link.getBoundingClientRect().bottom).to.be.greaterThan(box().bottom);

    menu.scrollTop = menu.scrollHeight;
    const visible = link.getBoundingClientRect();
    expect(visible.top).to.be.at.least(box().top - 1);
    expect(visible.bottom).to.be.at.most(box().bottom + 1);

    const page = el.shadowRoot!.querySelector('.main-content') as HTMLElement;
    expect(getComputedStyle(page).overflowY).to.equal('auto');
  });

  it('puts the sidebar on the card rung, hairline away from the page', async () => {
    document.documentElement.style.setProperty(
      '--console-surface',
      'rgb(7, 8, 9)'
    );
    document.documentElement.style.setProperty(
      '--console-hairline',
      'rgb(10, 11, 12)'
    );

    try {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () => el.shadowRoot?.querySelector('.sidebar') !== null,
        'Sidebar did not render'
      );

      const sidebar = el.shadowRoot?.querySelector('.sidebar') as HTMLElement;
      const styles = getComputedStyle(sidebar);

      // Sidebar and cards share one rung; a hairline, not a second gray
      // step, is what separates it from the page.
      expect(styles.backgroundColor).to.equal('rgb(7, 8, 9)');
      expect(styles.borderRightColor).to.equal('rgb(10, 11, 12)');
      expect(styles.borderRightWidth).to.equal('1px');
    } finally {
      document.documentElement.style.removeProperty('--console-surface');
      document.documentElement.style.removeProperty('--console-hairline');
    }
  });

  it('marks the active nav item with a rule and colour, not bold', async () => {
    const originalPath = window.location.pathname;
    window.history.replaceState({}, '', '/console/tools');
    document.documentElement.style.setProperty(
      '--console-link-color',
      'rgb(4, 5, 6)'
    );

    try {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () =>
          el.shadowRoot?.querySelector(
            'a.sidebar-link.active[href="/console/tools"]'
          ) !== null,
        'Active tools link did not render'
      );

      const link = el.shadowRoot?.querySelector(
        'a.sidebar-link.active[href="/console/tools"]'
      ) as HTMLElement;
      const styles = getComputedStyle(link);
      // A 3px primary rule and a primary label carry "you are here"; weight
      // stays at 600 so the nav does not shout.
      expect(styles.borderLeftWidth).to.equal('3px');
      expect(styles.borderLeftColor).to.equal('rgb(4, 5, 6)');

      const label = link.querySelector('.sidebar-label') as HTMLElement;
      const labelStyles = getComputedStyle(label);
      expect(labelStyles.fontWeight).to.equal('600');
      expect(labelStyles.fontSize).to.equal('14px');
    } finally {
      document.documentElement.style.removeProperty('--console-link-color');
      window.history.replaceState({}, '', originalPath);
    }
  });

  it('highlights the active sidebar section for the current route', async () => {
    const originalPath = window.location.pathname;
    window.history.replaceState({}, '', '/console/tools');

    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () =>
        el.shadowRoot?.querySelector(
          'a.sidebar-link.active[href="/console/tools"]'
        ) !== null,
      'Active tools link did not render'
    );

    const toolsLink = el.shadowRoot?.querySelector(
      'a.sidebar-link.active[href="/console/tools"]'
    );
    expect(toolsLink?.getAttribute('aria-current')).to.equal('page');

    const overviewLink = el.shadowRoot?.querySelector(
      'a.sidebar-link[href="/console"]'
    );
    expect(overviewLink?.classList.contains('active')).to.be.false;

    window.history.replaceState({}, '', originalPath);
  });

  for (const [enabled, permissions, shown] of [
    [true, ['view_cost'], true],
    [true, ['view_policies'], true],
    [true, [], false],
    [false, ['view_policies'], false],
  ] as [boolean, string[], boolean][]) {
    it(`gates Governance navigation (plugin ${enabled}, permissions ${permissions.join(',')})`, async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = String(input);
        const body = url.endsWith('/features')
          ? { features: { governance_review: enabled }, plugins: [] }
          : url.endsWith('/users/me')
            ? {
                ...membership,
                username: 'jane',
                email: 'jane@example.com',
                email_verified: true,
                permissions,
              }
            : {};
        return new Response(JSON.stringify(body), {
          headers: { 'Content-Type': 'application/json' },
        });
      });
      const el = await fixture<ConsoleShell>(
        html`<console-shell></console-shell>`
      );
      await waitUntil(
        () =>
          (el as unknown as { _featuresLoaded: boolean })._featuresLoaded &&
          (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded
      );
      await el.updateComplete;
      const link = el.shadowRoot!.querySelector(
        'a[href="/console/governance"]'
      );
      expect(!!link).to.equal(shown);
      if (link) {
        // The weekly review looks back at what happened, so it lives in Audit.
        expect(link.textContent!.trim()).to.equal('Weekly review');
        const group = link.closest('details.nav-section');
        expect(group?.querySelector('summary')?.textContent).to.contain(
          'Audit'
        );
      }
    });
  }

  it('opens the Audit group on the weekly review page', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.endsWith('/features')
        ? { features: { governance_review: true }, plugins: [] }
        : url.endsWith('/users/me')
          ? {
              ...membership,
              username: 'jane',
              email: 'jane@example.com',
              email_verified: true,
              permissions: ['view_policies'],
            }
          : {};
      return new Response(JSON.stringify(body), {
        headers: { 'Content-Type': 'application/json' },
      });
    });
    window.history.pushState({}, '', '/console/governance');
    try {
      const el = await fixture<ConsoleShell>(
        html`<console-shell></console-shell>`
      );
      await waitUntil(
        () =>
          (el as unknown as { _featuresLoaded: boolean })._featuresLoaded &&
          (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded
      );
      await el.updateComplete;
      const link = el.shadowRoot!.querySelector(
        'a[href="/console/governance"]'
      );
      const group = link?.closest('details.nav-section') as HTMLDetailsElement;
      expect(group?.open).to.equal(true);
    } finally {
      window.history.pushState({}, '', '/');
    }
  });

  it('hides permission-gated links while the profile is unknown (fails closed)', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/users/me')) {
        return new Response('boom', { status: 500 });
      }
      const body = url.endsWith('/features')
        ? { features: {}, plugins: [] }
        : {};
      return new Response(JSON.stringify(body), {
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const el = await fixture<ConsoleShell>(
      html`<console-shell></console-shell>`
    );
    // Before the profile answers: nothing gated is offered.
    expect(el.shadowRoot?.querySelector('a[href="/console/audit"]')).to.not
      .exist;
    await waitUntil(
      () =>
        (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded
    );
    await el.updateComplete;
    // A missing profile must not expose the frame or start a hidden page.
    expect(el.shadowRoot?.querySelector('a[href="/console/agents"]')).to.not
      .exist;
    expect(el.shadowRoot?.querySelector('nav,slot,console-header')).not.to
      .exist;
    expect(el.shadowRoot?.querySelector('permission-denied')).to.exist;
  });

  for (const [status, title] of [
    [403, 'Permission required'],
    [500, 'Navigation could not load'],
  ] as const) {
    it(`shows Checking access on Start until the profile returns ${status}`, async () => {
      const previous = location.href;
      history.replaceState(history.state, '', '/console/start');
      try {
        fetchStub.withArgs('/api/v1/console/me').resolves(
          Response.json({
            scope: 'test',
            revision: '1',
            new_console: true,
            revealed: [],
            sections: {},
          })
        );
        const mask = { scope: 'test', children: {}, exists: {}, sections: [] };
        const nav = fetchStub.withArgs('/api/v1/console/navigation');
        nav.resolves(Response.json({ ...mask, permission_revision: 'p1' }));
        const shell = await fixture<ConsoleShell>(
          html`<console-shell></console-shell>`
        );
        await waitUntil(() => getNavigation()?.permission_revision === 'p1');
        const root = shell.shadowRoot!;
        let release!: (response: Response) => void;
        const pending = new Promise<Response>((resolve) => (release = resolve));
        fetchStub.withArgs('/api/v1/auth/users/me').returns(pending);
        nav.resolves(Response.json({ ...mask, permission_revision: 'p2' }));
        await loadNavigation();
        await shell.updateComplete;
        expect(shell.canRenderChildren()).to.be.false;
        expect(root.querySelector('slot, console-header, permission-denied')).to
          .be.null;
        expect(
          root.querySelector('[role="status"]')?.textContent?.trim()
        ).to.equal('Checking access…');

        release(Response.json({}, { status }));
        await waitUntil(() => root.querySelector('permission-denied'));
        const notice = root.querySelector('permission-denied')!;
        expect(notice.title).to.equal(title);
        expect(notice.shadowRoot?.textContent).to.contain('Retry');
        expect(shell.canRenderChildren()).to.be.false;
      } finally {
        history.replaceState(history.state, '', previous);
      }
    });
  }

  describe("the person's access before another page", () => {
    const query = { resource: 'spend.example' };
    let previous: string;
    let clock: sinon.SinonStub | undefined;
    let nav: sinon.SinonStub;
    const mask = { scope: 'test', children: {}, exists: {}, sections: [] };
    const open = async () => {
      previous = location.href;
      history.replaceState(history.state, '', '/console/start');
      fetchStub.withArgs('/api/v1/console/me').callsFake(async () =>
        Response.json({
          scope: 'test',
          revision: '1',
          new_console: true,
          revealed: [],
          sections: {},
        })
      );
      nav = fetchStub.withArgs('/api/v1/console/navigation');
      nav.callsFake(async () =>
        Response.json({ ...mask, permission_revision: 'p1' })
      );
      await fixture<ConsoleShell>(html`<console-shell></console-shell>`);
      await waitUntil(
        () =>
          getNavigation()?.permission_revision === 'p1' &&
          currentConsoleSession()
      );
      const { cache } = currentConsoleSession()!;
      await cache.read(query, async () => '$1,240').refresh;
      expect(cache.read(query, async () => '$1,240').hit?.value).to.equal(
        '$1,240'
      );
      const now = Date.now();
      clock = sinon.stub(Date, 'now').callsFake(() => now + 60_000);
      return cache;
    };
    const kept = () =>
      currentConsoleSession()?.cache.read(query, async () => 'live').hit;
    afterEach(() => {
      clock?.restore();
      clock = undefined;
      history.replaceState(history.state, '', previous);
      resetConsolePreferencesForTest();
    });

    it('applies a lower role on the next page', async () => {
      const cache = await open();
      nav.callsFake(async () =>
        Response.json({ ...mask, permission_revision: 'p2' })
      );
      await router.beforePage!();
      expect(cache.disposed).to.equal(true);
      expect(kept()).to.equal(undefined);
    });

    it('asks once and changes nothing for the same access', async () => {
      const cache = await open();
      const reads = nav.callCount;
      await router.beforePage!();
      expect(nav.callCount).to.equal(reads + 1);
      expect(cache.disposed).to.equal(false);
      expect(kept()?.value).to.equal('$1,240');
      expect(router.beforePage!()).to.equal(undefined);
      expect(nav.callCount).to.equal(reads + 1);
    });

    it('reads the page anew without an answer in time', async () => {
      const cache = await open();
      nav.callsFake(() => new Promise<Response>(() => {}));
      await router.beforePage!();
      expect(cache.disposed).to.equal(false);
      expect(kept()).to.equal(undefined);
    });

    it('changes nothing when the read fails', async () => {
      await open();
      nav.callsFake(async () => Response.json({}, { status: 503 }));
      await router.beforePage!();
      expect(kept()?.value).to.equal('$1,240');
    });
  });

  it('shows the account menu after the first read of the accounts fails', async () => {
    const previous = location.href;
    history.replaceState(history.state, '', '/console/start');
    resetConsolePreferencesForTest();
    fetchStub.withArgs('/api/v1/console/me').callsFake(async () =>
      Response.json({
        scope: 'test',
        revision: '1',
        new_console: true,
        revealed: [],
        sections: {},
      })
    );
    fetchStub.withArgs('/api/v1/console/navigation').callsFake(async () =>
      Response.json({
        scope: 'test',
        permission_revision: 'p1',
        children: {},
        exists: {},
        sections: [],
      })
    );
    fetchStub
      .withArgs('/api/v1/features')
      .callsFake(async () =>
        Response.json({ plugins: [], features: { multi_account: true } })
      );
    const accounts = fetchStub.withArgs('/api/v1/me/memberships');
    accounts.callsFake(async () =>
      accounts.callCount < 2
        ? Response.json({}, { status: 500 })
        : Response.json([
            {
              account_id: membership.account_id,
              account_name: 'Parent account',
            },
            {
              account_id: 'child',
              account_name: 'Child account',
              parent_account_id: membership.account_id,
            },
          ])
    );
    try {
      const el = await fixture<ConsoleShell>(
        html`<console-shell></console-shell>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelector('[data-testid=frame-account]'));
      expect(root.querySelector('account-switcher')).to.equal(null);
      await waitUntil(
        () =>
          root
            .querySelector('account-switcher')
            ?.shadowRoot?.querySelector('[data-testid=account-trigger]')
            ?.textContent?.includes('Parent account'),
        'the menu never came back',
        { timeout: 5000 }
      );
      expect(root.querySelector('[data-testid=frame-account]')).to.equal(null);
    } finally {
      history.replaceState(history.state, '', previous);
      resetConsolePreferencesForTest();
    }
  });

  it('has sidebar menu with Overview and Tools links', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () =>
        (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded &&
        el.shadowRoot?.querySelector('#console-nav > ul') !== null,
      'Sidebar menu did not render'
    );

    expect(el.shadowRoot?.querySelector('#console-nav')?.tagName).to.equal(
      'NAV'
    );
    expect(el.shadowRoot?.querySelector('sl-menu, sl-menu-item')).to.equal(
      null
    );
    const overviewLink = el.shadowRoot?.querySelector('a[href="/console"]');
    expect(overviewLink).to.exist;

    const toolsLink = el.shadowRoot?.querySelector('a[href="/console/tools"]');
    expect(toolsLink).to.exist;
  });

  it('lists Models before Tools in the sidebar', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('a[href="/console/ai-models"]') !== null,
      'Sidebar models link did not render'
    );

    const hrefs = Array.from(
      el.shadowRoot?.querySelectorAll('a.sidebar-link') ?? []
    ).map((link) => link.getAttribute('href'));
    const models = hrefs.indexOf('/console/ai-models');
    const tools = hrefs.indexOf('/console/tools');
    expect(models, 'models link is in the sidebar').to.be.greaterThan(-1);
    expect(tools, 'tools link is in the sidebar').to.be.greaterThan(-1);
    // Models is the everyday destination; Tools (and Policies under it) is
    // configuration, so it reads after Models.
    expect(models).to.be.lessThan(tools);
  });

  it('reaches the personal settings pages from the sidebar', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () => el.shadowRoot?.querySelector('a[href="/console/tools"]') !== null,
      'Sidebar did not render'
    );

    const hrefs = Array.from(
      el.shadowRoot?.querySelectorAll('a.sidebar-link') ?? []
    ).map((link) => link.getAttribute('href'));
    // These four had routes and a place in the avatar menu, but no way in
    // from the sidebar.
    expect(hrefs).to.include('/console/settings/profile');
    expect(hrefs).to.include('/console/settings/security');
    expect(hrefs).to.include('/console/settings/appearance');
    expect(hrefs).to.include('/console/settings/notification-preferences');
  });

  describe('Policies preview gate', () => {
    /** Re-stub fetch with a chosen policies_console flag and superuser bit. */
    function stubShell(
      opts: {
        policiesConsole?: boolean;
        isSuperuser?: boolean;
        newConsole?: boolean;
      } = {}
    ) {
      invalidateApiCaches();
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (opts.newConsole && url.endsWith('/console/me'))
          return Response.json({
            scope: 'test',
            revision: '1',
            new_console: true,
            revealed: [],
            sections: {},
          });
        if (url.endsWith('/api/v1/features')) {
          return new Response(
            JSON.stringify({
              plugins: [],
              features: {
                audit_logs: false,
                policies_console: opts.policiesConsole === true,
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.endsWith('/api/v1/auth/users/me')) {
          return new Response(
            JSON.stringify({
              ...membership,
              username: 'test',
              email: 'test@example.com',
              email_verified: true,
              is_superuser: opts.isSuperuser === true,
              permissions: null,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    }

    async function mountShell() {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      // The nav renders before /features resolves, so wait for the load to
      // finish rather than for a link that is always present.
      await waitUntil(
        () =>
          (el as unknown as { _featuresLoaded: boolean })._featuresLoaded &&
          (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded,
        'Features and permissions did not load'
      );
      await el.updateComplete;
      return el;
    }

    it('hides the Rules link when the flag is off', async () => {
      stubShell();
      const el = await mountShell();

      expect(el.shadowRoot?.querySelector('a[href="/console/policies"]')).to.not
        .exist;
    });

    it('shows the Rules link when policies_console is on', async () => {
      stubShell({ policiesConsole: true });
      const el = await mountShell();

      const policiesLink = el.shadowRoot?.querySelector(
        'a[href="/console/policies"]'
      );
      expect(policiesLink).to.exist;
      expect(policiesLink?.textContent).to.contain('Rules');
    });

    it('shows the Rules link to an instance admin with the flag off', async () => {
      stubShell({ isSuperuser: true });
      const el = await mountShell();

      expect(el.shadowRoot?.querySelector('a[href="/console/policies"]')).to
        .exist;
    });

    it('renders permission-denied on a direct /console/policies URL when hidden', async () => {
      const originalPath = window.location.pathname;
      window.history.replaceState({}, '', '/console/policies');
      stubShell();

      const el = await mountShell();

      expect(el.shadowRoot?.querySelector('permission-denied')).to.exist;
      expect(el.shadowRoot?.querySelector('.main-content slot')).to.not.exist;

      window.history.replaceState({}, '', originalPath);
    });

    it('does not load a Rules review behind a feature denial', async () => {
      await import('./policies-view');
      const original = location.href;
      try {
        history.replaceState(null, '', '/console/rules?proposal=example');
        stubShell({ newConsole: true });
        const el = await mountShell();
        const { currentConsoleSession } = await import('../../console-session');
        expect(currentConsoleSession()?.enabled).to.be.true;
        const page = document.createElement('policies-view');
        el.append(page);
        await page.updateComplete;
        expect(page.shadowRoot?.querySelector('policy-proposals')).not.to.exist;
        expect(el.shadowRoot?.querySelector('permission-denied')).to.exist;
        expect(page.shadowRoot?.querySelector('rule-directory')).not.to.exist;
        expect(
          fetchStub
            .getCalls()
            .some((call) =>
              String(call.args[0]).includes('/policies/proposals')
            )
        ).to.be.false;
      } finally {
        resetConsolePreferencesForTest();
        history.replaceState(null, '', original);
      }
    });

    it('never assigns the routed child on a denied path', async () => {
      // B-P1: the shell used to keep the outlet slot while it renders
      // permission-denied, so the routed view painted behind the refusal.
      const originalPath = window.location.pathname;
      window.history.replaceState({}, '', '/console/policies');
      stubShell();

      const el = (await fixture(
        html`<console-shell><div id="routed-view">rules</div></console-shell>`
      )) as ConsoleShell;
      await waitUntil(
        () =>
          (el as unknown as { _featuresLoaded: boolean })._featuresLoaded &&
          (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded,
        'Features and permissions did not load'
      );
      await el.updateComplete;

      const child = el.querySelector('#routed-view') as HTMLElement;
      expect(child).to.exist;
      expect(child.assignedSlot).to.equal(null);
      expect(child.getClientRects().length).to.equal(0);
      expect(el.shadowRoot?.querySelector('permission-denied')).to.exist;

      window.history.replaceState({}, '', originalPath);
    });

    it('holds the outlet back until permissions have loaded', async () => {
      // Permissions in flight is not "allowed": the slot must not render
      // before the shell knows, or a gated view mounts and fetches first.
      const originalPath = window.location.pathname;
      window.history.replaceState({}, '', '/console/policies');
      stubShell();

      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await waitUntil(() => el.shadowRoot!.querySelector('.main-content'));
      (el as unknown as { _featuresLoaded: boolean })._featuresLoaded = false;
      (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded =
        false;
      el.requestUpdate();
      await el.updateComplete;

      expect(el.shadowRoot?.querySelector('.main-content slot')).to.not.exist;
      expect(el.shadowRoot?.querySelector('permission-denied')).to.not.exist;

      window.history.replaceState({}, '', originalPath);
    });

    it('renders the page on a direct URL when the flag is on', async () => {
      const originalPath = window.location.pathname;
      window.history.replaceState({}, '', '/console/policies');
      stubShell({ policiesConsole: true });

      const el = await mountShell();

      expect(el.shadowRoot?.querySelector('permission-denied')).to.not.exist;

      window.history.replaceState({}, '', originalPath);
    });
  });

  it('opens the explorer from Sessions and keeps an Audit shortcut', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('a[href="/console/runtime-sessions"]') !==
        null,
      'Sessions link did not render'
    );

    const approvals = el.shadowRoot?.querySelector(
      'a[href="/console/approvals"]'
    );
    const sessions = el.shadowRoot?.querySelector(
      'a[href="/console/runtime-sessions"]'
    );
    const audit = approvals?.closest('details.nav-section');
    expect(audit?.textContent).to.contain('Audit');
    expect(sessions?.closest('details.nav-section')).to.equal(null);
    expect(sessions?.textContent).to.contain('Sessions');
    expect(audit?.querySelector('a[href="/console/runtime-sessions"]')).to
      .exist;
    // Core audit is available even without a proprietary capability flag.
    expect(el.shadowRoot?.querySelector('a[href="/console/audit"]')).to.exist;
  });

  it('orders the top level as Overview, the product pages, Audit, Settings, Emergency', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/auth/users/me'))
        return Response.json({ ...membership, permissions: null });
      if (url.endsWith('/api/v1/features')) {
        return new Response(
          JSON.stringify({
            plugins: [],
            features: { audit_logs: true, policies_console: true },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () => el.shadowRoot?.querySelector('a[href="/console/policies"]'),
      'Policies link did not render'
    );

    const menu = el.shadowRoot!.querySelector('#console-nav > ul')!;
    const rows = Array.from(menu.children)
      .map((child) =>
        child.matches('details.nav-section')
          ? child.querySelector('summary .sidebar-label')?.textContent
          : child.querySelector('.sidebar-label')?.textContent
      )
      .filter((label): label is string => !!label)
      .map((label) => label.trim());
    expect(rows).to.deep.equal([
      'Overview',
      'Agents',
      'Sessions',
      'Flows',
      'Models',
      'Tools',
      'Rules',
      'Trackers',
      'Cost',
      'Audit',
      'Settings',
      'Emergency',
    ]);
  });

  it('orders the Audit group Approvals, Sessions, Delivery reports, All events, Artifacts, Records', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/auth/users/me'))
        return Response.json({ ...membership, permissions: null });
      if (url.endsWith('/api/v1/features')) {
        return new Response(
          JSON.stringify({ plugins: [], features: { audit_logs: true } }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('a[href="/console/audit"]') &&
        el.shadowRoot?.querySelector('a[href="/console/settings/records"]'),
      'Audit links did not render'
    );

    const audit = el
      .shadowRoot!.querySelector('a[href="/console/audit"]')!
      .closest('details.nav-section')!;
    const hrefs = Array.from(audit.querySelectorAll('a.sidebar-link')).map(
      (a) => a.getAttribute('href')
    );
    expect(hrefs).to.deep.equal([
      '/console/approvals',
      '/console/runtime-sessions',
      '/console/delivery-reports',
      '/console/audit',
      '/console/artifacts',
      '/console/settings/records',
    ]);
  });

  it('has no Needs attention entry; the Overview banner links there', async () => {
    publishAttentionSummary([
      {
        id: 'flow:flow-1',
        kind: 'flow',
        severity: 'critical',
        title: 'Pull Request Reviewer',
        detail: '11 failed runs',
        href: '/console/flows',
        at: null,
        fingerprint: 'flow-1:11',
        dismissable: true,
      },
    ]);

    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('a[href="/console/cost/spend"]') !== null,
      'nav did not render'
    );

    expect(el.shadowRoot?.querySelector('a[href="/console/attention"]')).to.not
      .exist;
    expect(
      el.shadowRoot?.querySelector('#console-nav')?.textContent
    ).to.not.contain('Needs attention');
  });

  // #2822: with one approval pending, the sidebar and Attention agree,
  // even when the Overview published its attention counts before another
  // approval was decided elsewhere (a snapshot that still says two).
  it('counts one pending approval as 1 on both Audit and Attention', async () => {
    const approval = (id: string) => ({
      id,
      kind: 'approval' as const,
      severity: 'critical' as const,
      title: 'pay',
      detail: '',
      href: `/console/approval/${id}`,
      at: null,
      fingerprint: id,
      dismissable: false,
    });
    publishAttentionSummary([approval('a-1'), approval('a-2')]);
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.startsWith('/api/v1/approval-requests')) {
        return new Response(
          JSON.stringify([
            {
              id: 'a-1',
              status: 'pending',
              tool_name: 'pay',
              tool_args: {},
              requested_at: '2026-12-05T10:00:00Z',
              expires_at: null,
              my_decision: null,
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      const body = url.endsWith('/api/v1/auth/users/me')
        ? {
            ...membership,
            username: 'test',
            email: 'test@example.com',
            email_verified: true,
            permissions: null,
          }
        : url.endsWith('/api/v1/features')
          ? { plugins: [], features: { audit_logs: false } }
          : url.endsWith('/api/v1/trackers') ||
              url.startsWith('/api/v1/flows/executions')
            ? []
            : {};
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    const header = () =>
      el.shadowRoot?.querySelector('console-header') as
        (HTMLElement & { updateComplete: Promise<unknown> }) | null;
    await waitUntil(
      () =>
        el.shadowRoot
          ?.querySelector(
            'details.nav-section summary sl-badge.nav-section-badge'
          )
          ?.textContent?.trim() === '1',
      'Audit badge did not show the pending approval'
    );
    await header()!.updateComplete;
    const attention = header()!
      .shadowRoot!.querySelector('.attention-count')
      ?.textContent?.trim();
    expect(attention).to.equal('1');
    expect(header()!.shadowRoot!.querySelector('.notification-badge')).not.to
      .exist;
  });

  it('badges Approvals with the pending count published by the header', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('a[href="/console/approvals"]') !== null,
      'Approvals link did not render'
    );

    // The real header child also publishes its (empty) count; wait for its
    // initial load to settle so a later dispatch is not overwritten by it.
    const header = el.shadowRoot?.querySelector(
      'console-header'
    ) as unknown as { loadingPendingApprovals: boolean } & HTMLElement;
    await waitUntil(
      () => !header.loadingPendingApprovals,
      'header approval load never settled'
    );
    await header.updateComplete;

    // No pending approvals: no badge.
    expect(
      el.shadowRoot
        ?.querySelector('a[href="/console/approvals"]')
        ?.querySelector('sl-badge')
    ).to.not.exist;

    window.dispatchEvent(
      new CustomEvent<number>(PENDING_APPROVALS_EVENT, { detail: 3 })
    );
    await el.updateComplete;

    const badge = el.shadowRoot
      ?.querySelector('a[href="/console/approvals"]')
      ?.querySelector('sl-badge');
    expect(badge?.textContent).to.contain('3');

    // The closed Audit group repeats the count on its header, so it stays
    // visible without opening the group; an open group hides the copy.
    const audit = el
      .shadowRoot!.querySelector('a[href="/console/approvals"]')!
      .closest('details.nav-section') as HTMLElement & { open: boolean };
    const headerBadge = audit.querySelector(
      'summary sl-badge.nav-section-badge'
    ) as HTMLElement;
    expect(headerBadge?.textContent).to.contain('3');
    expect(audit.open).to.equal(false);
    expect(getComputedStyle(headerBadge).display).to.not.equal('none');
    audit.open = true;
    await el.updateComplete;
    expect(getComputedStyle(headerBadge).display).to.equal('none');
  });

  it('highlights Approvals for a single approval route', async () => {
    const originalPath = window.location.pathname;
    window.history.replaceState({}, '', '/console/approval/123');

    try {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () =>
          el.shadowRoot?.querySelector(
            'a.sidebar-link.active[href="/console/approvals"]'
          ) !== null,
        'Active approvals link did not render'
      );
    } finally {
      window.history.replaceState({}, '', originalPath);
    }
  });

  it('nests Runners under Settings instead of the top-level nav', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () =>
        // Gated links wait for the profile (the nav fails closed).
        (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded &&
        el.shadowRoot?.querySelector('a[href="/console/settings/api-keys"]') !==
          null,
      'Settings links did not render'
    );

    expect(el.shadowRoot?.querySelector('a[href="/console/runners"]')).to.not
      .exist;

    const settingsSections = Array.from(
      el.shadowRoot?.querySelectorAll('details.nav-section') ?? []
    );
    const settingsSection = settingsSections.find((section) =>
      section.textContent?.includes('Settings')
    );
    expect(settingsSection).to.exist;
    expect(
      settingsSection?.querySelector('a[href="/console/settings/runners"]')
    ).to.exist;
  });

  it('offers the plan page only where something is sold', async () => {
    // Default stub: no billing plugin, so the console sells nothing and the
    // link would lead to a page with nothing to say.
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        // Gated links wait for the profile (the nav fails closed).
        (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded &&
        el.shadowRoot?.querySelector('a[href="/console/settings/api-keys"]') !==
          null,
      'Settings links did not render'
    );

    expect(el.shadowRoot?.querySelector('a[href="/console/settings/plan"]')).to
      .not.exist;
    // The kill switch is core, so its page is offered either way.
    expect(
      el.shadowRoot?.querySelector('a[href="/console/settings/emergency"]')
    ).to.exist;
  });

  it('shows the plan page when the billing plugin is present', async () => {
    invalidateApiCaches();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/features')) {
        return new Response(
          JSON.stringify({
            plugins: ['billing'],
            features: { billing: true, user_management: true },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/auth/users/me')) {
        return new Response(
          JSON.stringify({
            ...membership,
            username: 'test',
            email: 'test@example.com',
            email_verified: true,
            permissions: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('a[href="/console/settings/plan"]') !==
        null,
      'Plan link did not render'
    );
    expect(el.shadowRoot?.querySelector('a[href="/console/settings/plan"]')).to
      .exist;
  });

  it('puts Plan and Subscriptions under Account and above Users', async () => {
    // What the account pays for belongs with the account, not below the list
    // of people in it, where it read as a per-person setting.
    invalidateApiCaches();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/features')) {
        return new Response(
          JSON.stringify({
            plugins: ['billing'],
            features: { billing: true, user_management: true },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/auth/users/me')) {
        return new Response(
          JSON.stringify({
            ...membership,
            username: 'test',
            email: 'test@example.com',
            email_verified: true,
            permissions: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('a[href="/console/settings/plan"]') !==
        null,
      'Plan link did not render'
    );

    const settingsPaths = Array.from(
      el.shadowRoot?.querySelectorAll<HTMLAnchorElement>(
        'a[href^="/console/settings/"]'
      ) ?? []
    ).map((link) => link.getAttribute('href'));
    const order = [
      'account',
      'plan',
      'subscriptions',
      'claude-organization',
      'users',
    ].map((page) => settingsPaths.indexOf(`/console/settings/${page}`));
    expect(order[0]).to.be.greaterThan(-1);
    expect(order[1]).to.equal(order[0] + 1);
    expect(order[2]).to.equal(order[1] + 1);
    expect(order[3]).to.equal(order[2] + 1);
    expect(order[4]).to.equal(order[3] + 1);
  });

  describe('Records placement', () => {
    /** Re-stub fetch with a chosen permission set; audit_logs stays off. */
    function stubRecords(permissions: string[]) {
      invalidateApiCaches();
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/api/v1/features')) {
          return new Response(
            JSON.stringify({
              plugins: [],
              features: { user_management: true },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.endsWith('/api/v1/auth/users/me')) {
          return new Response(
            JSON.stringify({
              ...membership,
              username: 'test',
              email: 'test@example.com',
              email_verified: true,
              permissions,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (
          url.includes('approval-requests') ||
          url.endsWith('/api/v1/trackers')
        ) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    }

    async function mountShell() {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await waitUntil(
        () =>
          (el as unknown as { _featuresLoaded: boolean })._featuresLoaded &&
          (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded,
        'Features and permissions did not load'
      );
      await el.updateComplete;
      return el;
    }

    function recordsLink(el: ConsoleShell): Element | null | undefined {
      return el.shadowRoot?.querySelector(
        'a[href="/console/settings/records"]'
      );
    }

    it('hides Records unless the operator can read the audit or policies', async () => {
      stubRecords(['view_flows']);
      const el = await mountShell();

      expect(recordsLink(el)).to.not.exist;
      // Artifacts and Sessions share the view_runtime_sessions gate.
      expect(el.shadowRoot?.querySelector('a[href="/console/artifacts"]')).to
        .not.exist;
      expect(
        el.shadowRoot?.querySelector('a[href="/console/runtime-sessions"]')
      ).to.not.exist;
      // Approvals is gated on view_approvals, which this user does not have.
      expect(el.shadowRoot?.querySelector('a[href="/console/approvals"]')).to
        .not.exist;
    });

    it('shows Records under Audit, not Settings, with view_audit_logs', async () => {
      stubRecords(['view_audit_logs']);
      const el = await mountShell();

      const link = recordsLink(el);
      expect(link).to.exist;
      const group = link?.closest('details.nav-section');
      expect(group?.textContent).to.contain('Audit');
      expect(group?.textContent).to.not.contain('Settings');
    });

    it('shows Records under Audit with view_policies', async () => {
      stubRecords(['view_policies']);
      const el = await mountShell();

      const link = recordsLink(el);
      expect(link).to.exist;
      expect(link?.closest('details.nav-section')?.textContent).to.contain(
        'Audit'
      );
    });
  });

  it('still offers the plan page where there is no user management', async () => {
    // The two conditions are separate: a deployment that sells plans but does
    // not manage users keeps its way in.
    invalidateApiCaches();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/features')) {
        return new Response(
          JSON.stringify({
            plugins: ['billing'],
            features: { billing: true, user_management: false },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/auth/users/me')) {
        return new Response(
          JSON.stringify({
            ...membership,
            username: 'test',
            email: 'test@example.com',
            email_verified: true,
            permissions: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('a[href="/console/settings/plan"]') !==
        null,
      'Plan link did not render'
    );
    // Account is core (account name, artifact storage), so it stays; the
    // people pages need user management and do not.
    expect(el.shadowRoot?.querySelector('a[href="/console/settings/account"]'))
      .to.exist;
    expect(el.shadowRoot?.querySelector('a[href="/console/settings/users"]')).to
      .not.exist;
  });

  it('offers Account on an open-source install without user management', async () => {
    // Default stub: no plugins. The account page holds the account name and
    // the session artifact storage card, which core pages deep-link to.
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        // Gated links wait for the profile (the nav fails closed).
        (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded &&
        el.shadowRoot?.querySelector('a[href="/console/settings/api-keys"]') !==
          null,
      'Settings links did not render'
    );
    expect(el.shadowRoot?.querySelector('a[href="/console/settings/account"]'))
      .to.exist;
  });

  it('groups Settings under labels and hides a label with nothing under it', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        // Gated links wait for the profile (the nav fails closed).
        (el as unknown as { _permissionsLoaded: boolean })._permissionsLoaded &&
        el.shadowRoot?.querySelector('a[href="/console/settings/api-keys"]') !==
          null,
      'Settings links did not render'
    );
    const labels = Array.from(
      el.shadowRoot?.querySelectorAll('li.nav-group-label') ?? []
    ).map((label) => label.textContent?.trim());
    // No user or team management in the default stub. Compliance is core,
    // so the people heading stays with that one link under it.
    expect(labels).to.deep.equal([
      'Account',
      'People & access',
      'Developers',
      'Personal',
    ]);
    expect(
      el.shadowRoot?.querySelector('a[href="/console/settings/compliance"]')
    ).to.exist;
    expect(
      el.shadowRoot?.querySelector('a[href="/console/settings/api-keys"]')
        ?.textContent
    ).to.contain('API keys');
    // Classic keeps its security places: Personal > Security, Developers >
    // API keys and the Account page's Single sign-on tab, with no new link.
    expect(
      el.shadowRoot?.querySelector('a[href="/console/settings/security"]')
        ?.textContent
    ).to.contain('Security');
    expect(
      el.shadowRoot?.querySelector('a[href*="tab=sso"]'),
      'Classic sidebar gains no Single sign-on link'
    ).to.equal(null);
  });

  it('puts the kill switch outside Settings, one click from any page', async () => {
    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;
    await waitUntil(
      () =>
        el.shadowRoot?.querySelector(
          'a[href="/console/settings/emergency"]'
        ) !== null,
      'Emergency link did not render'
    );
    const emergency = el.shadowRoot?.querySelector(
      'a[href="/console/settings/emergency"]'
    );
    expect(emergency?.closest('details')).to.equal(null);
  });

  it('shows All events under Audit when audit_logs is enabled', async () => {
    invalidateApiCaches();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/features')) {
        return new Response(
          JSON.stringify({
            plugins: [],
            features: { audit_logs: true },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/auth/users/me')) {
        return new Response(
          JSON.stringify({
            ...membership,
            username: 'test',
            email: 'test@example.com',
            email_verified: true,
            permissions: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const el = (await fixture(
      html`<console-shell></console-shell>`
    )) as ConsoleShell;

    await waitUntil(
      () => el.shadowRoot?.querySelector('a[href="/console/audit"]') !== null,
      'All events link did not render'
    );

    const auditLink = el.shadowRoot?.querySelector('a[href="/console/audit"]');
    expect(auditLink?.textContent).to.contain('All events');
    expect(el.shadowRoot?.querySelector('a[href="/console/runtime-sessions"]'))
      .to.exist;
    expect(el.shadowRoot?.querySelector('a[href="/console/approvals"]')).to
      .exist;
  });

  it('opens the Audit section when a nested route is active', async () => {
    const originalPath = window.location.pathname;
    window.history.replaceState({}, '', '/console/artifacts');

    try {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () =>
          el.shadowRoot?.querySelector(
            'a.sidebar-link.active[href="/console/artifacts"]'
          ) !== null,
        'Active artifacts link did not render'
      );

      const auditSections = Array.from(
        el.shadowRoot?.querySelectorAll('details.nav-section') ?? []
      );
      const auditSection = auditSections.find((section) =>
        section.textContent?.includes('Audit')
      ) as HTMLElement | undefined;
      expect(auditSection?.hasAttribute('open')).to.be.true;
    } finally {
      window.history.replaceState({}, '', originalPath);
    }
  });

  describe('wayfinding on pages without a nav entry', () => {
    let originalPath: string;
    let originalSearch: string;

    beforeEach(() => {
      originalPath = window.location.pathname;
      originalSearch = window.location.search;
    });

    afterEach(() => {
      window.history.replaceState({}, '', originalPath + originalSearch);
    });

    function auditSection(el: ConsoleShell): HTMLElement | undefined {
      return Array.from(
        el.shadowRoot?.querySelectorAll('details.nav-section') ?? []
      ).find((section) => section.textContent?.includes('Audit')) as
        HTMLElement | undefined;
    }

    /** RBAC on, with the given permissions. */
    function withPermissions(permissions: string[]) {
      invalidateApiCaches();
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/api/v1/features')) {
          return new Response(JSON.stringify({ plugins: [], features: {} }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/auth/users/me')) {
          return new Response(
            JSON.stringify({
              ...membership,
              username: 'test',
              email: 'test@example.com',
              email_verified: true,
              permissions,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    }

    async function loaded(): Promise<ConsoleShell> {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await waitUntil(
        () => (el as any)._featuresLoaded && (el as any)._permissionsLoaded,
        'features and permissions did not load'
      );
      await el.updateComplete;
      return el;
    }

    it('highlights Approvals and opens Audit on a single approval', async () => {
      // The deep-link target of every approval notification, Slack and email.
      // Approvals lives under Audit, so the group opens to show where you are.
      window.history.replaceState({}, '', '/console/approval/req-123');
      const el = await loaded();
      const approvals = el.shadowRoot!.querySelector(
        'a.sidebar-link.active[href="/console/approvals"]'
      );
      expect(approvals).to.exist;
      expect(approvals?.closest('details.nav-section')).to.equal(
        auditSection(el)
      );
      expect(auditSection(el)?.hasAttribute('open')).to.be.true;
    });

    it('highlights Sessions, not Agents, on a Talk page', async () => {
      window.history.replaceState({}, '', '/console/agents/agent-1/talk');
      const el = await loaded();
      const active = el.shadowRoot!.querySelector('a.sidebar-link.active');
      expect(active?.getAttribute('href')).to.equal(
        '/console/runtime-sessions'
      );
    });

    it('groups Spend and Gateway traffic under a Cost section like Audit', async () => {
      window.history.replaceState({}, '', '/console/cost/gateway');
      const el = await loaded();
      const link = el.shadowRoot!.querySelector(
        'a.sidebar-link[href="/console/cost/gateway"]'
      );
      expect(link).to.exist;
      expect(link!.classList.contains('active')).to.be.true;
      expect(link!.getAttribute('aria-current')).to.equal('page');
      expect(link!.textContent!.trim()).to.equal('Gateway traffic');
      // The section is a pure group: its header is a summary with a chevron,
      // not a link, and it opens on its own pages.
      const section = link!.closest('details.nav-section')!;
      expect(section.hasAttribute('open')).to.be.true;
      expect(
        section.querySelector('summary .sidebar-label')!.textContent!.trim()
      ).to.equal('Cost');
      expect(section.querySelector('summary a')).to.equal(null);
      const spend = section.querySelector(
        'a.sidebar-link[href="/console/cost/spend"]'
      )!;
      expect(spend.classList.contains('active')).to.be.false;
      // No subtitle clutter: the description lives in the tooltip.
      expect(el.shadowRoot!.querySelector('.nav-subtitle')).to.equal(null);
      expect(spend.querySelector('[title]')).to.exist;
    });

    it('keeps the Cost group closed elsewhere and marks Spend for cost per issue', async () => {
      window.history.replaceState({}, '', '/console/agents');
      let el = await loaded();
      const costSection = () =>
        el
          .shadowRoot!.querySelector(
            'a.sidebar-link[href="/console/cost/spend"]'
          )!
          .closest('details.nav-section')!;
      expect(costSection().hasAttribute('open')).to.be.false;
      el.remove();
      window.history.replaceState({}, '', '/console/cost/by-issue');
      el = await loaded();
      expect(costSection().hasAttribute('open')).to.be.true;
      expect(
        el
          .shadowRoot!.querySelector(
            'a.sidebar-link[href="/console/cost/spend"]'
          )!
          .classList.contains('active')
      ).to.be.true;
    });

    it('does not mistake Approvals for the single-approval alias the other way', async () => {
      window.history.replaceState({}, '', '/console/approvals');
      const el = await loaded();
      expect(
        el.shadowRoot!.querySelectorAll('a.sidebar-link.active')
      ).to.have.length(1);
    });

    for (const grant of ['view_approvals', 'view_tools', 'view_policies']) {
      it('checks approval routes independently of ' + grant, async () => {
        history.replaceState({}, '', '/console/inbox/approval-routes');
        withPermissions([grant]);
        const el = await loaded();
        const denied = el.shadowRoot!.querySelector('permission-denied');
        if (grant === 'view_approvals') expect(denied).to.be.null;
        else
          expect(denied?.getAttribute('required-permission')).to.equal(
            'view_approvals'
          );
      });
    }

    it('gates a single approval on the same permission as the list', async () => {
      window.history.replaceState({}, '', '/console/approval/req-123');
      withPermissions(['view_agents']);
      const el = await loaded();
      const denied = el.shadowRoot!.querySelector('permission-denied');
      expect(denied).to.exist;
      expect(denied!.getAttribute('required-permission')).to.equal(
        'view_approvals'
      );
    });

    it('gates a person page on the same permission as the people list', async () => {
      window.history.replaceState({}, '', '/console/settings/users/user-1');
      withPermissions(['view_agents']);
      const el = await loaded();
      const denied = el.shadowRoot!.querySelector('permission-denied');
      expect(denied).to.exist;
      expect(denied!.getAttribute('required-permission')).to.equal(
        'view_users'
      );
    });

    it('opens a person page for a reader who may view users', async () => {
      window.history.replaceState({}, '', '/console/settings/users/user-1');
      withPermissions(['view_users']);
      const el = await loaded();
      expect(el.shadowRoot!.querySelector('permission-denied')).to.not.exist;
    });

    it('lets any report recipient open their email preference', async () => {
      window.history.replaceState(
        {},
        '',
        '/console/governance?unsubscribe=weekly-report'
      );
      withPermissions(['view_mcp_findings']);
      const el = await loaded();
      expect(el.shadowRoot!.querySelector('permission-denied')).to.not.exist;
      expect(el.shadowRoot!.querySelector('.main-content slot')).to.exist;
    });

    it('lets a decision-token link through to the approval page', async () => {
      // An escalation recipient may hold no view_approvals at all; the page
      // falls back to the token, which authorizes exactly this request.
      window.history.replaceState(
        {},
        '',
        '/console/approval/req-123?token=example-token'
      );
      withPermissions(['view_agents']);
      const el = await loaded();
      expect(el.shadowRoot!.querySelector('permission-denied')).to.not.exist;
      expect(el.shadowRoot!.querySelector('.main-content slot')).to.exist;
    });
  });

  describe('responsive sidebar', () => {
    it('shows sidebar as open on desktop by default', async () => {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () => el.shadowRoot?.querySelector('.sidebar') !== null,
        'Sidebar did not render'
      );

      const sidebar = el.shadowRoot?.querySelector('.sidebar');
      expect(sidebar?.classList.contains('open')).to.be.true;
      expect(sidebar?.classList.contains('closed')).to.be.false;
    });

    it('toggles sidebar when hamburger is clicked', async () => {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () => el.shadowRoot?.querySelector('.sidebar') !== null,
        'Sidebar did not render'
      );

      const hamburger = el.shadowRoot?.querySelector(
        '#console-nav-toggle'
      ) as HTMLElement;
      expect(hamburger).to.exist;

      const sidebar = el.shadowRoot?.querySelector('.sidebar');
      expect(sidebar?.classList.contains('open')).to.be.true;

      hamburger.click();
      await el.updateComplete;

      expect(sidebar?.classList.contains('closed')).to.be.true;
      expect(sidebar?.classList.contains('open')).to.be.false;

      hamburger.click();
      await el.updateComplete;

      expect(sidebar?.classList.contains('open')).to.be.true;
      expect(sidebar?.classList.contains('closed')).to.be.false;
    });

    it('does not close sidebar when nav link is clicked on desktop', async () => {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () => el.shadowRoot?.querySelector('a[href="/console/tools"]') !== null,
        'Sidebar menu did not render'
      );

      const sidebar = el.shadowRoot?.querySelector('.sidebar');
      const toolsLink = el.shadowRoot?.querySelector(
        'a[href="/console/tools"]'
      ) as HTMLAnchorElement;

      expect(sidebar?.classList.contains('open')).to.be.true;
      toolsLink.addEventListener('click', (e) => e.preventDefault(), {
        once: true,
      });
      toolsLink.click();
      await el.updateComplete;

      expect(sidebar?.classList.contains('open')).to.be.true;
    });

    it('closes sidebar when nav link is clicked on mobile', async () => {
      const mockMediaQuery = createMatchMediaStub(true); // mobile
      matchMediaStub.restore();
      matchMediaStub = sinon
        .stub(window, 'matchMedia')
        .callsFake((query: string) => {
          if (query.includes(`${SIDEBAR_BREAKPOINT}`)) {
            return mockMediaQuery as unknown as MediaQueryList;
          }
          return {
            matches: false,
            addEventListener: () => {},
            removeEventListener: () => {},
          } as unknown as MediaQueryList;
        });

      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;

      await waitUntil(
        () => el.shadowRoot?.querySelector('a[href="/console/tools"]') !== null,
        'Sidebar menu did not render'
      );

      const sidebar = el.shadowRoot?.querySelector('.sidebar');
      const hamburger = el.shadowRoot?.querySelector(
        '#console-nav-toggle'
      ) as HTMLElement;
      const toolsLink = el.shadowRoot?.querySelector(
        'a[href="/console/tools"]'
      ) as HTMLAnchorElement;

      hamburger.click();
      await el.updateComplete;
      expect(sidebar?.classList.contains('open')).to.be.true;

      toolsLink.addEventListener('click', (e) => e.preventDefault(), {
        once: true,
      });
      toolsLink.click();
      await el.updateComplete;

      expect(sidebar?.classList.contains('closed')).to.be.true;
    });
  });
  describe('keyboard and landmarks', () => {
    function useMobile() {
      const mockMediaQuery = createMatchMediaStub(true);
      matchMediaStub.restore();
      matchMediaStub = sinon
        .stub(window, 'matchMedia')
        .callsFake((query: string) => {
          if (query.includes(`${SIDEBAR_BREAKPOINT}`)) {
            return mockMediaQuery as unknown as MediaQueryList;
          }
          return {
            matches: false,
            addEventListener: () => {},
            removeEventListener: () => {},
          } as unknown as MediaQueryList;
        });
    }

    async function mount(): Promise<ConsoleShell> {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await waitUntil(
        () => el.shadowRoot?.querySelector('a[href="/console/tools"]') !== null,
        'Sidebar menu did not render'
      );
      return el;
    }

    const toggle = (el: ConsoleShell) =>
      el.shadowRoot!.querySelector('#console-nav-toggle') as HTMLButtonElement;
    const sidebar = (el: ConsoleShell) =>
      el.shadowRoot!.querySelector('#console-nav') as HTMLElement;

    it('offers "Skip to content" first, landing focus on the content area', async () => {
      const el = await mount();
      const first = el.shadowRoot!.querySelector('a, button') as HTMLElement;
      expect(first.textContent?.trim()).to.equal('Skip to content');
      expect(first.getAttribute('href')).to.equal('#console-main');

      first.click();
      const main = el.shadowRoot!.querySelector('#console-main') as HTMLElement;
      expect(main.getAttribute('tabindex')).to.equal('-1');
      expect(el.shadowRoot!.activeElement).to.equal(main);
      // The click is handled, not followed: no stray fragment in the URL.
      expect(window.location.hash).to.equal('');
    });

    it('never nests a second <main> inside the app outlet', async () => {
      const el = await mount();
      expect(el.shadowRoot!.querySelector('main')).to.not.exist;
    });

    it('states the sidebar state on the toggle and keeps a hidden sidebar inert', async () => {
      const el = await mount();
      expect(toggle(el).getAttribute('aria-controls')).to.equal('console-nav');
      expect(toggle(el).getAttribute('aria-expanded')).to.equal('true');
      expect(toggle(el).getAttribute('aria-label')).to.equal('Hide navigation');
      expect(sidebar(el).hasAttribute('inert')).to.be.false;

      toggle(el).click();
      await el.updateComplete;

      expect(toggle(el).getAttribute('aria-expanded')).to.equal('false');
      expect(toggle(el).getAttribute('aria-label')).to.equal('Show navigation');
      // Collapsed to zero width, so its links must leave the tab order.
      expect(sidebar(el).hasAttribute('inert')).to.be.true;
    });

    it('keeps the closed mobile drawer inert', async () => {
      useMobile();
      const el = await mount();
      expect(sidebar(el).hasAttribute('inert')).to.be.true;
      expect(toggle(el).getAttribute('aria-expanded')).to.equal('false');
    });

    it('moves focus into the mobile drawer, and Escape closes it back to the toggle', async () => {
      useMobile();
      const el = await mount();
      toggle(el).click();
      await waitUntil(
        () =>
          (el.shadowRoot!.activeElement as HTMLElement | null)?.closest?.(
            '#console-nav'
          ),
        'focus did not move into the drawer'
      );

      el.shadowRoot!.activeElement!.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Escape',
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(
        () => sidebar(el).classList.contains('closed'),
        'Escape did not close the drawer'
      );
      await el.updateComplete;
      expect(el.shadowRoot!.activeElement).to.equal(toggle(el));
    });

    it('ignores Escape on desktop, where the sidebar is not a drawer', async () => {
      const el = await mount();
      el.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
      );
      await el.updateComplete;
      expect(sidebar(el).classList.contains('open')).to.be.true;
    });

    it('keeps short pages below the header and collapses empty banners', async () => {
      const el = await mount();
      await waitUntil(() => el.shadowRoot!.querySelector('.main-content slot'));
      const root = el.shadowRoot!;
      const main = root.querySelector<HTMLElement>('.main-content')!;
      const header = root.querySelector<HTMLElement>('console-header')!;
      const banners = [
        ...root.querySelectorAll<HTMLElement>(
          'kill-switch-banner, approval-bypass-banner, runner-policy-banner, usage-nudge-banner'
        ),
      ];
      // Isolate the shell layout from each banner's asynchronous API state.
      for (const banner of banners) {
        banner.style.cssText =
          'display: block; height: 0; min-height: 0; overflow: hidden';
      }
      expect(main.getBoundingClientRect().top).to.be.closeTo(
        header.getBoundingClientRect().bottom,
        1
      );
      expect(main.getBoundingClientRect().height).to.be.greaterThan(200);
      banners[2].style.height = '40px';
      expect(main.getBoundingClientRect().top).to.be.closeTo(
        header.getBoundingClientRect().bottom + 40,
        1
      );
      const filler = document.createElement('div');
      filler.style.minHeight = '5000px';
      el.appendChild(filler);
      main.scrollTop = 200;
      expect(main.scrollTop).to.equal(200);
      expect(main.getBoundingClientRect().bottom).to.be.at.most(
        el.getBoundingClientRect().bottom + 1
      );
    });

    it('starts a newly opened page at the top of the content area', async () => {
      const originalPath = window.location.pathname;
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot!.querySelector('.main-content slot'),
        'outlet did not render'
      );
      const main = el.shadowRoot!.querySelector('.main-content') as HTMLElement;
      // A tall routed child, so the content area really scrolls.
      const filler = document.createElement('div');
      filler.style.minHeight = '5000px';
      el.appendChild(filler);
      await el.updateComplete;
      main.scrollTop = 500;
      expect(main.scrollTop).to.be.greaterThan(0);

      window.history.pushState({}, '', '/console/agents');
      window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
      expect(main.scrollTop).to.equal(0);

      // Back keeps the place it had, like the router does for the window.
      main.scrollTop = 400;
      window.history.pushState({}, '', '/console/tools');
      window.dispatchEvent(new PopStateEvent('popstate'));
      window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
      expect(main.scrollTop).to.equal(400);

      window.history.replaceState({}, '', originalPath);
    });

    describe('entry offsets on Back and Forward', () => {
      afterEach(() => resetConsolePreferencesForTest());

      async function port(): Promise<{
        el: ConsoleShell;
        main: HTMLElement;
        filler: HTMLElement;
      }> {
        const el = (await fixture(
          html`<console-shell></console-shell>`
        )) as ConsoleShell;
        await waitUntil(
          () => el.shadowRoot?.querySelector('.main-content slot'),
          'The content port did not render'
        );
        const main = el.shadowRoot!.querySelector(
          '.main-content'
        ) as HTMLElement;
        const filler = document.createElement('div');
        filler.style.minHeight = '12000px';
        el.appendChild(filler);
        await el.updateComplete;
        return { el, main, filler };
      }
      const push = (path: string): void => {
        history.pushState(historyStateForNavigation('push'), '', path);
        window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
      };
      // The browser moves the entry before the router announces its view.
      const traverse = async (
        direction: 'back' | 'forward',
        commit = true
      ): Promise<void> => {
        const moved = new Promise<Event>((resolve) =>
          window.addEventListener('popstate', resolve, { once: true })
        );
        history[direction]();
        await moved;
        if (commit) window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
      };
      const frames = (n: number): Promise<void> =>
        new Promise((resolve) => {
          const step = (left: number): void => {
            if (left <= 0) resolve();
            else requestAnimationFrame(() => step(left - 1));
          };
          step(n);
        });
      // The test shell has no profile, so after a reset the port cannot
      // scroll; read what is remembered instead of an offset it clamps.
      const remembered = (el: ConsoleShell): number =>
        (el as unknown as { _entryOffsets: Map<string, number> })._entryOffsets
          .size;
      const originalUrl = location.href;
      const originalState = history.state;
      afterEach(() => history.replaceState(originalState, '', originalUrl));

      it('restores the offset each entry had on Back and Forward', async () => {
        setNewConsoleForTest(true);
        const { main } = await port();
        push('/console/flows');
        main.scrollTop = 8247;
        // Open a detail and leave it unscrolled.
        push('/console/flows/f-1');
        expect(main.scrollTop).to.equal(0);
        await traverse('back');
        expect(main.scrollTop).to.equal(8247);
        await traverse('forward');
        expect(main.scrollTop).to.equal(0);
        // An actual detail offset survives a second Back and Forward.
        main.scrollTop = 300;
        await traverse('back');
        expect(main.scrollTop).to.equal(8247);
        await traverse('forward');
        expect(main.scrollTop).to.equal(300);
      });

      for (const fallback of [false, true]) {
        const key = fallback ? 'router depth' : 'browser entry';
        it(`restores silent filter, tab and dialog changes by ${key}`, async () => {
          const stub = fallback
            ? sinon.stub(window, 'navigation').value(undefined)
            : undefined;
          setNewConsoleForTest(true);
          // Subscribe before mounting the shell, as the app does. A warm
          // render can finish before the shell's own popstate listener.
          const outlet = await fixture(html`<div></div>`);
          const router = new Router(outlet);
          const load = async (): Promise<void> => {};
          try {
            await prepareConsoleFrame();
            await router.setRoutes(
              [
                {
                  path: '/console',
                  component: 'console-shell',
                  children: [
                    { path: 'flows', component: 'section', load },
                    { path: 'flows/f-1', component: 'article', load },
                  ],
                },
              ],
              true
            );
            // The skeleton can remove the scrolled page before pushState.
            router.setLoadingRenderer({
              pending({ parent }) {
                parent.replaceChildren();
                return () => {};
              },
              failed: () => expect.fail('unexpected load failure'),
            });
            await router.render('/console/flows?group=preset#list', {
              history: 'push',
            });
            const shell = outlet.querySelector('console-shell')!;
            await waitUntil(() =>
              shell.shadowRoot?.querySelector('.main-content slot')
            );
            const main = shell.shadowRoot!.querySelector('.main-content')!;
            const show = async (tag: string): Promise<void> => {
              await waitUntil(() => shell.querySelector(tag));
              shell.querySelector<HTMLElement>(tag)!.style.minHeight =
                '12000px';
              await frames(2);
            };
            await show('section');
            replaceListFilters({ range: '7d' });
            const listState = history.state;
            main.scrollTop = 8247;
            await router.render('/console/flows/f-1?source=flows#details', {
              history: 'push',
            });
            await show('article');
            expect(main.scrollTop).to.equal(0);
            const detailState = history.state;
            const url = new URL(location.href);
            url.searchParams.set('tab', 'access');
            history.replaceState(history.state, '', url);
            url.searchParams.set('dialog', 'review');
            history.replaceState(history.state, '', url);
            main.scrollTop = 245;

            history.back();
            await show('section');
            expect(location.search + location.hash).to.equal(
              '?group=preset&range=7d#list'
            );
            expect(history.state).to.deep.equal(listState);
            expect(main.scrollTop).to.equal(8247);
            history.forward();
            await show('article');
            expect(location.href).to.equal(url.href);
            expect(history.state).to.deep.equal(detailState);
            expect(main.scrollTop).to.equal(245);
          } finally {
            router.unsubscribe();
            stub?.restore();
          }
        });
      }

      it('keeps separate offsets for repeated visits to the same URL', async () => {
        setNewConsoleForTest(true);
        const { main } = await port();
        push('/console/flows?range=7d#list');
        main.scrollTop = 850;
        push('/console/flows');
        replaceListFilters({ range: '7d' });
        history.replaceState(history.state, '', location.search + '#list');
        main.scrollTop = 90;
        await traverse('back');
        expect(main.scrollTop).to.equal(850);
        await traverse('forward');
        expect(main.scrollTop).to.equal(90);
      });

      it('resets an ordinary route that overtakes an uncommitted Back', async () => {
        setNewConsoleForTest(true);
        const { main } = await port();
        push('/console/flows');
        replaceListFilters({ range: '7d' });
        main.scrollTop = 850;
        push('/console/flows/f-1');
        main.scrollTop = 215;
        await traverse('back', false);
        push('/console/tools');
        expect(main.scrollTop).to.equal(0);
      });

      it('restores a late scroll port after a silent change', async () => {
        setNewConsoleForTest(true);
        const { main } = await port();
        push('/console/flows');
        replaceListFilters({ range: '7d' });
        main.scrollTop = 8247;
        push('/console/flows/f-1');
        main.classList.remove('main-content');
        await traverse('back');
        main.classList.add('main-content');
        await frames(3);
        expect(main.scrollTop).to.equal(8247);
      });

      it('waits for content but yields to a keyboard scroll', async () => {
        setNewConsoleForTest(true);
        const { main, filler } = await port();
        push('/console/flows');
        replaceListFilters({ range: '7d' });
        main.scrollTop = 8247;
        push('/console/flows/f-1');
        filler.style.minHeight = '10px';
        await traverse('back');
        filler.style.minHeight = '12000px';
        await frames(3);
        expect(main.scrollTop).to.equal(8247);
        await traverse('forward');
        filler.style.minHeight = '10px';
        await traverse('back');
        main.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageDown' }));
        filler.style.minHeight = '12000px';
        main.scrollTop = 500;
        await frames(3);
        expect(main.scrollTop).to.equal(500);
      });

      it('keeps the Classic port where it was on Back', async () => {
        setNewConsoleForTest(false);
        const { main } = await port();
        push('/console/flows');
        main.scrollTop = 8247;
        push('/console/flows/f-1');
        main.scrollTop = 120;
        await traverse('back');
        expect(main.scrollTop).to.equal(120);
      });

      it('bounds saved entries and clears them on a frame switch', async () => {
        setNewConsoleForTest(true);
        const { el, main } = await port();
        for (let i = 0; i < 55; i++) {
          push('/console/flows/f-' + i);
          main.scrollTop = 245;
        }
        expect(remembered(el)).to.equal(50);
        setNewConsoleForTest(false);
        expect(remembered(el)).to.equal(0);
        await traverse('back');
        expect(remembered(el)).to.equal(0);
      });

      it('an ordinary route ends a restore still waiting for content', async () => {
        setNewConsoleForTest(true);
        const { el, main, filler } = await port();
        push('/console/flows');
        main.scrollTop = 8247;
        push('/console/flows/f-1');
        // The list has not rendered yet, so the restore keeps retrying.
        filler.style.minHeight = '10px';
        await traverse('back');
        expect(main.scrollTop).to.equal(0);
        // A sidebar click opens another page before the list arrives.
        push('/console/tools');
        filler.style.minHeight = '12000px';
        await el.updateComplete;
        await frames(4);
        expect(main.scrollTop).to.equal(0);
      });

      it('forgets every entry on an identity change', async () => {
        setNewConsoleForTest(true);
        const { el, main, filler } = await port();
        push('/console/flows');
        main.scrollTop = 8247;
        push('/console/flows/f-1');
        filler.style.minHeight = '10px';
        await traverse('back');
        expect(remembered(el)).to.be.greaterThan(0);
        window.dispatchEvent(new Event('auth-change'));
        expect(remembered(el)).to.equal(0);
        filler.style.minHeight = '12000px';
        await el.updateComplete;
        await frames(4);
        expect(main.scrollTop).to.equal(0);
        // Nothing remembered survives for the next person.
        await waitUntil(() => el.shadowRoot?.querySelector('.main-content'));
        const next = el.shadowRoot!.querySelector('.main-content')!;
        await traverse('forward');
        next.scrollTop = 0;
        await traverse('back');
        expect(next.scrollTop).to.equal(0);
      });

      it('ends a pending restore and forgets entries on disconnect', async () => {
        setNewConsoleForTest(true);
        const { el, main, filler } = await port();
        push('/console/flows');
        main.scrollTop = 8247;
        push('/console/flows/f-1');
        filler.style.minHeight = '10px';
        await traverse('back');
        const parent = el.parentElement!;
        expect(remembered(el)).to.be.greaterThan(0);
        el.remove();
        expect(remembered(el)).to.equal(0);
        parent.appendChild(el);
        await el.updateComplete;
        filler.style.minHeight = '12000px';
        await frames(4);
        expect(main.scrollTop).to.equal(0);
        const next = el.shadowRoot!.querySelector('.main-content')!;
        await traverse('forward');
        next.scrollTop = 0;
        await traverse('back');
        expect(next.scrollTop).to.equal(0);
      });
    });

    it('shows the loading line, not a blank page, while features load', async () => {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await waitUntil(() => el.shadowRoot!.querySelector('.main-content'));
      (el as unknown as { _featuresLoaded: boolean })._featuresLoaded = false;
      el.requestUpdate();
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('.main-content route-loading')).to
        .exist;
      expect(el.shadowRoot!.querySelector('.main-content slot')).to.not.exist;
    });
  });

  describe('toasts', () => {
    afterEach(() => {
      document.body.querySelectorAll('sl-alert').forEach((a) => a.remove());
    });

    it('turns a show-toast request into a visible toast', async () => {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await el.updateComplete;
      window.dispatchEvent(
        new CustomEvent('show-toast', {
          detail: { message: 'Slow down a little.', variant: 'warning' },
        })
      );
      const alert = Array.from(document.querySelectorAll('sl-alert')).find(
        (a) => a.textContent?.includes('Slow down a little.')
      ) as (HTMLElement & { variant: string }) | undefined;
      expect(alert, 'toast rendered').to.exist;
      expect(alert!.variant).to.equal('warning');
    });

    it('accepts a request that bubbles up from a routed view', async () => {
      const el = (await fixture(
        html`<console-shell><div id="child"></div></console-shell>`
      )) as ConsoleShell;
      await el.updateComplete;
      el.querySelector('#child')!.dispatchEvent(
        new CustomEvent('show-toast', {
          bubbles: true,
          composed: true,
          detail: { message: 'Logs copied.', variant: 'bogus' },
        })
      );
      const alert = Array.from(document.querySelectorAll('sl-alert')).find(
        (a) => a.textContent?.includes('Logs copied.')
      ) as (HTMLElement & { variant: string }) | undefined;
      expect(alert).to.exist;
      // An unknown variant falls back rather than rendering unstyled.
      expect(alert!.variant).to.equal('primary');
    });

    it('ignores a request with nothing to say', async () => {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await el.updateComplete;
      const before = document.querySelectorAll('sl-alert').length;
      window.dispatchEvent(
        new CustomEvent('show-toast', { detail: { message: '  ' } })
      );
      expect(document.querySelectorAll('sl-alert').length).to.equal(before);
    });

    it('stops listening once the shell is gone', async () => {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await el.updateComplete;
      el.remove();
      const before = document.querySelectorAll('sl-alert').length;
      window.dispatchEvent(
        new CustomEvent('show-toast', { detail: { message: 'Gone.' } })
      );
      expect(document.querySelectorAll('sl-alert').length).to.equal(before);
    });
  });

  describe('upgrade modal', () => {
    /** Collapse Lit's template line breaks so assertions test copy, not layout. */
    function copy(el: ConsoleShell): string {
      return (el.shadowRoot?.textContent ?? '').replace(/\s+/g, ' ').trim();
    }

    /** Serve /features with the billing plugin on or off. */
    function withBilling(billing: boolean) {
      invalidateApiCaches();
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/api/v1/features')) {
          return new Response(
            JSON.stringify({
              plugins: billing ? ['billing'] : [],
              features: billing ? { billing: true } : {},
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.endsWith('/api/v1/auth/users/me')) {
          return new Response(
            JSON.stringify({
              ...membership,
              username: 'test',
              email: 'test@example.com',
              email_verified: true,
              permissions: null,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    }

    async function mountShell(): Promise<ConsoleShell> {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await waitUntil(
        () => (el as any)._featuresLoaded,
        'features did not load'
      );
      await el.updateComplete;
      return el;
    }

    beforeEach(() => withBilling(true));

    async function openGate(feature: string) {
      const el = await mountShell();
      // show() would open a real dialog and animate; the copy under test is
      // rendered from _upgradeFeature either way.
      sinon.stub((el as any)._upgradeModal, 'show');
      window.dispatchEvent(
        new CustomEvent('show-upgrade-modal', {
          detail: { code: 'upgrade_required', feature },
        })
      );
      await el.updateComplete;
      return el;
    }

    it('names the gated feature without naming a specific plan', async () => {
      const el = await openGate('session_optimization');
      const text = copy(el);
      expect(text).to.contain('AI session optimization is a paid feature');
      // "Teams" is the grandfathered legacy plan and is no longer sold, so
      // promising the feature under that name sends buyers to a dead plan.
      expect(text).to.not.contain('Teams feature');
    });

    it('names the gates a person reaches by doing something', async () => {
      // Price overrides, built-in model analysis and asking for older data
      // are the three user actions that hit a 402/403 gate. The modal has
      // to say what was refused, not print a capability key.
      expect(copy(await openGate('price_overrides'))).to.contain(
        'custom model prices is a paid feature'
      );
      expect(copy(await openGate('ai_optimization'))).to.contain(
        'analysis with built-in models is a paid feature'
      );
      expect(copy(await openGate('analytics_window_days'))).to.contain(
        'analytics history beyond your plan window is a paid feature'
      );
    });

    it('uses no em dash in the upgrade copy (founder ruling)', async () => {
      const el = await openGate('replay_verification');
      expect(copy(el)).to.not.contain('\u2014');
    });

    // Router.go is a static on a module singleton, so it outlives the
    // fixture and has to be put back by hand.
    afterEach(() => {
      (Router.go as sinon.SinonStub).restore?.();
    });

    /** The two footer actions, as a reader sees them. */
    function footer(el: ConsoleShell, id: string): HTMLElement {
      return el.shadowRoot!.querySelector(
        `[data-testid="${id}"]`
      ) as HTMLElement;
    }

    it('takes "Upgrade now" to the plan page naming what was refused', async () => {
      const go = sinon.stub(Router, 'go').returns(true);
      const el = await openGate('session_titles');
      footer(el, 'upgrade-now').click();
      await el.updateComplete;

      // The name travels exactly as this dialog showed it. The plan page maps
      // it to the capability a plan sells (session_titles is part of
      // ai_optimization) before matching, and keeps the name for the sentence
      // it prints, so the card answers in the words the reader was refused in.
      expect(go.lastCall.args[0]).to.equal(
        '/console/settings/plan?feature=session_titles'
      );
    });

    it('takes "View plans" to the same page with nothing chosen', async () => {
      const go = sinon.stub(Router, 'go').returns(true);
      const el = await openGate('session_titles');
      footer(el, 'upgrade-view-plans').click();
      await el.updateComplete;

      // Reading the list is not the same act as buying the thing that was
      // refused, so this one preselects nothing.
      expect(go.lastCall.args[0]).to.equal('/console/settings/plan');
    });

    it('starts no checkout of its own: the plan page owns the decision', async () => {
      sinon.stub(Router, 'go').returns(true);
      const el = await openGate('session_optimization');
      footer(el, 'upgrade-now').click();
      await el.updateComplete;
      expect(
        fetchStub
          .getCalls()
          .filter((c) => String(c.args[0]).includes('create-checkout-session'))
      ).to.have.length(0);
    });

    it('closes the dialog on the way out, leaving nothing over the page', async () => {
      sinon.stub(Router, 'go').returns(true);
      const el = await openGate('rbac');
      const hide = sinon.stub((el as any)._upgradeModal, 'hide');
      footer(el, 'upgrade-now').click();
      await el.updateComplete;
      expect(hide).to.have.been.calledOnce;
    });

    it('offers the plan page without a feature when the gate names none', async () => {
      const go = sinon.stub(Router, 'go').returns(true);
      const el = await mountShell();
      sinon.stub((el as any)._upgradeModal, 'show');
      window.dispatchEvent(
        new CustomEvent('show-upgrade-modal', { detail: {} })
      );
      await el.updateComplete;
      footer(el, 'upgrade-now').click();
      await el.updateComplete;
      expect(go.lastCall.args[0]).to.equal('/console/settings/plan');
    });

    it('never opens where nothing is sold (OSS)', async () => {
      // Without the billing plugin "Upgrade now" leads to a page that says
      // every feature is already available, so the dialog stays shut no
      // matter what raised it.
      withBilling(false);
      const el = await mountShell();
      const show = sinon.stub((el as any)._upgradeModal, 'show');
      window.dispatchEvent(
        new CustomEvent('show-upgrade-modal', {
          detail: { code: 'upgrade_required', feature: 'rbac' },
        })
      );
      await el.updateComplete;
      expect(show).to.not.have.been.called;
    });

    it('opens where the billing plugin sells plans', async () => {
      const el = await mountShell();
      const show = sinon.stub((el as any)._upgradeModal, 'show');
      window.dispatchEvent(
        new CustomEvent('show-upgrade-modal', {
          detail: { code: 'upgrade_required', feature: 'rbac' },
        })
      );
      expect(show).to.have.been.calledOnce;
    });

    it('falls back to a full page load where no router is mounted', async () => {
      sinon.stub(Router, 'go').returns(false);
      const el = await openGate('price_overrides');
      const assign = sinon.stub(el as any, '_navigate');
      footer(el, 'upgrade-now').click();
      await el.updateComplete;
      expect(assign).to.have.been.calledWith(
        '/console/settings/plan?feature=price_overrides'
      );
    });
  });

  /**
   * The first-login plan choice.
   *
   * The shell's whole job here is the decision: who gets asked, who is never
   * asked, and who is never even a request to the server about it. The
   * screen's own behaviour lives in plan-choice-screen.test.ts.
   */
  describe('first-login plan choice', () => {
    /**
     * Drive the shell with a chosen billing feature state and profile, and
     * record every URL it asks for so "no extra request" can be asserted
     * rather than assumed.
     */
    function drive(options: {
      billing: boolean;
      planChoiceMade?: boolean;
      show?: boolean;
    }): string[] {
      const seen: string[] = [];
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        seen.push(url);
        if (url.endsWith('/api/v1/features')) {
          return new Response(
            JSON.stringify({
              plugins: [],
              features: { billing: options.billing },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.endsWith('/api/v1/auth/users/me')) {
          return new Response(
            JSON.stringify({
              ...membership,
              username: 'test',
              email: 'test@example.com',
              email_verified: true,
              permissions: null,
              ...(options.planChoiceMade === undefined
                ? {}
                : { plan_choice_made: options.planChoiceMade }),
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.includes('/api/v1/billing/plan-choice')) {
          return new Response(
            JSON.stringify({
              show: options.show === true,
              reason: options.show === true ? 'eligible' : 'answered',
              trial_days: 14,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.includes('/landing-content.json')) {
          return new Response(JSON.stringify({ pricing: { plans: [] } }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
      return seen;
    }

    async function mount(): Promise<ConsoleShell> {
      const el = (await fixture(
        html`<console-shell></console-shell>`
      )) as ConsoleShell;
      await el.updateComplete;
      return el;
    }

    it('replaces the whole console for somebody who has not chosen', async () => {
      drive({ billing: true, planChoiceMade: false, show: true });
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot?.querySelector('plan-choice-screen') !== null,
        'The plan choice never appeared'
      );

      // Full screen means full screen: no sidebar, no header, no banners and
      // no routed view underneath. A step you can walk around is not a step.
      expect(el.shadowRoot!.querySelector('.console-container')).to.not.exist;
      expect(el.shadowRoot!.querySelector('.sidebar-wrapper')).to.not.exist;
      expect(el.shadowRoot!.querySelector('console-header')).to.not.exist;
      expect(el.shadowRoot!.querySelector('slot')).to.not.exist;
      // And nothing to dismiss it with.
      expect(el.shadowRoot!.querySelector('sl-dialog#upgrade-modal')).to.not
        .exist;
    });

    it('hands the configured trial length to the screen', async () => {
      drive({ billing: true, planChoiceMade: false, show: true });
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot?.querySelector('plan-choice-screen') !== null,
        'The plan choice never appeared'
      );
      const screen = el.shadowRoot!.querySelector('plan-choice-screen') as any;
      expect(screen.trialDays).to.equal(14);
    });

    it('shows the console again once the choice is made, on the same route', async () => {
      drive({ billing: true, planChoiceMade: false, show: true });
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot?.querySelector('plan-choice-screen') !== null,
        'The plan choice never appeared'
      );

      el.shadowRoot!.querySelector('plan-choice-screen')!.dispatchEvent(
        new CustomEvent('plan-choice-made', { bubbles: true, composed: true })
      );
      await el.updateComplete;

      expect(el.shadowRoot!.querySelector('plan-choice-screen')).to.not.exist;
      expect(el.shadowRoot!.querySelector('.console-container')).to.exist;
    });

    it('never asks again once the profile says the choice was made', async () => {
      // The second login. The answer is on the user, so it holds on another
      // device and in another browser, and it costs no request at all.
      const seen = drive({ billing: true, planChoiceMade: true });
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot?.querySelector('.console-container') !== null,
        'The console never rendered'
      );
      expect(el.shadowRoot!.querySelector('plan-choice-screen')).to.not.exist;
      expect(
        seen.filter((u) => u.includes('billing/plan-choice'))
      ).to.have.length(0);
    });

    it('never asks an older server that does not send the field', async () => {
      const seen = drive({ billing: true });
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot?.querySelector('.console-container') !== null,
        'The console never rendered'
      );
      expect(el.shadowRoot!.querySelector('plan-choice-screen')).to.not.exist;
      expect(
        seen.filter((u) => u.includes('billing/plan-choice'))
      ).to.have.length(0);
    });

    it('takes the plugin word for it when the plugin says no', async () => {
      // An invited colleague: the profile has no stamp, but the plugin can
      // see that this member cannot buy for the account.
      drive({ billing: true, planChoiceMade: false, show: false });
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot?.querySelector('.console-container') !== null,
        'The console never rendered'
      );
      expect(el.shadowRoot!.querySelector('plan-choice-screen')).to.not.exist;
    });

    it('does not exist without the billing plugin (OSS default)', async () => {
      // The OSS contract: no screen, and NO REQUEST. Even a profile that
      // says the choice is open changes nothing, because a deployment that
      // sells nothing has no plan to choose.
      const seen = drive({ billing: false, planChoiceMade: false, show: true });
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot?.querySelector('.console-container') !== null,
        'The console never rendered'
      );
      expect(el.shadowRoot!.querySelector('plan-choice-screen')).to.not.exist;
      // Scoped to this feature's own route on purpose: other components in
      // the shell have their own OSS behaviour and their own tests, and a
      // blanket "no /billing/ request" here would fail for their reasons
      // rather than this one's.
      expect(
        seen.filter((u) => u.includes('billing/plan-choice'))
      ).to.have.length(0);
      expect(
        seen.filter((u) => u.includes('/landing-content.json'))
      ).to.have.length(0);
    });
  });
});
