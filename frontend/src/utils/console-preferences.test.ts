import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  getAccountDetails,
  getAccountOrganization,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../api';
import { LOCATION_CHANGED, router, type RouterCommands } from '../router';
import {
  consoleSwitchState,
  getConsolePreferences,
  getNavigation,
  invalidateConsoleFrame,
  isNewConsole,
  loadConsolePreferences,
  loadNavigation,
  prepareConsoleFrame,
  revealEntry,
  setConsoleFramesAvailable,
  setNewConsole,
  setShowEverything,
  subscribeConsolePreferences,
  type ConsolePreferences,
} from './console-preferences';

function initial(): ConsolePreferences {
  return {
    revision: '0',
    scope: 'one',
    impersonating: false,
    new_console: null,
    revealed: [],
    show_everything: false,
    home_tab: null,
    sections: {},
  };
}

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status });
}

describe('console preferences', () => {
  const start = location.href;
  let server: ConsolePreferences;
  let fetch: sinon.SinonStub;
  let patches: Partial<ConsolePreferences>[];
  let allowed: Record<string, string[]>;
  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'synthetic');
    server = initial();
    patches = [];
    allowed = { flows: ['flows'], models: ['models'] };
    fetch = sinon.stub(window, 'fetch').callsFake(async (url, options) => {
      if (String(url).endsWith('/navigation')) {
        return json({
          scope: server.scope,
          permission_revision: 'p1',
          children: allowed,
          exists: { flows: true },
          sections: [],
        });
      }
      if (options?.method === 'PATCH') {
        const patch = JSON.parse(String(options.body));
        patches.push(patch);
        if (patch.revision !== server.revision) return json({}, 409);
        server = {
          ...server,
          ...patch,
          revision: String(Number(server.revision) + 1),
          revealed: [
            ...new Set([...server.revealed, ...(patch.revealed ?? [])]),
          ],
        };
      }
      return json(server);
    });
  });
  afterEach(async () => {
    invalidateApiCaches();
    await setConsoleFramesAvailable(false);
    sinon.restore();
    history.replaceState(null, '', start);
    localStorage.removeItem('accessToken');
    localStorage.removeItem('preloop.console.changed');
  });

  describe('frame bootstrap', () => {
    const me = '/api/v1/console/me';
    const mask = '/api/v1/console/navigation';
    const account = '/api/v1/account/details';
    const profile = '/api/v1/auth/users/me';
    beforeEach(() => {
      invalidateApiCaches();
      fetch
        .withArgs(profile)
        .callsFake(async () =>
          json({ id: 'member', account_id: 'current', permissions: [] })
        );
      fetch
        .withArgs('/api/v1/features')
        .callsFake(async () => json({ features: {} }));
    });
    afterEach(() => invalidateApiCaches());

    for (const [reason, reply] of [
      ['missing choice', () => json({ scope: 'one', revision: '1' })],
      ['unknown choice', () => json({ ...initial(), new_console: 'true' })],
      ['missing scope', () => json({ revision: '1', new_console: true })],
      ['missing revision', () => json({ scope: 'one', new_console: true })],
      [
        'invalid revision',
        () => json({ ...initial(), revision: ' ', new_console: true }),
      ],
      [
        'invalid scope',
        () => json({ ...initial(), scope: 1, new_console: true }),
      ],
      ['denied', () => json({}, 403)],
      ['older server', () => json({}, 404)],
      ['unsupported', () => json({}, 405)],
      ['unavailable', () => json({}, 503)],
      ['offline', () => Promise.reject(new TypeError('Offline'))],
    ] as const) {
      it(`boots Classic with no new frame reads on ${reason}`, async () => {
        fetch.withArgs(me).callsFake(reply);
        const [frame, shared] = await Promise.all([
          prepareConsoleFrame(),
          prepareConsoleFrame(),
        ]);
        expect(frame?.profile?.id).to.equal('member');
        expect(shared).to.equal(frame);
        expect(isNewConsole()).to.be.false;
        expect(await loadNavigation()).to.equal(null);
        expect(fetch.withArgs(me).calledOnce).to.be.true;
        expect(fetch.calledWith(mask)).to.be.false;
        expect(fetch.calledWith(account)).to.be.false;
      });
    }

    it('does not start private reads for an enrollment-only profile', async () => {
      fetch.withArgs(profile).resolves(json({ enroll_only: true }));
      const frame = await prepareConsoleFrame();
      expect(frame?.profile?.enroll_only).to.be.true;
      expect(fetch.calledWith(me)).to.be.false;
      expect(fetch.calledWith(mask)).to.be.false;
      expect(fetch.calledWith(account)).to.be.false;
    });

    it('falls back to Classic and ignores an opt-in after the boot deadline', async () => {
      const held = Promise.withResolvers<Response>();
      const started = Promise.withResolvers<void>();
      const request = fetch.withArgs(me).callsFake(() => {
        started.resolve();
        return held.promise;
      });
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        const ready = sinon.spy();
        void prepareConsoleFrame().then(ready);
        await started.promise;
        await clock.tickAsync(1500);
        expect(request.calledOnce).to.be.true;
        expect(ready.calledOnce).to.be.true;
        expect(ready.firstCall.args[0].profile.id).to.equal('member');
        expect(request.firstCall.args[1].signal.aborted).to.be.true;
        held.resolve(json({ ...initial(), new_console: true }));
        await clock.tickAsync(0);
        expect(consoleSwitchState()).to.equal('hidden');
        expect(isNewConsole()).to.be.false;
        expect(fetch.calledWith(mask)).to.be.false;
        expect(fetch.calledWith(account)).to.be.false;
      } finally {
        clock.restore();
      }
    });

    it('shares one mask even when it finishes before the account label', async () => {
      const held = Promise.withResolvers<Response>();
      fetch.withArgs(account).returns(held.promise);
      server.new_console = true;
      const frame = prepareConsoleFrame();
      await waitUntil(() => fetch.calledWith(account));
      expect(fetch.withArgs(mask).calledOnce).to.be.true;
      held.resolve(json({ id: 'other', organization_name: 'Other' }));
      expect((await frame)?.accountName).to.equal('Account');
      const [first, second] = await Promise.all([
        loadNavigation(),
        loadNavigation(),
      ]);
      expect(first?.scope).to.equal('one');
      expect(second).to.equal(first);
      expect(fetch.withArgs(mask).calledOnce).to.be.true;
    });

    it('never uses a previous opt-in when a fresh boot cannot verify it', async () => {
      server.new_console = true;
      await prepareConsoleFrame();
      await loadNavigation();
      invalidateConsoleFrame();
      fetch.withArgs(me).resolves(json({}, 503));
      await prepareConsoleFrame();
      expect(isNewConsole()).to.be.false;
      expect(getNavigation()).to.equal(null);
      expect(fetch.withArgs(mask).calledOnce).to.be.true;
      expect(fetch.withArgs(account).calledOnce).to.be.true;
    });

    for (const status of [403, 404]) {
      it(`handles an early navigation ${status} once through the shell read`, async () => {
        server.new_console = true;
        fetch.withArgs(mask).resolves(json({}, status));
        await prepareConsoleFrame();
        await loadNavigation().catch(() => null);
        expect(fetch.withArgs(mask).calledOnce).to.be.true;
        expect(getNavigation()).to.equal(null);
        expect(isNewConsole()).to.be.false;
      });
    }

    it('discards a late mask even if the person switches off and back on', async () => {
      const held = Promise.withResolvers<Response>();
      fetch.withArgs(mask).onFirstCall().returns(held.promise);
      server.new_console = true;
      await prepareConsoleFrame();
      const old = loadNavigation();
      await setNewConsole(false);
      await setNewConsole(true);
      const current = loadNavigation();
      held.resolve(json({}, 403));
      expect(await old.catch(() => false)).to.equal(null);
      expect((await current)?.scope).to.equal('one');
      expect(isNewConsole()).to.be.true;
      expect(fetch.withArgs(mask).callCount).to.equal(2);
    });

    it('ignores a late mask after an account change even if abort is ignored', async () => {
      const held = Promise.withResolvers<Response>();
      fetch.withArgs(mask).onFirstCall().returns(held.promise);
      server.new_console = true;
      await prepareConsoleFrame();
      const old = loadNavigation();
      window.dispatchEvent(new Event('auth-change'));
      server.scope = 'other';
      await prepareConsoleFrame();
      const current = await loadNavigation();
      held.resolve(json({ scope: 'one', permission_revision: 'old' }));
      expect(await old).to.equal(null);
      expect(current?.scope).to.equal('other');
      expect(getNavigation()).to.equal(current);
      expect(fetch.withArgs(mask).callCount).to.equal(2);
    });
  });

  it('starts old, coalesces startup and restores an explicit choice on reload', async () => {
    expect(isNewConsole()).to.be.false;
    expect(consoleSwitchState()).to.equal('hidden');
    const loading = setConsoleFramesAvailable(true);
    expect(consoleSwitchState()).to.equal('loading');
    expect(loadConsolePreferences()).to.equal(loading);
    await loading;
    expect(fetch.calledOnce).to.be.true;
    expect(await loadNavigation()).to.equal(null);
    const changed = sinon.spy();
    const unsubscribe = subscribeConsolePreferences(changed);
    await setNewConsole(true);
    expect(patches).to.deep.equal([{ new_console: true, revision: '0' }]);
    expect(changed.called).to.be.true;
    unsubscribe();
    await setConsoleFramesAvailable(false);
    expect(isNewConsole()).to.be.false;
    await setConsoleFramesAvailable(true);
    expect(isNewConsole()).to.be.true;
    await setNewConsole(false);
    expect(server.new_console).to.equal(false);
  });

  it('keeps the old console for an older or unavailable server', async () => {
    for (const status of [404, 405, 503]) {
      fetch.resolves(json({}, status));
      await setConsoleFramesAvailable(true);
      expect(isNewConsole()).to.be.false;
      expect(consoleSwitchState()).to.equal('hidden');
      expect(await setNewConsole(true)).to.be.false;
    }
  });

  function stubIdentity(): void {
    fetch
      .withArgs(sinon.match(/auth\/users\/me$/))
      .callsFake(async () =>
        json({ id: 'member', account_id: 'account', permissions: [] })
      );
    fetch
      .withArgs(sinon.match(/\/features$/))
      .callsFake(async () => json({ features: {} }));
  }

  it('settles once on Classic if the preference stalls and ignores even a late opt-in', async () => {
    stubIdentity();
    const timer = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    let release!: (response: Response) => void;
    const read = fetch
      .withArgs(sinon.match(/console\/me$/))
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    const boot = prepareConsoleFrame();
    let settled = false;
    void boot.then(() => (settled = true));
    await timer.tickAsync(300);
    expect(settled).to.be.false;
    await timer.tickAsync(700);
    expect(settled).to.be.true;
    expect(read.firstCall.args[1].signal.aborted).to.be.true;
    release(json({ ...server, new_console: true }));
    await timer.tickAsync(1);
    expect((await prepareConsoleFrame())?.profile?.id).to.equal('member');
    expect(read.callCount).to.equal(1);
    expect(consoleSwitchState()).to.equal('hidden');
    expect(isNewConsole()).to.be.false;
    expect(getConsolePreferences().scope).to.equal('');
    expect(fetch.calledWithMatch(/\/(console\/navigation|account\/details)$/))
      .to.be.false;
  });

  it('does not activate or request a label or mask for an unavailable profile', async () => {
    stubIdentity();
    server.new_console = true;
    fetch.withArgs(sinon.match(/auth\/users\/me$/)).resolves(json({}, 403));
    await prepareConsoleFrame();
    expect(isNewConsole()).to.be.false;
    expect(consoleSwitchState()).to.equal('hidden');
    expect(fetch.calledWithMatch(/\/(console\/navigation|account\/details)$/))
      .to.be.false;
  });

  it('keeps enrollment ahead of an explicit opt-in', async () => {
    stubIdentity();
    server.new_console = true;
    fetch
      .withArgs(sinon.match(/auth\/users\/me$/))
      .resolves(
        json({ id: 'member', account_id: 'account', enroll_only: true })
      );
    expect((await prepareConsoleFrame())?.profile?.enroll_only).to.be.true;
    expect(isNewConsole()).to.be.false;
    expect(getConsolePreferences().scope).to.equal('');
    expect(fetch.calledWithMatch(/\/(console\/navigation|account\/details)$/))
      .to.be.false;
  });

  it('rejects a passive challenge and malformed choices without activating', async () => {
    stubIdentity();
    const read = fetch.withArgs(sinon.match(/console\/me$/));
    for (const response of [
      json({ detail: { code: 'step_up_required' } }, 401),
      json({ ...server, new_console: 'true' }),
      json({ ...server, new_console: true, revision: '' }),
      json({ ...server, new_console: true, scope: '' }),
    ]) {
      read.resolves(response);
      await prepareConsoleFrame();
      expect(consoleSwitchState()).to.equal('hidden');
      expect(isNewConsole()).to.be.false;
      expect(getConsolePreferences().scope).to.equal('');
      expect(localStorage.getItem('accessToken')).to.equal('synthetic');
      await setConsoleFramesAvailable(false);
    }
    expect(read.callCount).to.equal(4);
    expect(fetch.calledWithMatch(/\/(console\/navigation|account\/details)$/))
      .to.be.false;
  });

  it('lets only the replacement identity choose a frame after an interrupted boot', async () => {
    stubIdentity();
    let release!: (response: Response) => void;
    const read = fetch.withArgs(sinon.match(/console\/me$/));
    read
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    read
      .onSecondCall()
      .resolves(json({ ...server, scope: 'second', new_console: false }));
    const first = prepareConsoleFrame();
    localStorage.setItem('accessToken', 'replacement');
    window.dispatchEvent(new Event('auth-change'));
    fetch
      .withArgs(sinon.match(/auth\/users\/me$/))
      .resolves(json({ id: 'other', account_id: 'second', permissions: [] }));
    release(json({ ...server, new_console: true }));
    expect(await first).to.equal(null);
    expect((await prepareConsoleFrame())?.profile?.id).to.equal('other');
    expect(read.callCount).to.equal(2);
    expect(getConsolePreferences().scope).to.equal('second');
    expect(isNewConsole()).to.be.false;
    expect(fetch.calledWithMatch(/\/(console\/navigation|account\/details)$/))
      .to.be.false;
  });

  it('does not accept an opt-in under a different scope on refresh', async () => {
    stubIdentity();
    await prepareConsoleFrame();
    server = { ...server, scope: 'other', new_console: true };
    await loadConsolePreferences();
    expect(getConsolePreferences().scope).to.equal('');
    expect(isNewConsole()).to.be.false;
    expect(fetch.calledWithMatch(/\/(console\/navigation|account\/details)$/))
      .to.be.false;
  });

  it('drops the old mask after switching off and back on before it arrives', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    let release!: (response: Response) => void;
    fetch
      .onSecondCall()
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    const previous = loadNavigation();
    await setNewConsole(false);
    await setNewConsole(true);
    const current = loadNavigation();
    release(json({ scope: 'one', permission_revision: 'old', children: {} }));
    expect(await previous).to.equal(null);
    expect((await current)?.permission_revision).to.equal('p1');
    expect(getNavigation()?.permission_revision).to.equal('p1');
  });

  it('shares the verified account once with the opening page only', async () => {
    history.replaceState({}, '', '/console/runs');
    stubIdentity();
    server.new_console = true;
    const account = fetch
      .withArgs(sinon.match(/account\/details$/))
      .callsFake(async () =>
        json({ id: 'account', default_runner_pool: 'pool' })
      );
    await Promise.all([prepareConsoleFrame(), prepareConsoleFrame()]);
    expect((await getAccountOrganization()).default_runner_pool).to.equal(
      'pool'
    );
    expect(account.callCount).to.equal(1);
    await getAccountOrganization();
    expect(account.callCount).to.equal(2);
  });

  for (const boundary of [
    'path',
    'profile',
    'off',
    'identity',
    'mismatch',
    'denied',
    'write',
  ]) {
    it(`does not reuse boot account data after ${boundary}`, async () => {
      history.replaceState({}, '', '/console/settings/account');
      stubIdentity();
      server.new_console = true;
      const account = fetch.withArgs(sinon.match(/account\/details$/));
      account.onFirstCall().resolves(
        json(
          {
            id: boundary === 'mismatch' ? 'other' : 'account',
            organization_name: 'Initial',
          },
          boundary === 'denied' ? 403 : 200
        )
      );
      account
        .onSecondCall()
        .resolves(json({ id: 'account', organization_name: 'Current' }));
      await prepareConsoleFrame();
      if (boundary === 'path') history.replaceState({}, '', '/console/runs');
      if (boundary === 'profile') invalidateUserProfileCache();
      if (boundary === 'off') await setNewConsole(false);
      if (boundary === 'write') await setShowEverything(true);
      if (boundary === 'identity')
        window.dispatchEvent(new Event('auth-change'));
      expect((await getAccountDetails()).organization_name).to.equal('Current');
      expect(account.callCount).to.equal(2);
    });
  }

  it('replays a stale pin once, keeps both pins and masks lost access', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    await Promise.all([loadNavigation(), loadNavigation()]);
    expect(fetch.callCount).to.equal(2);
    server = { ...server, revision: '1', revealed: ['models'] };
    await revealEntry('flows');
    expect(patches).to.deep.equal([
      { revealed: ['flows'], revision: '0' },
      { revealed: ['flows'], revision: '1' },
    ]);
    expect(getConsolePreferences().revealed).to.deep.equal(['models', 'flows']);
    await setShowEverything(true);
    await setShowEverything(false);
    delete allowed.models;
    await loadNavigation();
    expect(getConsolePreferences().revealed).to.deep.equal(['flows']);
    expect(server.revealed).to.deep.equal(['models', 'flows']);
    expect(await revealEntry('models').catch(() => false)).to.equal(false);
    expect(patches.length).to.equal(4);
    allowed.models = ['models'];
    await loadNavigation();
    expect(getConsolePreferences().revealed).to.deep.equal(['models', 'flows']);
  });

  it('rolls back just the refused pin without dropping another pending intent', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    await loadNavigation();
    fetch.onCall(2).resolves(json({}, 500));
    const failed = revealEntry('flows');
    expect(getConsolePreferences().revealed).to.deep.equal(['flows']);
    const second = revealEntry('models');
    expect(getConsolePreferences().revealed).to.deep.equal(['flows', 'models']);
    expect(await failed).to.be.false;
    expect(await second).to.be.true;
    expect(getConsolePreferences().revealed).to.deep.equal(['models']);
    expect(await revealEntry('audit')).to.be.false;
  });

  it('drops stale and queued reveals when a conflict returns Classic', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    await loadNavigation();
    server = { ...server, revision: '1', new_console: false };
    expect(
      await Promise.all([revealEntry('flows'), revealEntry('models')])
    ).to.deep.equal([false, false]);
    expect(patches).to.deep.equal([{ revision: '0', revealed: ['flows'] }]);
    expect(getConsolePreferences().revealed).to.deep.equal([]);
    expect(isNewConsole()).to.be.true;
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await waitUntil(() => !isNewConsole());
  });

  it('never replays a switch back against a newer opt-in', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    server = { ...server, revision: '2', revealed: ['flows'] };
    expect(await setNewConsole(false).catch(() => false)).to.be.false;
    expect(patches).to.deep.equal([{ revision: '0', new_console: false }]);
    expect(isNewConsole()).to.be.true;
    expect(await setNewConsole(false)).to.be.true;
    expect(patches[1]).to.deep.equal({ revision: '2', new_console: false });
    expect(server.revealed).to.deep.equal(['flows']);
  });

  it('accepts a sibling’s confirmed Classic choice without another write', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    server = { ...server, revision: '1', new_console: false };
    expect(await setNewConsole(false)).to.be.true;
    expect(patches).to.deep.equal([{ revision: '0', new_console: false }]);
    expect(isNewConsole()).to.be.false;
    expect(localStorage.getItem('preloop.console.changed')).to.be.null;
  });

  it('does not retry a write across an account boundary or after a second conflict', async () => {
    await setConsoleFramesAvailable(true);
    server = { ...server, scope: 'other', revision: '1' };
    expect(await setNewConsole(true).catch(() => false)).to.be.false;
    expect(patches.length).to.equal(1);
    server.scope = 'one';
    fetch.onCall(5).resolves(json({}, 409));
    expect(await setNewConsole(true).catch(() => false)).to.be.false;
    expect(fetch.callCount).to.equal(6);
    expect(isNewConsole()).to.be.false;
  });

  it('keeps the previous mask on a transient error and clears on revocation', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    const previous = await loadNavigation();
    fetch.resolves(json({}, 503));
    expect(await loadNavigation().catch(() => false)).to.equal(false);
    expect(getNavigation()).to.equal(previous);
    fetch.resolves(json({}, 403));
    await loadNavigation().catch(() => undefined);
    expect(getNavigation()).to.equal(null);
    expect(isNewConsole()).to.be.false;
  });

  it('rejects a late response from another account even if abort is ignored', async () => {
    let finish!: (response: Response) => void;
    fetch
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const previous = setConsoleFramesAvailable(true);
    server.scope = 'other';
    window.dispatchEvent(new Event('auth-change'));
    await loadConsolePreferences();
    finish(json({ ...initial(), new_console: true }));
    await previous;
    expect(isNewConsole()).to.be.false;
    expect(getConsolePreferences().scope).to.equal('other');
    localStorage.removeItem('accessToken');
    window.dispatchEvent(new Event('auth-change'));
    expect(getConsolePreferences().scope).to.equal('');
  });

  it('keeps impersonated changes local and isolated', async () => {
    server.impersonating = true;
    await setConsoleFramesAvailable(true);
    await setNewConsole(true);
    await loadNavigation();
    await revealEntry('flows');
    expect(getConsolePreferences().revealed).to.deep.equal(['flows']);
    expect(patches).to.have.length(0);
    expect(localStorage.getItem('preloop.console.changed')).to.be.null;
    server = { ...initial(), scope: 'other' };
    window.dispatchEvent(new Event('auth-change'));
    await loadConsolePreferences();
    expect(isNewConsole()).to.be.false;
    expect(getConsolePreferences().revealed).to.deep.equal([]);
  });

  it('applies another tab’s change only at the next safe navigation', async () => {
    await setConsoleFramesAvailable(true);
    server.new_console = true;
    window.dispatchEvent(
      new StorageEvent('storage', { key: 'preloop.console.changed' })
    );
    expect(isNewConsole()).to.be.false;
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await waitUntil(isNewConsole);
  });

  it('rereads the choice when a newer scope’s mask overtakes a stale read', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    await loadNavigation();
    const seen: string[] = [];
    subscribeConsolePreferences(() => seen.push(getConsolePreferences().scope));
    // Another tab moved this person to a new scope. The stale read is slow;
    // the navigation mask of the new scope answers first.
    server = { ...server, scope: 'other', revision: '5' };
    let finish!: () => void;
    const held = new Promise<void>((resolve) => (finish = resolve));
    fetch.callsFake(async (url) => {
      if (String(url).endsWith('/navigation'))
        return json({
          scope: server.scope,
          permission_revision: 'p2',
          children: allowed,
          exists: {},
          sections: [],
        });
      await held;
      return json(server);
    });
    window.dispatchEvent(
      new StorageEvent('storage', { key: 'preloop.console.changed' })
    );
    window.dispatchEvent(new Event(LOCATION_CHANGED));
    await loadNavigation();
    // The old scope is masked at once, before any new read lands.
    expect(getConsolePreferences().scope).to.equal('');
    expect(getNavigation()).to.equal(null);
    finish();
    await waitUntil(() => getConsolePreferences().scope === 'other');
    expect(seen).to.include('');
    expect(seen.indexOf('')).to.be.below(seen.indexOf('other'));
  });

  it('does not reread forever when the mask keeps naming another scope', async () => {
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    await loadNavigation();
    const reads = () =>
      fetch
        .getCalls()
        .filter((call) => String(call.args[0]).endsWith('/console/me')).length;
    fetch.callsFake(async (url) =>
      String(url).endsWith('/navigation')
        ? json({
            scope: 'elsewhere',
            permission_revision: 'p2',
            children: allowed,
            exists: {},
            sections: [],
          })
        : json(server)
    );
    const before = reads();
    await loadNavigation();
    await waitUntil(() => getConsolePreferences().scope === 'one');
    await loadNavigation();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(reads() - before).to.equal(1);
    expect(getConsolePreferences().scope).to.equal('');
  });

  it('waits for the draft guard, replaces a new-only URL and keeps only a safe return path', async () => {
    const outlet = document.createElement('div');
    let stay = true;
    customElements.define(
      'console-draft-test',
      class extends HTMLElement {
        onBeforeLeave(_location: unknown, commands: RouterCommands): unknown {
          return stay ? commands.prevent() : undefined;
        }
      }
    );
    router.setOutlet(outlet);
    history.replaceState(null, '', '/console/map?token=private#fragment');
    try {
      await router.setRoutes(
        [
          { path: '/console/map', component: 'console-draft-test' },
          { path: '/console', component: 'div' },
        ],
        true
      );
      await router.render('/console/map?token=private#fragment', {
        history: 'replace',
      });
      server.new_console = true;
      await setConsoleFramesAvailable(true);
      const length = history.length;
      expect(await setNewConsole(false)).to.be.false;
      expect(patches).to.have.length(0);
      stay = false;
      expect(await setNewConsole(false)).to.be.true;
      expect(location.pathname).to.equal('/console');
      expect(await setNewConsole(true)).to.be.true;
      expect(location.pathname).to.equal('/console/map');
      expect(location.search + location.hash).to.equal('');
      expect(history.length).to.equal(length);
    } finally {
      router.unsubscribe();
      router.setOutlet(null);
    }
  });

  for (const [path, target] of [
    ['plan', '/console'],
    ['start', '/console'],
    ['inbox', '/console/attention'],
    ['inbox?filter=approvals', '/console/approvals'],
    ['inbox?kind=approvals', '/console/inbox/approvals'],
    ['inbox?kind=failures', '/console/inbox'],
    ['inbox?state=decided', '/console/approvals'],
    ['inbox?state=decided&kind=questions', '/console/inbox/approvals'],
    ['inbox?state=decided&kind=access', '/console/inbox'],
    ['inbox?kind=approvals&account_id=one', '/console/inbox'],
    ['inbox?state=decided&classic=1', '/console/inbox'],
    ['inbox/approvals', '/console/approvals'],
  ]) {
    it('returns from ' + path + ' to ' + target, async () => {
      history.replaceState(null, '', '/console/' + path);
      server.new_console = true;
      await setConsoleFramesAvailable(true);
      router.setOutlet(document.createElement('div'));
      await router.setRoutes([{ path: target, component: 'div' }], true);
      await setNewConsole(false);
      expect(location.pathname).to.equal(target);
      router.unsubscribe();
      router.setOutlet(null);
    });
  }

  for (const [from, to, suffix] of [
    ['/console/delivery', '/console', '?range=7d#preview'],
    ['/console/delivery', '/console', '?token=example#part'],
    ['/console/map', '/console', '?view=table#node'],
    ['/console/start', '/console', '?via=guide#step'],
    ['/console/plan', '/console', '?via=guide#step'],
    [
      '/console/inbox/approvals',
      '/console/approvals',
      '?state=decided&q=two%20words#history',
    ],
    ['/console/inbox', '/console/attention', '?range=7d#item-failure'],
    ['/console/inbox', '/console/attention', '?access_token=example#part'],
    [
      '/console/inbox',
      '/console/attention',
      '?range=30d#refresh_token=example',
    ],
  ]) {
    it(
      'returns to ' +
        from +
        ' after the choice resolves and keeps only safe filters ' +
        suffix,
      async () => {
        history.replaceState(null, '', from + suffix);
        server.new_console = true;
        await setConsoleFramesAvailable(true);
        router.setOutlet(document.createElement('div'));
        try {
          await router.setRoutes([
            {
              path: from,
              component: 'section',
              action: (_, commands) =>
                isNewConsole() ? undefined : commands.redirect(to),
            },
            { path: to, component: 'div' },
          ]);
          const expected = suffix.includes('token') ? '' : suffix;
          const length = history.length;
          expect(await setNewConsole(false)).to.be.true;
          expect(location.pathname + location.search + location.hash).to.equal(
            to + expected
          );
          // The shell announces the new leaf once the frame is mounted.
          await router.render(to + expected, { history: 'replace' });
          expect(await setNewConsole(true)).to.be.true;
          expect(location.pathname + location.search + location.hash).to.equal(
            from + expected
          );
          expect(history.length).to.equal(length);
        } finally {
          router.unsubscribe();
          router.setOutlet(null);
        }
      }
    );
  }

  it('restores a new-only page if the frame write fails after the guard', async () => {
    history.replaceState(null, '', '/console/map');
    server.new_console = true;
    await setConsoleFramesAvailable(true);
    router.setOutlet(document.createElement('div'));
    try {
      await router.setRoutes([
        { path: '/console/map', component: 'section' },
        { path: '/console', component: 'div' },
      ]);
      fetch.resolves(json({}, 503));
      expect(await setNewConsole(false).catch(() => false)).to.equal(false);
      expect(isNewConsole()).to.be.true;
      expect(location.pathname).to.equal('/console/map');
      expect(router.location?.pathname).to.equal('/console/map');
    } finally {
      router.unsubscribe();
      router.setOutlet(null);
    }
  });
});
