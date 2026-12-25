import { quiet } from '../utils/when-quiet';
import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys } from '@web/test-runner-commands';
import { getUserProfile, invalidateApiCaches, signOut } from '../api';
import { currentConsoleSession } from '../console-session';
import { router } from '../router';
import { unifiedWebSocketManager } from '../services/unified-websocket-manager';
import {
  consoleSwitchState,
  getConsolePreferences,
  resetConsolePreferencesForTest,
  setNewConsole,
} from '../utils/console-preferences';
import { beginOverviewShell } from '../utils/overview-bootstrap';
import { AppHeader } from './app-header';
import { consoleRouteLoaders } from './console-route-loaders';
import './lit-app';

const profile = (account = 'one'): Response =>
  Response.json({
    id: 'member-' + account,
    account_id: account,
    permissions: [],
  });

describe('console entry with the prerendered landing page', () => {
  const start = location.href;
  let read: sinon.SinonStub;
  let refresh: sinon.SinonStub;
  let choice: sinon.SinonStub;
  let overview: string;
  let requests: string[];
  let modern: boolean;
  let app: HTMLElement;
  const shell = (): HTMLElement | null =>
    app.shadowRoot!.querySelector('console-shell');
  const panel = (): HTMLElement | null | undefined =>
    shell()?.shadowRoot?.querySelector('permission-denied');
  const attempts = (path: string): number =>
    requests.filter((request) => request === path).length;
  const privateReads = (): string[] =>
    requests.filter(
      (request) =>
        request.startsWith('GET /api/v1/') &&
        !/\/(auth\/users\/me|features)$/.test(request)
    );

  beforeEach(() => {
    resetConsolePreferencesForTest();
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'fixture');
    localStorage.setItem('preloop:disableTelemetry', 'true');
    Object.assign(window, {
      BRAND_CONFIG: {
        edition: 'saas',
        name: 'Example',
        branding: {},
        social: {},
      },
    });
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    modern = true;
    requests = [];
    read = sinon.stub().callsFake(() => profile());
    refresh = sinon.stub();
    choice = sinon.stub().callsFake(() =>
      Response.json({
        scope: 'scope',
        revision: '1',
        new_console: modern,
        revealed: [],
        sections: {},
        pins: [],
        show_everything: false,
      })
    );
    overview = '{"paths":[]}\n';
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      const path = new URL(String(url), location.origin).pathname;
      requests.push((init?.method ?? 'GET') + ' ' + path);
      if (path.endsWith('/auth/users/me')) return read();
      if (path.endsWith('/auth/refresh')) return refresh();
      if (path.endsWith('/features'))
        return Response.json({
          features: { policies_console: true, billing: true },
        });
      if (path.endsWith('/console/me')) {
        if (init?.method === 'PATCH')
          modern = JSON.parse(String(init.body)).new_console ?? modern;
        return choice();
      }
      if (path.endsWith('/console/navigation'))
        return Response.json({
          scope: 'scope',
          permission_revision: '1',
          children: { home: ['briefing'] },
          exists: {},
          sections: [],
        });
      if (path.endsWith('/overview/shell')) return new Response(overview);
      if (path.endsWith('/console/inbox'))
        return Response.json({ scope: 'scope', items: [], next_cursor: null });
      if (path.endsWith('/delivery/definition'))
        return new Response(null, { status: 503 });
      return new Response(null, { status: 404 });
    });
  });

  afterEach(() => {
    quiet.ms = 2_500;
    fixtureCleanup();
    router.setOutlet(null);
    router.unsubscribe();
    sinon.restore();
    resetConsolePreferencesForTest();
    invalidateApiCaches();
    localStorage.clear();
    Reflect.deleteProperty(window, 'BRAND_CONFIG');
    history.replaceState(null, '', start);
  });

  /** Mount without waiting for a profile or refresh deliberately held by a test. */
  async function beginEntry(
    url = '/console?range=7d#home'
  ): Promise<{ rendered: Promise<void> }> {
    history.replaceState(null, '', url);
    const check = sinon.spy(AppHeader.prototype, 'checkAuth');
    const install = sinon.spy(router, 'setRoutes');
    // The slotted landing view upgrades before lit-app in the built document.
    const landing = await fixture(
      html`<landing-view><div slot="hero-title">Example</div></landing-view>`
    );
    app = await fixture<HTMLElement>(
      html`<lit-app data-ssr-route="/">${landing}</lit-app>`
    );
    expect(check.called).to.be.true;
    expect(check.firstCall.thisValue.isConnected).to.be.false;
    // fixture() waits for LitApp's update, not the initial lazy navigation.
    expect(install.calledOnce).to.be.true;
    return { rendered: install.firstCall.returnValue };
  }

  async function enter(url?: string): Promise<void> {
    const { rendered } = await beginEntry(url);
    await rendered;
  }

  /** Keep the real keyboard navigation and wait for its imports before checking focus. */
  async function pressEnter(): Promise<void> {
    const render = sinon.spy(router, 'render');
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => render.called, 'Enter starts navigation');
    await render.firstCall.returnValue;
  }

  function expectSignOuts(posts: number, resets: number): void {
    expect(attempts('POST /api/v1/auth/logout')).to.equal(posts);
    expect(attempts('GET /logout')).to.equal(resets);
    expect(!!localStorage.getItem('accessToken')).to.equal(!resets);
  }

  async function recoverByKeyboard(): Promise<void> {
    await waitUntil(
      () => panel()?.shadowRoot?.activeElement?.localName === 'h2'
    );
    await sendKeys({ press: 'Tab' });
    expect(panel()!.shadowRoot!.activeElement?.localName).to.equal('sl-button');
    await pressEnter();
    await waitUntil(
      () =>
        shell()?.querySelector('briefing-view')?.shadowRoot?.activeElement
          ?.localName === 'h1',
      'Home receives focus after the lazy route loads',
      { timeout: 5000 }
    );
    expect(location.pathname).to.equal('/console');
    expectSignOuts(0, 0);
  }

  it('does not restore the Console link from a previous header check', async () => {
    let finish!: (response: Response) => void;
    read
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    read.onSecondCall().resolves(new Response(null, { status: 403 }));
    const header = await fixture<AppHeader>(html`<app-header></app-header>`);
    const old = header.checkAuth();
    window.dispatchEvent(new Event('auth-change'));
    await getUserProfile().catch(() => null);
    finish(profile());
    await old;
    await header.updateComplete;
    expect(header.shadowRoot!.querySelector('sl-button[href="/console"]')).not
      .to.exist;
    expect(header.shadowRoot!.querySelector('sl-button[href="/login"]')).to
      .exist;
    expectSignOuts(0, 0);
  });

  it('recovers by keyboard from a failed profile in the startup stream', async () => {
    const url = '/api/v1/auth/users/me';
    overview = [
      JSON.stringify({ paths: [url] }),
      JSON.stringify({ url, status: 503, body: '{}', headers: {} }),
      '',
    ].join('\n');
    history.replaceState(null, '', '/console');
    beginOverviewShell();
    await enter();
    await waitUntil(panel, 'First shell import', { timeout: 5000 });
    expect(read.callCount).to.equal(0);
    await recoverByKeyboard();
    expect(read.callCount).to.equal(1);
  });

  it('focuses the visible route denial and returns Home without reading policies', async () => {
    await enter('/console/rules');
    await waitUntil(panel, 'First guarded route import', { timeout: 5000 });
    expect(panel()!.shadowRoot!.querySelector('h2')!.textContent).to.equal(
      'Permission required'
    );
    expect(shell()!.shadowRoot!.querySelector('slot:not([name])')).not.to.exist;
    expect(requests.some((url) => /policies|tool-access-rules/.test(url))).to.be
      .false;
    await recoverByKeyboard();
    expect(read.callCount).to.equal(1);
  });

  it('keeps a late Home import out of a replacement app', async () => {
    await consoleRouteLoaders['console-shell']();
    const delivery = Promise.withResolvers<void>();
    const load = consoleRouteLoaders['briefing-view'];
    const delayed = sinon
      .stub(consoleRouteLoaders, 'briefing-view')
      .callsFake(async () => {
        await delivery.promise;
        return load();
      });
    const { rendered } = await beginEntry();
    const outgoing = app;
    try {
      await waitUntil(() => delayed.called, 'Home requested its module');
      expect(!!shell()?.querySelector('briefing-view')).to.be.false;
      outgoing.remove();
      history.replaceState(null, '', '/login');
      app = await fixture<HTMLElement>(html`<lit-app></lit-app>`);
      await waitUntil(() => app.shadowRoot?.querySelector('main > login-view'));
    } finally {
      delivery.resolve();
      await rendered;
    }
    expect(location.pathname).to.equal('/login');
    expect(
      app.shadowRoot!.querySelector('main')!.firstElementChild?.localName
    ).to.equal('login-view');
    expect(!!outgoing.shadowRoot!.querySelector('briefing-view')).to.be.false;
    expect(currentConsoleSession() === null).to.be.true;
  });

  for (const [reason, reply] of [
    ['unavailable', () => new Response(null, { status: 503 })],
    [
      'offline',
      () => {
        throw new TypeError('Offline');
      },
    ],
    [
      'timeout',
      () => {
        throw new DOMException('Timed out', 'TimeoutError');
      },
    ],
    ['missing profile', () => Response.json({})],
    [
      'missing permissions',
      () => Response.json({ id: 'member', account_id: 'one' }),
    ],
    ['denied', () => new Response(null, { status: 403 })],
  ] as const) {
    it('holds back both the page and navigation when ' + reason, async () => {
      read.callsFake(reply);
      await enter();
      await waitUntil(() => panel() || location.pathname === '/login');
      expectSignOuts(0, 0);
      expect(read.callCount).to.equal(1);
      expect(location.pathname + location.search + location.hash).to.equal(
        '/console?range=7d#home'
      );
      expect(shell()?.childElementCount).to.equal(0);
      expect(currentConsoleSession() === null).to.be.true;
      expect(
        shell()?.shadowRoot?.querySelector(
          'console-header,console-navigation,nav,slot'
        )
      ).not.to.exist;
      expect(privateReads()).to.eql([]);
      const root = panel()!.shadowRoot!;
      const title = root.querySelector('h2')!;
      expect(title.textContent).to.equal(
        reason === 'denied'
          ? 'Permission required'
          : 'Navigation could not load'
      );
      expect(root.activeElement === title).to.be.true;
    });
  }

  for (const enabled of [true, false]) {
    const leaf = enabled ? 'briefing-view' : 'dashboard-view';

    async function enterVerifiedHome(): Promise<void> {
      modern = enabled;
      quiet.ms = 0;
      await enter();
      // The shell's banner reads usage after the overview manifest. On an
      // empty classic account the welcome wizard also reads the cached profile.
      // Let both start under the original identity before replacing it.
      await waitUntil(
        () =>
          attempts('GET /api/v1/billing/nudges') > 0 &&
          shell()
            ?.querySelector(leaf)
            ?.shadowRoot?.querySelector(
              enabled ? 'h1' : 'preloop-deploy-wizard'
            ),
        `${leaf} rendered for the original account`
      );
      expect(read.callCount).to.equal(1);
    }

    it(`disconnects Home while verifying another account, switch ${enabled}`, async () => {
      await enterVerifiedHome();
      const previous = shell()!.firstElementChild!;
      const cache = currentConsoleSession()!.cache;
      const pending = Promise.withResolvers<Response>();
      read.onSecondCall().returns(pending.promise);
      requests.length = 0;
      localStorage.setItem('accessToken', 'replacement');
      window.dispatchEvent(new Event('auth-change'));
      await waitUntil(() => read.callCount === 2);
      expect(cache.disposed).to.be.true;
      expect(previous.isConnected).to.be.false;
      expect(currentConsoleSession() === null).to.be.true;
      expect(privateReads()).to.eql([]);
      pending.resolve(profile('two'));
      await waitUntil(() => shell()?.querySelector(leaf));
      expect(currentConsoleSession()?.cache.scope.account).to.equal('two');
      expectSignOuts(0, 0);
    });

    it(`defers private reads on a cold protected route, switch ${enabled}`, async () => {
      modern = enabled;
      const target = '/console/settings/profile?from=home#account';
      const pending = Promise.withResolvers<Response>();
      read.onFirstCall().returns(pending.promise);
      const { rendered } = await beginEntry(target);
      await waitUntil(() => read.called);
      expect(!!shell()?.firstElementChild).to.be.false;
      pending.resolve(new Response(null, { status: 503 }));
      await rendered;
      await waitUntil(panel);
      expect(privateReads()).to.eql([]);
      expect(!!shell()?.firstElementChild).to.be.false;
      expect(currentConsoleSession() === null).to.be.true;
      expectSignOuts(0, 0);
      await sendKeys({ press: 'Tab' });
      await pressEnter();
      await waitUntil(() => shell()?.querySelector('profile-view'));
      expect(currentConsoleSession()?.enabled).to.equal(enabled);
      expect(location.pathname + location.search + location.hash).to.equal(
        target
      );
      expect(read.callCount).to.equal(2);
      expectSignOuts(0, 0);
    });

    it(`retains a verified Home through a 503 and one recheck, switch ${enabled}`, async () => {
      await enterVerifiedHome();
      const page = shell()!.firstElementChild;
      const cache = currentConsoleSession()!.cache;
      read.onSecondCall().resolves(new Response(null, { status: 503 }));
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
        shouldClearNativeTimers: true,
      });
      try {
        window.dispatchEvent(
          new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
        );
        await getUserProfile().catch(() => null);
        await clock.tickAsync(999);
        expect(read.callCount).to.equal(2);
        expect(currentConsoleSession()?.cache === cache).to.be.true;
        await clock.tickAsync(1);
        expect(read.callCount).to.equal(3);
        await clock.tickAsync(1000);
        expect(read.callCount).to.equal(3);
        expect(currentConsoleSession()?.cache === cache).to.be.true;
        expect(shell()!.firstElementChild === page).to.be.true;
        expect(panel()).not.to.exist;
        expectSignOuts(0, 0);
      } finally {
        clock.restore();
      }
    });

    it(
      'recovers once into the saved frame and keeps it warm, switch ' + enabled,
      async () => {
        modern = enabled;
        read.onFirstCall().resolves(new Response(null, { status: 503 }));
        await enter();
        await waitUntil(() => panel());
        const button = panel()!.shadowRoot!.querySelector('sl-button')!;
        button.click();
        button.click();
        await waitUntil(() => shell()?.querySelector(leaf), leaf, {
          timeout: 5000,
        });
        expect(location.pathname + location.search + location.hash).to.equal(
          '/console?range=7d#home'
        );
        expect(attempts('GET /api/v1/console/me')).to.equal(1);
        expect(attempts('GET /api/v1/console/navigation')).to.equal(+enabled);
        if (!enabled)
          expect(attempts('GET /api/v1/account/details')).to.equal(0);
        await router.render('/console/settings/profile');
        await router.render('/console');
        expect(shell()?.querySelector(leaf)).to.exist;
        expect(read.callCount).to.equal(2);
        expect(attempts('GET /api/v1/overview/shell')).to.equal(1);
        // The pinned views read on entry are still fresh on the way back.
        expect(attempts('GET /api/v1/console/me')).to.equal(1);
        expectSignOuts(0, 0);
      }
    );
  }

  for (const status of [403, 404, 503]) {
    it(`keeps verified Classic routes after a preference reread returns ${status}`, async () => {
      modern = false;
      choice.onSecondCall().resolves(new Response(null, { status }));
      await enter('/console/settings/profile');
      await waitUntil(() => shell()?.querySelector('profile-view'));
      const cache = currentConsoleSession()!.cache;
      window.dispatchEvent(
        new StorageEvent('storage', { key: 'preloop.console.changed' })
      );
      await router.render('/console/settings/appearance', { history: 'push' });
      expect(choice.callCount).to.equal(2);
      expectSignOuts(0, 0);
      expect(getConsolePreferences().scope).to.equal('');
      expect(consoleSwitchState()).to.equal('hidden');
      expect(cache.disposed).to.be.true;
      expect(shell()?.shadowRoot?.querySelector('#console-nav')).to.exist;
      expect(shell()?.querySelector('appearance-view')).to.exist;
      expect(attempts('GET /api/v1/console/navigation')).to.equal(0);
      expect(attempts('GET /api/v1/account/details')).to.equal(0);
      await router.render('/console/rules', { history: 'push' });
      await waitUntil(panel);
      expect(panel()!.shadowRoot!.querySelector('h2')!.textContent).to.equal(
        'Permission required'
      );
      expect(requests.some((url) => /policies|tool-access-rules/.test(url))).to
        .be.false;
    });
  }

  it('leaves a failed Delivery read without loading Briefing or retaining Retry', async () => {
    const briefing = sinon.stub(consoleRouteLoaders, 'briefing-view').rejects();
    await enter('/console/delivery?range=7d#preview');
    const delivery = shell()!.querySelector('delivery-definition-view')!;
    await waitUntil(() => delivery.shadowRoot?.textContent?.includes('Retry'));
    const retry = delivery.shadowRoot!.querySelector('button')!;
    expect(await setNewConsole(false)).to.be.true;
    await waitUntil(() => shell()?.querySelector('dashboard-view'));
    expect(delivery.isConnected || briefing.called).to.be.false;
    expect(location.pathname + location.search + location.hash).to.equal(
      '/console?range=7d#preview'
    );
    expect(attempts('PATCH /api/v1/console/me')).to.equal(1);
    retry.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(
      attempts('GET /api/v1/console/briefing/delivery/definition')
    ).to.equal(1);
  });

  it('resolves a sibling opt-out before opening another New page', async () => {
    await enter('/console/delivery');
    modern = false;
    window.dispatchEvent(
      new StorageEvent('storage', { key: 'preloop.console.changed' })
    );
    expect(shell()!.querySelector('delivery-definition-view')).to.exist;
    await router.render('/console/map?view=table#node', { history: 'push' });
    expect(shell()!.querySelector('dashboard-view')).to.exist;
    expect(location.pathname + location.search + location.hash).to.equal(
      '/console?view=table#node'
    );
    expect(attempts('GET /api/v1/console/map')).to.equal(0);
    expect(attempts('PATCH /api/v1/console/me')).to.equal(0);
  });

  it('keeps unsaved delivery rules and sends nothing on Stay', async () => {
    (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/\/delivery\/definition\?/))
      .resolves(
        Response.json({
          scope: 'scope',
          revision: 1,
          can_manage: true,
          available: ['merge'],
          rules: [{ kind: 'merge', label: 'All requests', available: true }],
          result: {
            headline: 1,
            coverage: {},
            details: { counts: {} },
            items: [],
          },
        })
      );
    await enter('/console/delivery');
    const root = shell()!.querySelector(
      'delivery-definition-view'
    )!.shadowRoot!;
    const remove = () =>
      root.querySelector<HTMLButtonElement>('[aria-label^="Remove "]');
    await waitUntil(remove);
    remove()!.click();
    await waitUntil(() => root.textContent?.includes('Unsaved rules'));
    const leaving = setNewConsole(false);
    const stay = () =>
      root
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>('.cancel');
    await waitUntil(stay);
    stay()!.click();
    expect(await leaving).to.be.false;
    expect(location.pathname).to.equal('/console/delivery');
    expect(root.textContent).to.contain('Unsaved rules');
    expect(attempts('PATCH /api/v1/console/me')).to.equal(0);
  });

  it('offers a voluntary settings link on a failed New leaf', async () => {
    sinon.stub(consoleRouteLoaders, 'home-map').rejects();
    await enter('/console/map?view=table#node');
    const panel = app.shadowRoot!.querySelector('route-load-error')!;
    await panel.updateComplete;
    const link = panel.shadowRoot!.querySelector('a')!;
    expect(link.getAttribute('href')).to.equal('/console/settings/appearance');
    expect(shell()).to.equal(null);
    link.focus();
    await pressEnter();
    await waitUntil(() => shell()?.querySelector('appearance-view'));
    expect(attempts('PATCH /api/v1/console/me')).to.equal(0);
    expect(shell()!.shadowRoot!.querySelector('console-header')).to.exist;
  });

  for (const path of ['map', 'delivery', 'start', 'plan']) {
    it(`replaces the old ${path} address on Classic history traversal`, async () => {
      modern = false;
      await enter('/console/settings/appearance');
      const url = '/console/' + path + '?range=7d#preview';
      history.replaceState({ step: 1 }, '', url);
      await router.render(url, { history: 'none' });
      expect(shell()!.querySelector('dashboard-view')).to.exist;
      expect(location.pathname + location.search + location.hash).to.equal(
        '/console?range=7d#preview'
      );
      expect(history.state.step).to.equal(1);
      expect(attempts('PATCH /api/v1/console/me')).to.equal(0);
    });
  }

  it('still expires a Classic session on a definitive preference 401', async () => {
    modern = false;
    choice.onSecondCall().resolves(new Response(null, { status: 401 }));
    await enter('/console/settings/profile');
    await waitUntil(() => shell()?.querySelector('profile-view'));
    window.dispatchEvent(
      new StorageEvent('storage', { key: 'preloop.console.changed' })
    );
    await router.render('/console/settings/appearance', { history: 'push' });
    await waitUntil(() => location.pathname === '/login');
    expectSignOuts(0, 1);
    expect(currentConsoleSession() === null).to.be.true;
    expect(attempts('GET /api/v1/console/navigation')).to.equal(0);
  });

  it('lets a definitive 401 expire the session exactly once', async () => {
    read.callsFake(() => new Response(null, { status: 401 }));
    await enter();
    await waitUntil(() => location.pathname === '/login');
    expectSignOuts(0, 1);
    expect(read.callCount).to.equal(1);
  });

  it('resumes Home after successful renewal without signing out', async () => {
    localStorage.setItem('refreshToken', 'fixture');
    read.onFirstCall().resolves(new Response(null, { status: 401 }));
    refresh.resolves(
      Response.json({ access_token: 'renewed', refresh_token: 'renewed' })
    );
    await enter();
    await waitUntil(() => shell()?.querySelector('briefing-view'));
    expectSignOuts(0, 0);
    expect(refresh.callCount).to.equal(1);
    expect(currentConsoleSession()?.cache.scope.account).to.equal('one');
  });

  it('withdraws a warm profile on denial and verifies it again on Retry', async () => {
    await enter();
    await waitUntil(() => shell()?.querySelector('briefing-view'));
    const cache = currentConsoleSession()!.cache;
    read.onSecondCall().resolves(new Response(null, { status: 403 }));
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    await waitUntil(() => panel());
    expect(cache.disposed).to.be.true;
    expect(!!shell()?.firstElementChild).to.be.false;
    expect(shell()?.shadowRoot?.querySelector('console-header,nav,slot')).not.to
      .exist;
    expectSignOuts(0, 0);
    await recoverByKeyboard();
    expect(read.callCount).to.equal(3);
    expect(currentConsoleSession()?.cache.scope.account).to.equal('one');
  });

  it('does not replay a late 401 before the storage event arrives', async () => {
    let finish!: (response: Response) => void;
    read
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const old = getUserProfile().catch(() => null);
    await waitUntil(() => read.called);
    localStorage.setItem('accessToken', 'replacement');
    finish(new Response(null, { status: 401 }));
    expect(await old).to.equal(null);
    expect(read.callCount).to.equal(1);
    expect(refresh.callCount).to.equal(0);
    expectSignOuts(0, 0);
  });

  for (const status of [401, 403, 503]) {
    it('handles a profile 401 followed by refresh ' + status, async () => {
      localStorage.setItem('refreshToken', 'fixture');
      read.callsFake(() => new Response(null, { status: 401 }));
      refresh.callsFake(() => new Response(null, { status }));
      await enter();
      const expired = status !== 503;
      await waitUntil(() =>
        expired ? location.pathname === '/login' : panel()
      );
      expectSignOuts(0, +expired);
      expect(refresh.callCount).to.equal(expired ? 1 : 2);
      expect(read.callCount).to.equal(1);
    });
  }

  for (const logout of [false, true]) {
    const boundary = logout ? 'explicit sign-out' : 'account change';
    for (const phase of ['profile', 'refresh'] as const) {
      for (const status of phase === 'profile'
        ? [200, 401, 403, 503]
        : [200, 401]) {
        it(`discards a delayed ${phase} ${status} after ${boundary}`, async () => {
          let finish!: (response: Response) => void;
          const delayed = new Promise<Response>(
            (resolve) => (finish = resolve)
          );
          if (phase === 'refresh') {
            localStorage.setItem('refreshToken', 'fixture');
            read.onFirstCall().resolves(new Response(null, { status: 401 }));
            refresh.returns(delayed);
          } else read.onFirstCall().returns(delayed);
          read.callsFake(() => profile('two'));
          const { rendered } = await beginEntry();
          await waitUntil(() =>
            phase === 'refresh' ? refresh.called : read.called
          );
          const old = getUserProfile().catch(() => null);
          if (logout) await signOut({ navigate: () => undefined });
          else {
            localStorage.setItem('accessToken', 'replacement');
            window.dispatchEvent(new Event('auth-change'));
          }
          if (status === 403)
            finish(
              Response.json(
                {
                  detail: {
                    code: 'strong_sign_in_required',
                    enroll_only: true,
                  },
                },
                { status }
              )
            );
          else if (status !== 200) finish(new Response(null, { status }));
          else if (phase === 'profile') finish(profile());
          else
            finish(
              Response.json({ access_token: 'old', refresh_token: 'old' })
            );
          await old;
          await rendered;
          await waitUntil(() =>
            logout
              ? location.pathname === '/login'
              : shell()?.querySelector('briefing-view')
          );
          expectSignOuts(+logout, +logout);
          expect(read.callCount).to.equal(logout ? 1 : 2);
          expect(refresh.callCount).to.equal(phase === 'refresh' ? 1 : 0);
          if (!logout)
            expect(currentConsoleSession()?.cache.scope.account).to.equal(
              'two'
            );
        });
      }
    }
  }

  it('lets a newer frame win while an explicit retry is still pending', async () => {
    let finish!: (response: Response) => void;
    read.onFirstCall().resolves(new Response(null, { status: 503 }));
    read
      .onSecondCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    read.callsFake(() => profile('two'));
    await enter();
    await waitUntil(() => panel());
    panel()!.shadowRoot!.querySelector('sl-button')!.click();
    await waitUntil(() => read.callCount === 2);
    const old = getUserProfile().catch(() => null);
    modern = false;
    localStorage.setItem('accessToken', 'replacement');
    window.dispatchEvent(new Event('auth-change'));
    await waitUntil(() => shell()?.querySelector('dashboard-view'));
    finish(new Response(null, { status: 401 }));
    await old;
    expect(currentConsoleSession()?.cache.scope.account).to.equal('two');
    expect(shell()?.querySelector('dashboard-view')).to.exist;
    expect(read.callCount).to.equal(3);
    expectSignOuts(0, 0);
  });

  for (const path of ['/console', '/console/rules']) {
    it(
      'keeps focus placed during a delayed verification on ' + path,
      async () => {
        let finish!: (response: Response) => void;
        read.returns(new Promise<Response>((resolve) => (finish = resolve)));
        const { rendered } = await beginEntry(path);
        const button = document.createElement('button');
        app.parentElement!.appendChild(button);
        button.focus();
        finish(
          path === '/console' ? new Response(null, { status: 503 }) : profile()
        );
        await rendered;
        await waitUntil(() => panel());
        await new Promise(requestAnimationFrame);
        expect(document.activeElement === button).to.be.true;
        expectSignOuts(0, 0);
      }
    );
  }
});
