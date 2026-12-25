import {
  html,
  fixture,
  fixtureCleanup,
  expect,
  waitUntil,
} from '@open-wc/testing';
import type { LitElement } from 'lit';
import sinon from 'sinon';
import { router, Router, LOCATION_CHANGED } from '../router';
import { CapabilityRouteGate } from '../lazy-routes';
import { invalidateApiCaches } from '../api';
import { unifiedWebSocketManager } from '../services/unified-websocket-manager';
import { resetConsolePreferencesForTest } from '../utils/console-preferences';
import type { ForgotPasswordView } from '../views/public/forgot-password-view';

import type { LitApp } from './lit-app';
import { consoleRouteLoaders } from './console-route-loaders';
import { publicRouteLoaders } from './public-route-loaders';
import './lit-app';

// Tag names rather than the element classes: a failing assertion on a class
// stalls the test runner's error reporting until the file times out.
const definedElements = (tags: string[]): string[] =>
  tags.filter((tag) => customElements.get(tag) !== undefined);

// These cases test the frame decision. Make both real elements available
// before mounting so an unfinished import cannot stand in for the gate.
async function prepareConsoleRoute(
  tag: keyof typeof consoleRouteLoaders
): Promise<void> {
  await Promise.all([
    consoleRouteLoaders['console-shell'](),
    consoleRouteLoaders[tag](),
  ]);
  expect(definedElements(['console-shell', tag])).to.eql([
    'console-shell',
    tag,
  ]);
}

/** Pages that load on demand can need longer than the default second. */
const SLOW = 5000;

describe('LitApp routing', () => {
  let fetchStub: sinon.SinonStub;

  before(() => {
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    // Keep late reads from disconnected fixtures off the test server.
    fetchStub = sinon.stub(window, 'fetch');
  });

  beforeEach(() => {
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
    localStorage.setItem('refreshToken', 'test-refresh-token');
    localStorage.setItem('preloop:disableTelemetry', 'true');

    fetchStub.reset();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/auth/users/me'))
        return Response.json({
          id: 'member',
          account_id: 'account',
          permissions: null,
        });
      if (url.includes('/api/v1/features')) {
        return new Response(JSON.stringify({ features: {}, permissions: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/agent-sessions') || url.includes('/runtime-sessions'))
        return Response.json({ items: [], total: 0 });
      // Endpoints that expect list payloads
      if (
        url.includes('/api/v1/approval-requests') ||
        url.includes('/api/v1/tools') ||
        url.includes('/api/v1/trackers') ||
        url.includes('/api/v1/ai-models') ||
        url.includes('/api/v1/mcp-servers')
      ) {
        return new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });

  afterEach(() => {
    // Disconnect while the fixture's credentials and stubs are still live.
    // Navigating to / here starts another landing page in the outgoing app.
    fixtureCleanup();
    router.setOutlet(null);
    router.unsubscribe();
    resetConsolePreferencesForTest();
    localStorage.clear();
    delete (window as any).BRAND_CONFIG;
    window.history.replaceState({}, '', '/');
  });

  after(() => {
    sinon.restore();
  });

  it('routes a failed SSO fragment to a generic sign-in error without accepting token fragments', async () => {
    localStorage.clear();
    window.history.replaceState(
      {},
      '',
      '/console#sso_error=sign_in_failed&access_token=untrusted'
    );
    const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
    await waitUntil(() => window.location.pathname === '/login');
    await waitUntil(() => !!el.shadowRoot!.querySelector('login-view'));
    const login = el.shadowRoot!.querySelector('login-view')!;
    await waitUntil(() =>
      login.shadowRoot!.textContent!.includes('Single sign-on failed')
    );
    expect(location.hash).to.equal('');
    expect(localStorage.getItem('accessToken')).to.equal(null);
  });

  it('keeps console pages out of the initial public page registration', () => {
    expect(
      definedElements([
        'profile-view',
        'agent-detail-view',
        'flow-execution-view',
      ])
    ).to.deep.equal([]);
  });

  // Mocha retries in the same window. Keep this check separate from navigation
  // because removing the fixture cannot unregister a lazy view.
  it('keeps rarely visited public pages out of the entry bundle', () => {
    // What a cold `/`, a prerendered page or the self-hosted `/login`
    // redirect paints first stays eager.
    expect(
      definedElements([
        'landing-view',
        'login-view',
        'static-view',
        'static-view-wrapper',
      ])
    ).to.have.length(4);
    // Everything else arrives with its route, so a console deep link never
    // downloads it.
    expect(definedElements(Object.keys(publicRouteLoaders))).to.deep.equal([]);
  });

  it('loads /forgot-password through its route and renders the form', async () => {
    const tag = 'forgot-password-view';
    const load = sinon.spy(publicRouteLoaders, tag);
    try {
      const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
      expect(load.called).to.equal(false);

      await router.render('/forgot-password', { history: 'push' });
      expect(load.calledOnce).to.equal(true);
      expect(definedElements(Object.keys(publicRouteLoaders))).to.deep.equal([
        tag,
      ]);
      const view = el.shadowRoot!.querySelector<ForgotPasswordView>(tag);
      expect(view).to.exist;
      await view!.updateComplete;
      expect(view!.shadowRoot!.querySelector('form')).to.exist;
    } finally {
      load.restore();
    }
  });

  it('loads a cold public Join route without mounting the console or accepting', async () => {
    localStorage.clear();
    history.replaceState(null, '', '/join-invitation');
    sessionStorage.setItem('pendingInvitation', 'synthetic');
    expect(definedElements(['join-invitation-view'])).to.deep.equal([]);
    fetchStub.callsFake(async (url) =>
      Response.json(
        String(url).endsWith('/invitations/public/synthetic')
          ? {
              is_valid: true,
              existing_account: true,
              email: 'member@example.com',
            }
          : { features: {} }
      )
    );
    try {
      const app = await fixture<LitApp>(html`<lit-app></lit-app>`);
      await waitUntil(() =>
        app.shadowRoot
          ?.querySelector('join-invitation-view')
          ?.shadowRoot?.textContent?.includes('Sign in to accept')
      );
      expect(definedElements(['console-shell'])).to.deep.equal([]);
      expect(location.pathname + location.search + location.hash).to.equal(
        '/join-invitation'
      );
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/invitations/accept'))
      ).to.equal(false);
    } finally {
      sessionStorage.removeItem('pendingInvitation');
    }
  });

  it('keeps the public Join route inert without the tab proof', async () => {
    localStorage.clear();
    sessionStorage.removeItem('pendingInvitation');
    history.replaceState(null, '', '/join-invitation');
    fetchStub.callsFake(async () => Response.json({ features: {} }));
    const app = await fixture<LitApp>(html`<lit-app></lit-app>`);
    await waitUntil(() =>
      app.shadowRoot
        ?.querySelector('join-invitation-view')
        ?.shadowRoot?.textContent?.includes('Open the invitation link')
    );
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/invitations/'))
    ).to.be.false;
    expect(definedElements(['console-shell'])).to.deep.equal([]);
  });

  it('redirects a disabled /register before fetching its chunk', async () => {
    invalidateApiCaches();
    fetchStub.callsFake(async (url: string) =>
      url.endsWith('/features')
        ? Response.json({
            features: { registration: false },
            permissions: [],
          })
        : Response.json({})
    );
    const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);
    Router.go('/register');
    await waitUntil(
      () => el.shadowRoot?.querySelector('login-view'),
      'Expected disabled registration to land on /login'
    );
    expect(window.location.pathname).to.equal('/login');
    expect(definedElements(['register-view'])).to.deep.equal([]);
    invalidateApiCaches();
  });

  it('loads /register and a cold SaaS /pricing through their route', async () => {
    invalidateApiCaches();
    (window as any).BRAND_CONFIG.edition = 'saas';
    const register = sinon.spy(publicRouteLoaders, 'register-view');
    const pricing = sinon.spy(publicRouteLoaders, 'public-pricing-view');
    try {
      const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
      for (const [path, tag, load, content] of [
        ['/register', 'register-view', register, 'form'],
        ['/pricing', 'public-pricing-view', pricing, 'main h1'],
      ] as const) {
        expect(load.called, `Loaded ${path} before navigation`).to.equal(false);

        // Router.go only reports dispatch. Bound the actual navigation and
        // first Lit update together, including a chunk that never arrives.
        let timer: number | undefined;
        const deadline = new Promise<never>((_, reject) => {
          timer = window.setTimeout(
            () => reject(new Error(`Timed out rendering ${path}`)),
            10_000
          );
        });
        try {
          await Promise.race([
            router.render(path, { history: 'push' }),
            deadline,
          ]);
          expect(load.calledOnce, `Expected one import for ${path}`).to.equal(
            true
          );
          expect(definedElements([tag])).to.deep.equal([tag]);
          expect(location.pathname).to.equal(path);
          const view = el.shadowRoot!.querySelector<LitElement>(tag);
          expect(view, `Expected ${path} to mount ${tag}`).to.exist;
          await Promise.race([view!.updateComplete, deadline]);
          expect(
            view!.shadowRoot!.querySelector(content),
            `Expected ${path} to render ${content}`
          ).to.exist;
        } finally {
          window.clearTimeout(timer);
        }
      }
    } finally {
      register.restore();
      pricing.restore();
      invalidateApiCaches();
    }
  });

  // Runs before any test that mounts the console: those leave lazy console
  // chunks loading after they finish, which would define these elements
  // behind this test's back.
  it('renders the landing page and /login without touching a console chunk', async () => {
    const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);
    await waitUntil(
      () => Boolean(el.shadowRoot?.querySelector('landing-view')),
      'Expected the landing page to render'
    );

    Router.go('/login');
    await waitUntil(
      () => Boolean(el.shadowRoot?.querySelector('login-view')),
      'Expected /login to render'
    );

    // The two doors an anonymous visitor uses. Neither may drag the console
    // in behind it; that is the whole point of the split.
    expect(
      definedElements(['console-shell', 'dashboard-view', 'agents-view'])
    ).to.deep.equal([]);
  });

  it('redirects a missing release directly to the published predecessor', async () => {
    (window as any).BRAND_CONFIG.edition = 'saas';
    (window as any).BRAND_CONFIG.blog_release_slugs = ['preloop-0-16-0'];
    window.history.replaceState({}, '', '/blog/preloop-0-17-1');
    const before = window.history.length;
    const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
    await waitUntil(() => window.location.pathname === '/blog/preloop-0-16-0');
    await waitUntil(() => !!el.shadowRoot!.querySelector('static-view'));
    expect((el.shadowRoot!.querySelector('static-view') as any).src).to.equal(
      '/content/blog/preloop-0-16-0.html'
    );
    expect(window.history.length).to.equal(before);
    expect(
      fetchStub
        .getCalls()
        .some((call) =>
          String(call.args[0]).includes('/content/blog/preloop-0-17-1')
        )
    ).to.equal(false);
    el.remove();
  });

  it('removes capability listeners on disconnect and restores one on reconnect', async () => {
    const sync = sinon.stub(CapabilityRouteGate.prototype, 'sync').resolves([]);
    try {
      const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
      const parent = el.parentElement!;
      window.history.replaceState({}, '', '/console');
      sync.resetHistory();
      window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
      expect(sync.callCount).to.equal(1);

      el.remove();
      sync.resetHistory();
      window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
      expect(sync.callCount).to.equal(0);

      parent.appendChild(el);
      await el.updateComplete;
      sync.resetHistory();
      window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
      expect(sync.callCount).to.equal(1);
      el.remove();
    } finally {
      sync.restore();
    }
  });

  it('cancels the deferred websocket connection when removed before the frame', async () => {
    const schedule = sinon.stub(window, 'requestAnimationFrame').returns(12345);
    const cancel = sinon.spy(window, 'cancelAnimationFrame');
    try {
      const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
      const connect = sinon.spy(el, 'connectWebSocket');
      el.remove();
      expect(cancel.calledWith(12345)).to.equal(true);
      // Even an already queued callback must not reconnect a removed app.
      const callback = schedule.firstCall.args[0] as FrameRequestCallback;
      callback(0);
      expect(connect.called).to.equal(false);
    } finally {
      schedule.restore();
      cancel.restore();
    }
  });

  it('reschedules websocket startup after an early disconnect, only once', async () => {
    const schedule = sinon.stub(window, 'requestAnimationFrame').returns(12345);
    try {
      const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
      const parent = el.parentElement!;
      const connect = sinon.spy(el, 'connectWebSocket');
      const initialSchedules = schedule.callCount;
      el.remove();
      parent.appendChild(el);
      await el.updateComplete;

      expect(schedule.callCount).to.equal(initialSchedules + 1);
      const callback = schedule.lastCall.args[0] as FrameRequestCallback;
      callback(0);
      expect(connect.callCount).to.equal(1);

      el.remove();
      parent.appendChild(el);
      await el.updateComplete;
      expect(schedule.callCount).to.equal(initialSchedules + 1);
      expect(connect.callCount).to.equal(1);
    } finally {
      schedule.restore();
    }
  });

  it('finishes a gated deep-link initialization after reconnecting', async () => {
    let release!: (routes: []) => void;
    let releaseResumed!: (routes: []) => void;
    const pending = new Promise<[]>((resolve) => {
      release = resolve;
    });
    const resumed = new Promise<[]>((resolve) => {
      releaseResumed = resolve;
    });
    const sync = sinon.stub(CapabilityRouteGate.prototype, 'sync').resolves([]);
    sync.onFirstCall().returns(pending);
    sync.onSecondCall().returns(resumed);
    const install = sinon.spy(router, 'setRoutes');
    try {
      window.history.replaceState({}, '', '/console/settings/subaccounts');
      const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
      const parent = el.parentElement!;
      el.remove();
      release([]);
      parent.appendChild(el);
      await el.updateComplete;
      await pending;
      await Promise.resolve();
      // The completion from before disconnect cannot install stale routes;
      // the fresh capability read made on reconnect must finish first.
      expect(install.callCount).to.equal(0);

      releaseResumed([]);
      await waitUntil(
        () => install.callCount === 1,
        'Route initialization was lost on reconnect'
      );
      await install.firstCall.returnValue;
    } finally {
      sync.restore();
      install.restore();
    }
  });

  it('does not install stale gated routes into a newer app outlet', async () => {
    let release!: (routes: []) => void;
    const pending = new Promise<[]>((resolve) => {
      release = resolve;
    });
    const sync = sinon
      .stub(CapabilityRouteGate.prototype, 'sync')
      .returns(pending);
    const install = sinon.spy(router, 'setRoutes');
    try {
      window.history.replaceState({}, '', '/console/settings/subaccounts');
      await fixture<LitApp>(html`<lit-app></lit-app>`);
      const current = await fixture<LitApp>(html`<lit-app></lit-app>`);
      release([]);
      await pending;
      await Promise.resolve();
      expect(install.callCount).to.equal(1);
      expect(router.getOutlet() === current.shadowRoot!.querySelector('main'))
        .to.be.true;
      await install.firstCall.returnValue;
    } finally {
      sync.restore();
      install.restore();
    }
  });

  it('puts the served title back when the reader leaves the console', async () => {
    const original = document.title;
    try {
      const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);
      await waitUntil(() =>
        Boolean(el.shadowRoot?.querySelector('landing-view'))
      );
      // A console page retitled the tab (view-header does this).
      document.title = 'Agents · Preloop';
      Router.go('/login');
      await waitUntil(
        () => Boolean(el.shadowRoot?.querySelector('login-view')),
        'Expected /login to render'
      );
      expect(document.title).to.equal(original);
    } finally {
      document.title = original;
    }
  });

  it('registers a nested console view on navigation and handles OAuth tokens', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/settings/profile#access_token=oauth-access&refresh_token=oauth-refresh'
    );
    const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);
    await waitUntil(
      () =>
        Boolean(el.shadowRoot?.querySelector('console-shell > profile-view')),
      'Expected the lazy profile route to render',
      { timeout: 5000 }
    );
    expect(customElements.get('profile-view')).to.exist;
    expect(localStorage.getItem('accessToken')).to.equal('oauth-access');
    expect(localStorage.getItem('refreshToken')).to.equal('oauth-refresh');
  });

  for (const [name, hint, goals] of [
    ['a new account', '&new_user=1&oauth_provider=google', ['Signup']],
    ['a returning user', '', []],
  ] as const) {
    it(`OAuth callback for ${name} fires ${goals.length} Signup goals`, async () => {
      const seen: Array<{ goal: string; url: string }> = [];
      const win = window as unknown as {
        plausible?: (goal: string) => void;
      };
      win.plausible = (goal) => seen.push({ goal, url: window.location.href });
      try {
        window.history.replaceState(
          {},
          '',
          `/console/settings/profile#access_token=oauth-access&refresh_token=oauth-refresh${hint}`
        );
        await fixture<HTMLElement>(html`<lit-app></lit-app>`);
        await waitUntil(
          () => localStorage.getItem('accessToken') === 'oauth-access',
          'Expected the OAuth tokens to be stored',
          { timeout: 5000 }
        );
        await waitUntil(
          () => !window.location.hash,
          'Expected the tokens to leave the URL'
        );
        expect(seen.map((entry) => entry.goal)).to.eql(goals);
        // The analytics script reports the page URL with the goal.
        for (const { url } of seen) expect(url).not.to.contain('oauth-');
      } finally {
        delete win.plausible;
      }
    });
  }

  it('redirects the legacy /console/onboarding route to /console/agents', async () => {
    window.history.replaceState({}, '', '/');
    const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
    await waitUntil(
      () => el.shadowRoot?.querySelector('landing-view'),
      'Expected the initial route to render before navigating',
      { timeout: 10000 }
    );

    Router.go('/console/onboarding');

    await waitUntil(
      () => window.location.pathname === '/console/agents',
      'Expected /console/onboarding to redirect to /console/agents',
      { timeout: 5000 }
    );

    expect(window.location.pathname).to.equal('/console/agents');
    // The onboarding view was deleted; the redirect is the only thing left of
    // that route, so nothing must render the old element.
    expect(document.querySelector('onboarding-view')).to.equal(null);
    expect(customElements.get('onboarding-view')).to.equal(undefined);
  });

  it('resolves the plan page and the emergency page', async () => {
    const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);

    Router.go('/console/settings/plan');
    await waitUntil(
      () => Boolean(el.shadowRoot?.querySelector('console-shell > plan-view')),
      'Expected the plan route to render',
      { timeout: 5000 }
    );

    Router.go('/console/settings/emergency');
    await waitUntil(
      () =>
        Boolean(el.shadowRoot?.querySelector('console-shell > emergency-view')),
      'Expected the emergency route to render',
      { timeout: 5000 }
    );
  });

  it('renders an unknown console path as a 404 inside the shell', async () => {
    const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);

    Router.go('/console/does-not-exist');

    // Inside console-shell, so the sidebar and header stay on screen.
    await waitUntil(
      () =>
        Boolean(el.shadowRoot?.querySelector('console-shell > not-found-view')),
      'Expected the console 404 to render inside the shell',
      { timeout: 5000 }
    );
    expect(window.location.pathname).to.equal('/console/does-not-exist');
  });

  it('names the console 404 in the tab, not the previous page', async () => {
    const original = document.title;
    try {
      const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);
      // The page the reader came from titled the tab (view-header does this).
      document.title = 'Agents · Preloop';

      Router.go('/console/does-not-exist');
      await waitUntil(
        () =>
          Boolean(
            el.shadowRoot?.querySelector('console-shell > not-found-view')
          ),
        'Expected the console 404 to render inside the shell',
        { timeout: 5000 }
      );
      expect(document.title).to.equal('Page not found · Preloop');
    } finally {
      document.title = original;
    }
  });

  it('keeps real console routes ahead of the console 404', async () => {
    const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);

    Router.go('/console/settings/emergency');
    await waitUntil(
      () =>
        Boolean(el.shadowRoot?.querySelector('console-shell > emergency-view')),
      'Expected the emergency route to render',
      { timeout: 5000 }
    );
    expect(el.shadowRoot?.querySelector('not-found-view')).to.equal(null);
  });

  it('still renders the bare 404 for an unknown public path', async () => {
    const el = await fixture<HTMLElement>(html`<lit-app></lit-app>`);

    Router.go('/no-such-page');
    await waitUntil(
      () => Boolean(el.shadowRoot?.querySelector('main > not-found-view')),
      'Expected the top-level 404',
      { timeout: 5000 }
    );
    expect(el.shadowRoot?.querySelector('console-shell')).to.equal(null);
  });

  for (const legacy of ['duplicates', 'assignments']) {
    it(`redirects the legacy /console/issues/${legacy} stub to Similar issues (B-20)`, async () => {
      await fixture(html`<lit-app></lit-app>`);

      Router.go(`/console/issues/${legacy}`);

      await waitUntil(
        () => window.location.pathname === '/console/issues',
        `Expected /console/issues/${legacy} to redirect`,
        { timeout: 5000 }
      );
      // The stub views were deleted (#1957); the redirect is all that is
      // left, so no element or lazy chunk exists for the old route.
      expect(document.querySelector(`${legacy}-view`)).to.equal(null);
      expect(customElements.get(`${legacy}-view`)).to.equal(undefined);
      expect(Object.keys(consoleRouteLoaders)).to.not.include(`${legacy}-view`);
    });
  }

  it('redirects the old bell link to the executions list', async () => {
    await fixture(html`<lit-app></lit-app>`);

    Router.go('/console/flow-executions');

    await waitUntil(
      () => window.location.pathname === '/console/flows/executions',
      'Expected /console/flow-executions to redirect',
      { timeout: 5000 }
    );
  });

  it('redirects the console pricing route to the plan page', async () => {
    await fixture(html`<lit-app></lit-app>`);

    Router.go('/console/pricing');

    await waitUntil(
      () => window.location.pathname === '/console/settings/plan',
      'Expected /console/pricing to redirect to the plan page',
      { timeout: 5000 }
    );
    expect(window.location.pathname).to.equal('/console/settings/plan');
  });

  it('registers markdown pages from BRAND_CONFIG.static_markdown_pages', async () => {
    (window as any).BRAND_CONFIG.static_markdown_pages = [
      { path: '/dora', src: '/content/dora.md' },
    ];
    const el = (await fixture(html`<lit-app></lit-app>`)) as HTMLElement;

    Router.go('/dora');

    await waitUntil(
      () => Boolean(el.shadowRoot?.querySelector('static-view')),
      'Expected /dora to render static-view from the injected page list',
      { timeout: 5000 }
    );

    const view = el.shadowRoot?.querySelector('static-view') as HTMLElement & {
      src?: string;
    };
    expect(view).to.exist;
    expect(view.src).to.equal('/content/dora.md');
  });

  it('keeps the previous Sessions default and respects explicit runtime links', async () => {
    await prepareConsoleRoute('agent-sessions-view');
    invalidateApiCaches();
    window.history.replaceState({}, '', '/console/sessions');
    const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
    const main = el.shadowRoot!.querySelector('main')!;
    await waitUntil(() => main.querySelector('agent-sessions-view'));
    const shell = main.querySelector('console-shell')!;
    await waitUntil(() => shell.shadowRoot?.querySelector('#console-nav'));
    await waitUntil(() => document.title.startsWith('Resume conversations'));
    expect(location.search).to.equal('');
    await router.render('/console/sessions?view=all');
    expect(main.querySelector('runtime-sessions-view')).to.exist;
    await router.render('/console/sessions?sessionId=example');
    expect(main.querySelector('runtime-sessions-view')).to.exist;
    expect(main.querySelector('console-shell')).to.equal(shell);
  });

  it('resolves new-only addresses once to a permitted classic host with the whole suffix', async () => {
    await prepareConsoleRoute('dashboard-view');
    invalidateApiCaches();
    window.history.replaceState({}, '', '/console/start?via=setup#step');
    const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
    const main = el.shadowRoot!.querySelector('main')!;
    await waitUntil(() => main.querySelector('dashboard-view'));
    const shell = main.querySelector('console-shell');
    expect(location.pathname + location.search + location.hash).to.equal(
      '/console?via=setup#step'
    );
    for (const path of ['plan', 'people/roles', 'settings/roles']) {
      await router.render('/console/' + path + '?via=review#step', {
        history: 'push',
      });
      expect(main.querySelector('console-shell')).to.equal(shell);
      expect(location.pathname + location.search + location.hash).to.equal(
        '/console?via=review#step'
      );
      expect(main.querySelector('dashboard-view')).to.exist;
    }
  });

  for (const [permissions, target] of [
    [['view_users'], '/console/people/roles'],
    [[], '/console'],
  ] as const) {
    it(
      'checks directory access before handing Roles to ' + target,
      async () => {
        const host = permissions.length
          ? 'classic-roles-view'
          : 'dashboard-view';
        await prepareConsoleRoute(host);
        resetConsolePreferencesForTest();
        invalidateApiCaches();
        fetchStub.callsFake(async (url: string) => {
          if (url.endsWith('/features'))
            return Response.json({
              features: { user_management: true, rbac: true },
            });
          if (url.includes('/users?')) return Response.json({ users: [] });
          if (url.includes('/roles?')) return Response.json({ roles: [] });
          if (url.endsWith('/auth/users/me'))
            return Response.json({
              id: 'member',
              account_id: 'one',
              permissions,
            });
          return Response.json([]);
        });
        window.history.replaceState(
          {},
          '',
          '/console/people/roles?sort=name#group'
        );
        const app = await fixture<LitApp>(html`<lit-app></lit-app>`);
        await waitUntil(() =>
          app.shadowRoot!.querySelector('console-shell > ' + host)
        );
        expect(location.pathname).to.equal(target);
        if (permissions.length) {
          await waitUntil(() =>
            app
              .shadowRoot!.querySelector(host)
              ?.shadowRoot?.textContent?.includes('available to compare')
          );
        } else {
          expect(
            fetchStub
              .getCalls()
              .some((c) => /\/users\?|\/roles$/.test(String(c.args[0])))
          ).to.be.false;
        }
        expect(location.search + location.hash).to.equal('?sort=name#group');
        expect(
          fetchStub
            .getCalls()
            .some((c) => String(c.args[0]).endsWith('/users/roles'))
        ).to.be.false;
      }
    );
  }

  for (const [permissions, leaf] of [
    [['view_approvals'], 'approvals-view'],
    [[], 'attention-view'],
  ] as const) {
    it(
      'opens a Decided bookmark on the permitted classic host ' + leaf,
      async () => {
        await prepareConsoleRoute(leaf);
        resetConsolePreferencesForTest();
        invalidateApiCaches();
        fetchStub.callsFake(async (url: string) => {
          if (url.endsWith('/features')) return Response.json({ features: {} });
          if (url.endsWith('/auth/users/me'))
            return Response.json({
              id: 'member',
              account_id: 'one',
              permissions,
            });
          return Response.json([]);
        });
        window.history.replaceState(
          {},
          '',
          '/console/inbox?state=decided#history'
        );
        const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
        await waitUntil(() =>
          el.shadowRoot!.querySelector('console-shell > ' + leaf)
        );
        expect(location.search + location.hash).to.equal(
          '?state=decided#history'
        );
        await router.render('/console/inbox/approvals?status=decided#history', {
          history: 'push',
        });
        expect(el.shadowRoot!.querySelector('console-shell > ' + leaf)).to
          .exist;
        expect(location.search + location.hash).to.equal(
          '?status=decided#history'
        );
      }
    );
  }

  function holdChoice(choice: boolean | null = true) {
    resetConsolePreferencesForTest();
    invalidateApiCaches();
    let release!: () => void;
    const pending = new Promise<void>((done) => (release = done));
    const calls: string[] = [];
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (!init?.method || init.method === 'GET') calls.push(url);
        if (
          url.includes('/agent-sessions') ||
          url.includes('/runtime-sessions')
        )
          return Response.json({ items: [], total: 0 });
        if (url.includes('/sessions/resolve'))
          return new Response(null, { status: 404 });
        if (url.endsWith('/console/outcomes'))
          return Response.json({
            revision: '1',
            choices: [],
            can_edit: true,
            landing: 'briefing',
            welcome_dismissed: false,
            legacy_intent: null,
            plan: false,
          });
        if (url.endsWith('/console/plan'))
          return Response.json({
            kind: 'none',
            outcomes: [],
            can_edit: true,
            rails: [],
            team: null,
            personal: null,
          });
        if (url.includes('/console/inbox/count'))
          return Response.json({ waiting: 0, decided: 0 });
        if (url.includes('/console/inbox'))
          return Response.json({ items: [], next_cursor: null });
        if (url.endsWith('/console/me')) {
          await pending;
          return Response.json({
            scope: 'one',
            pin_scope: 'personal',
            pins: [{ list: 'inbox', filters: { kind: 'failures' } }],
            revision: '1',
            new_console: choice,
            revealed: [],
          });
        }
        if (url.endsWith('/auth/users/me'))
          return Response.json({
            id: 'member',
            account_id: 'account',
            permissions: null,
          });
        if (url.endsWith('/account/details'))
          return Response.json({ id: 'account', organization_name: 'Example' });
        if (url.endsWith('/features')) return Response.json({ features: {} });
        if (url.endsWith('/console/navigation'))
          return Response.json({
            scope: 'one',
            children: { sessions: ['sessions'] },
            exists: {},
            sections: [],
          });
        return Response.json([]);
      }
    );
    return { calls, release };
  }

  function expectFrameReads(calls: string[], count: number): void {
    for (const path of ['/console/navigation', '/account/details']) {
      expect(
        calls.filter((url) => url.endsWith(path)),
        path
      ).to.have.length(count);
    }
  }

  for (const choice of [null, false]) {
    it(`keeps a Classic model link free of new frame reads (${choice})`, async () => {
      const { calls, release } = holdChoice(choice);
      const target =
        '/console/ai-models/abcd0000-0000-4000-8000-000000000001?pricing=edit';
      history.replaceState({}, '', target);
      const app = await fixture<LitApp>(html`<lit-app></lit-app>`);
      await waitUntil(() => calls.some((url) => url.endsWith('/console/me')));
      try {
        expectFrameReads(calls, 0);
      } finally {
        release();
      }
      await waitUntil(
        () =>
          app.shadowRoot!.querySelector('console-shell > ai-model-detail-view'),
        'page loaded',
        { timeout: SLOW }
      );
      const shell = app.shadowRoot!.querySelector('console-shell')!;
      await waitUntil(() => shell.shadowRoot?.querySelector('#console-nav'));
      expect(location.pathname + location.search).to.equal(target);
      expect(calls.filter((url) => url.endsWith('/console/me'))).to.have.length(
        1
      );
      expectFrameReads(calls, 0);
    });
  }

  for (const [path, leaf] of [
    ['', 'briefing-view'],
    ['/start', 'start-view'],
    ['/plan', 'rollout-plan'],
    ['/inbox', 'inbox-view'],
  ] as const) {
    it('resolves the frame before mounting ' + leaf, async () => {
      await prepareConsoleRoute(leaf);
      const { calls, release } = holdChoice();
      const target = '/console' + path + '?range=30d#selected';
      history.replaceState({}, '', target);
      const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
      const main = el.shadowRoot!.querySelector('main')!;
      try {
        await waitUntil(() => calls.some((url) => url.endsWith('/console/me')));
        expect(!!main.querySelector('console-shell')).to.be.false;
      } finally {
        release();
      }
      await waitUntil(
        () =>
          main
            .querySelector('console-shell > ' + leaf)
            ?.shadowRoot?.querySelector('h1'),
        `${leaf} rendered its heading after the frame choice`
      );
      if (!path) {
        await waitUntil(() =>
          main
            .querySelector(leaf)
            ?.shadowRoot?.querySelector('pinned-views')
            ?.shadowRoot?.querySelector('li .open')
        );
      }
      expect(location.pathname + location.search + location.hash).to.equal(
        target
      );
      expect(calls.filter((url) => url.endsWith('/console/me'))).to.have.length(
        1
      );
    });
  }

  for (const choice of [null, false, true]) {
    it(`opens Roles without user management and follows the alias (frame=${choice})`, async () => {
      const { release } = holdChoice(choice);
      fetchStub
        .withArgs('/api/v1/roles')
        .callsFake(async () => Response.json({ roles: [], total: 0 }));
      fetchStub
        .withArgs('/api/v1/features')
        .callsFake(async () => Response.json({ features: { rbac: true } }));
      fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
        Response.json({
          id: 'member',
          account_id: 'account',
          permissions: ['view_users'],
        })
      );
      fetchStub.withArgs('/api/v1/console/navigation').callsFake(async () =>
        Response.json({
          scope: 'one',
          children: { people: ['roles'] },
          exists: { people: true },
          sections: [],
        })
      );
      fetchStub
        .withArgs('/api/v1/roles?include_permissions=true')
        .callsFake(async () =>
          Response.json({
            roles: [
              {
                id: 'one',
                name: 'reader',
                is_system_role: false,
                permissions: ['view_tools'],
              },
            ],
            permissions: [{ name: 'view_tools', category: 'tools' }],
            can_manage: true,
          })
        );
      history.replaceState(
        {},
        '',
        choice ? '/console/people/roles' : '/console/settings/roles'
      );
      const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
      release();
      const shell = () => el.shadowRoot!.querySelector('console-shell');
      if (choice) {
        const link = () =>
          shell()
            ?.querySelector('roles-view')
            ?.shadowRoot?.querySelector<HTMLAnchorElement>(
              'a[href*="editor=custom"]'
            );
        await waitUntil(() => !!link(), 'page loaded', { timeout: SLOW });
        await router.render(link()!.getAttribute('href')!);
        expect(customElements.get('roles-view')).not.to.equal(
          customElements.get('classic-roles-view')
        );
      }
      const page = () =>
        shell()?.querySelector('classic-roles-view')?.shadowRoot;
      await waitUntil(
        () => !!page()?.querySelector('[data-edit]'),
        'role catalogue',
        { timeout: 5000 }
      );
      expect(page()!.textContent).to.include('Reader');
      expect(page()!.host.checkVisibility()).to.be.true;
      page()!.querySelector<HTMLElement>('[data-edit]')!.click();
      await waitUntil(() => !!page()?.querySelector('form'));
      page()!.querySelector<HTMLElement>('form sl-button')!.click();
      await waitUntil(() => !page()?.querySelector('form'));
      await router.render('/console/people/%72oles?filter=tools#access', {
        history: 'push',
      });
      expect(location.pathname).to.equal('/console/people/roles');
      expect(location.hash).to.equal('#access');
      expect(shell()!.querySelector('user-detail-view')).to.be.null;
      expect(
        fetchStub
          .getCalls()
          .some(
            (c) =>
              c.args[1]?.method === 'POST' &&
              String(c.args[0]).includes('/roles')
          )
      ).to.be.false;
    });
  }

  it('refuses the Roles alias without RBAC before any catalogue read', async () => {
    const { release, calls } = holdChoice(true);
    history.replaceState({}, '', '/console/people/roles');
    const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
    release();
    await waitUntil(
      () =>
        el
          .shadowRoot!.querySelector('roles-view')
          ?.shadowRoot?.textContent?.includes('no role controls'),
      'page loaded',
      { timeout: SLOW }
    );
    expect(calls.some((url) => url.includes('/roles'))).to.be.false;
  });

  it('resolves a cold Sessions link once, after the frame and identity', async () => {
    await prepareConsoleRoute('runtime-sessions-view');
    const { calls, release } = holdChoice();
    const target = '/console/sessions?range=week#selected';
    window.history.replaceState({}, '', target);
    const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
    const main = el.shadowRoot!.querySelector('main')!;
    try {
      await waitUntil(() => calls.some((url) => url.endsWith('/console/me')));
      expectFrameReads(calls, 0);
      expect(!!main.querySelector('agent-sessions-view,runtime-sessions-view'))
        .to.be.false;
      expect(
        main
          .querySelector('console-shell')
          ?.shadowRoot?.querySelector('#console-nav')
      ).not.to.exist;
    } finally {
      release();
    }
    await waitUntil(() => main.querySelector('runtime-sessions-view'));
    const shell = main.querySelector('console-shell')!;
    await waitUntil(() =>
      shell.shadowRoot?.querySelector('console-navigation')
    );
    expect(location.pathname + location.search + location.hash).to.equal(
      target
    );
    expect(calls.filter((url) => url.endsWith('/console/me'))).to.have.length(
      1
    );
    expect(
      shell.shadowRoot!.querySelector('.frame-account')?.textContent?.trim()
    ).to.equal('Example');
    expectFrameReads(calls, 1);
    // An unpositioned alias lets the case choose Replay for ended recordings.
    // Keep an explicit mode, the active range and the fragment on either path.
    for (const path of ['sessions', 'runtime-sessions']) {
      for (const mode of ['', '&mode=live', '&mode=replay', '&mode=optimize']) {
        const suffix = '/example?range=last-7' + mode + '#selected';
        await router.render('/console/' + path + suffix, { history: 'push' });
        expect(location.pathname + location.search + location.hash).to.equal(
          '/console/sessions' + suffix
        );
        expect(main.querySelector('session-case-view')).to.exist;
        expect(main.querySelector('console-shell')).to.equal(shell);
      }
    }
    await router.render('/console/sessions?view=continue');
    expect(main.querySelector('agent-sessions-view')).to.exist;
    expect(main.querySelector('console-shell')).to.equal(shell);
  });

  for (const tab of ['clients', 'workflows']) {
    it(
      'does not open a remembered ' + tab + ' tab on a cold Tools link',
      async () => {
        await prepareConsoleRoute('tools-view');
        const { calls, release } = holdChoice();
        localStorage.setItem('preloop.tools.tab', tab);
        window.history.replaceState({}, '', '/console/tools');
        const el = await fixture<LitApp>(html`<lit-app></lit-app>`);
        const main = el.shadowRoot!.querySelector('main')!;
        try {
          await waitUntil(() =>
            calls.some((url) => url.endsWith('/console/me'))
          );
          expect(main.querySelector('tools-view') !== null).to.be.false;
          expectFrameReads(calls, 0);
        } finally {
          release();
        }
        await waitUntil(() => main.querySelector('tools-view'));
        expectFrameReads(calls, 1);
        expect(main.querySelector('tools-view')!['activeTab']).to.equal('mcp');
        expect(location.search).not.to.contain(tab);
      }
    );
  }
});
