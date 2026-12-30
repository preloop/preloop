import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { Router, type RouterCommands } from '../router';

// Resolve the shared API's import cycle before simulating fresh documents.
import './console-preferences';

type Preferences = typeof import('./console-preferences');

describe('document console comparison', () => {
  const start = location.href;
  const state = history.state;
  const me = '/api/v1/console/me';
  let serial = 0;
  let saved: boolean | null | undefined;
  let scope: string;
  let requests: string[];
  let writes: sinon.SinonStub;
  let listeners: sinon.SinonSpy;

  // The frame hint is the person's own last verified frame (#3358); every
  // other write would leak a choice or identity across documents.
  const others = (): unknown[][] =>
    writes.args.filter(([key]) => key !== 'preloop.console.frame');
  const choiceWrites = (): boolean => others().length > 0;
  const invalidatedOnce = (key: string): boolean =>
    others().length === 1 && others()[0][0] === key;

  // A fresh module per document, sharing only the synthetic server.
  async function open(path: string): Promise<Preferences> {
    history.replaceState({ index: 4 }, '', path);
    const module = new URL('./console-preferences.ts', import.meta.url);
    module.searchParams.set('document', String(++serial));
    const prefs: Preferences = await import(module.href);
    expect(prefs.isClassicConsoleKnown()).to.be.false;
    await prefs.prepareConsoleFrame();
    return prefs;
  }

  beforeEach(() => {
    saved = true;
    scope = 'one';
    requests = [];
    listeners = sinon.spy(window, 'addEventListener');
    sinon
      .stub(Storage.prototype, 'getItem')
      .withArgs('accessToken')
      .returns('present');
    writes = sinon.stub(Storage.prototype, 'setItem');
    sinon.stub(window, 'fetch').callsFake(async (url, options) => {
      const method = options?.method ?? 'GET';
      requests.push(method + ' ' + url);
      const json = (body: unknown): Response =>
        new Response(JSON.stringify(body));
      if (url === '/api/v1/auth/users/me')
        return json({ id: 'member', account_id: 'account', permissions: [] });
      if (url === '/api/v1/features') return json({ features: {} });
      if (url === '/api/v1/account/details') return json({ id: 'account' });
      if (url === '/api/v1/console/navigation')
        return json({ scope, children: {} });
      if (url !== me || saved === undefined)
        return new Response(null, { status: 503 });
      if (method === 'PATCH')
        saved = JSON.parse(String(options?.body)).new_console;
      return json({ scope, revision: '1', new_console: saved, revealed: [] });
    });
  });

  afterEach(() => {
    for (const [type, listener, options] of listeners.args)
      window.removeEventListener(type, listener, options);
    sinon.restore();
    history.replaceState(state, '', start);
  });

  it('recovers the temporary Classic view at the console root', async () => {
    const path = '/console?ui=classic';
    const prefs = await open(path);
    expect(location.search).to.equal('');
    expect(prefs.consoleRecoveryUrl()).to.equal(path);
    expect((await open(prefs.consoleRecoveryUrl())).isNewConsole()).to.be.false;
  });

  it('restores the comparison only for recovery, preserving filters and fragment', async () => {
    const path = '/console/tools?q=a%20b&status=active&status=disabled#tools';
    const prefs = await open(path.replace('?', '?ui=classic&'));
    const retry = prefs.consoleRecoveryUrl();
    expect(retry).to.equal(path.replace('#', '&ui=classic#'));
    expect((await open(retry)).isNewConsole()).to.be.false;
    expect((await open(path)).isNewConsole()).to.be.true;
  });

  it('keeps a Classic document independent of a clean sibling and reload', async () => {
    const length = history.length;
    const path =
      '/console/flows/sample?status=paused&q=a%20b+%2f&status=failing#step';
    const classic = await open(path.replace('&q=', '&ui=classic&q='));
    expect(classic.isNewConsole()).to.be.false;
    expect(classic.getConsolePreferences().new_console).to.be.true;
    expect(classic.consoleSwitchState()).to.equal('hidden');
    expect(classic.isClassicConsoleKnown()).to.be.true;
    expect(await classic.setNewConsole(true)).to.be.false;
    expect(await classic.setNewConsole(false)).to.be.false;
    const refused = await classic
      .updateConsolePreferences({ new_console: false })
      .then(
        () => false,
        () => true
      );
    expect(refused).to.be.true;
    expect(await classic.loadNavigation()).to.equal(null);
    expect(requests).to.have.members([
      'GET /api/v1/auth/users/me',
      'GET /api/v1/features',
      'GET ' + me,
    ]);
    expect(location.pathname + location.search + location.hash).to.equal(path);
    expect(history.state).to.deep.equal({ index: 4 });
    expect(history.length).to.equal(length);
    const sibling = await open(path);
    expect(sibling.isNewConsole()).to.be.true;
    expect(sibling.consoleSwitchState()).to.equal('ready');
    expect(classic.isNewConsole()).to.be.false;
    expect(choiceWrites()).to.be.false;
  });

  for (const choice of [null, false, undefined, true]) {
    it(`honors saved ${String(choice)} even with ui=new`, async () => {
      saved = choice;
      for (const flag of ['', '&ui=new']) {
        const prefs = await open('/console/devices?classic=1' + flag);
        expect(location.search).to.equal('?classic=1');
        expect(prefs.isNewConsole()).to.equal(choice === true);
        expect(prefs.isClassicConsoleKnown()).to.equal(
          choice === false || choice === null
        );
      }
      if (!choice)
        expect(requests.some((url) => url.endsWith('/navigation'))).to.be.false;
      expect(choiceWrites()).to.be.false;
    });
  }

  it('rejects duplicate and malformed flags and ignores other paths', async () => {
    for (const flag of [
      'ui=classic&ui=classic',
      'ui=new&ui=classic',
      'ui=classic&u%69=',
      'ui=classic&ui',
      'ui=%63lassic',
      'ui=Classic',
      'ui=classic%00',
      'ui=classic+',
      'ui',
      'ui=%',
    ]) {
      const prefs = await open('/console/?' + flag + '&tab=map#section');
      expect(prefs.isNewConsole(), flag).to.be.true;
      expect(location.search + location.hash).to.equal('?tab=map#section');
    }
    const outside = await open('/console-other?ui=classic');
    expect(outside.isNewConsole()).to.be.true;
    expect(location.search).to.equal('?ui=classic');
    expect(choiceWrites()).to.be.false;
  });

  it('waits for the draft guard and keeps Classic through sibling rereads', async () => {
    const prefs = await open('/console/flows?ui=classic');
    const outlet = document.createElement('div');
    const router = new Router(outlet);
    let stay = true;
    try {
      await router.setRoutes([
        {
          path: '/console',
          action: async () => {
            await prefs.prepareConsoleFrame();
          },
          children: [
            { path: 'flows', component: 'div' },
            { path: 'audit', component: 'section' },
          ],
        },
      ]);
      Object.assign(outlet.firstElementChild!, {
        onBeforeLeave: (_: unknown, commands: RouterCommands) =>
          stay ? commands.prevent() : undefined,
      });
      const invalidate = (): void => {
        window.dispatchEvent(
          new StorageEvent('storage', {
            key: prefs.CONSOLE_INVALIDATION_KEY,
            newValue: 'new',
          })
        );
      };
      saved = false;
      invalidate();
      const next = '/console/audit?event_type=one&event_type=two#row';
      await router.render(next, { history: 'push' });
      expect(location.pathname).to.equal('/console/flows');
      expect(prefs.getConsolePreferences().new_console).to.be.true;
      stay = false;
      await router.render(next, { history: 'push' });
      expect(location.pathname + location.search + location.hash).to.equal(
        next
      );
      expect(prefs.getConsolePreferences().new_console).to.be.false;
      saved = true;
      invalidate();
      await router.render('/console/flows', { history: 'push' });
      expect(prefs.getConsolePreferences().new_console).to.be.true;
      expect(prefs.isNewConsole()).to.be.false;
      expect(requests.filter((r) => r === 'GET ' + me)).to.have.length(3);
      expect(requests.some((r) => r.endsWith('/navigation'))).to.be.false;
      expect(choiceWrites()).to.be.false;
    } finally {
      router.unsubscribe();
    }
  });

  it('keeps a renewal local but clears comparison on logout or scope change', async () => {
    const prefs = await open('/console/flows?ui=classic');
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    expect(prefs.isNewConsole()).to.be.false;
    window.dispatchEvent(new Event('auth-change'));
    expect(prefs.getConsolePreferences().scope).to.equal('');
    await prefs.prepareConsoleFrame();
    expect(prefs.isNewConsole()).to.be.true;
    const other = await open('/console/flows?ui=classic');
    saved = undefined;
    await other.loadConsolePreferences();
    saved = true;
    await other.loadConsolePreferences();
    expect(other.isNewConsole()).to.be.false;
    saved = undefined;
    await other.loadConsolePreferences();
    saved = true;
    scope = 'two';
    await other.loadConsolePreferences();
    expect(other.isNewConsole()).to.be.true;
    expect(choiceWrites()).to.be.false;
  });

  it('ignores a later SPA flag and keeps ordinary saves and invalidations', async () => {
    saved = false;
    const prefs = await open('/console/flows');
    history.replaceState(history.state, '', '/console/flows?ui=classic');
    expect(await prefs.setNewConsole(true)).to.be.true;
    expect(prefs.isNewConsole()).to.be.true;
    saved = false;
    window.dispatchEvent(
      new StorageEvent('storage', { key: prefs.CONSOLE_INVALIDATION_KEY })
    );
    expect(prefs.isNewConsole()).to.be.true;
    await prefs.prepareConsoleFrame();
    expect(prefs.isNewConsole()).to.be.false;
    expect(requests.filter((r) => r === 'PATCH ' + me)).to.have.length(1);
    expect(invalidatedOnce(prefs.CONSOLE_INVALIDATION_KEY)).to.be.true;
  });

  it('retains a mounted New frame on a transient failure and allows switch back', async () => {
    const prefs = await open('/console/flows?status=paused#row');
    saved = undefined;
    await prefs.loadConsolePreferences();
    expect(prefs.isNewConsole()).to.be.true;
    expect(choiceWrites()).to.be.false;
    saved = true;
    expect(await prefs.setNewConsole(false)).to.be.true;
    expect(saved).to.be.false;
    expect(location.search + location.hash).to.equal('?status=paused#row');
    expect(invalidatedOnce(prefs.CONSOLE_INVALIDATION_KEY)).to.be.true;
  });
});
