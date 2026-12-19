import { expect } from '@open-wc/testing';
import { ConsoleReadCache, type ConsoleScope } from './console-read-cache';
import { consoleRouteLoadingRenderer } from './console-loading';
import {
  beginConsoleSession,
  consoleSessionReady,
  settleConsoleSession,
  currentConsoleSession,
  isHistoryTraversal,
  markHistoryTraversal,
  setConsoleSession,
} from './console-session';
import { flowListSession } from './views/authed/flows-route';

const scope: ConsoleScope = {
  person: 'person-1',
  effectivePerson: 'member-1',
  account: 'account-1',
  scope: 'team',
  accessRevision: '1',
};

describe('console session', () => {
  afterEach(() => {
    setConsoleSession(null);
    markHistoryTraversal(false);
  });

  it('publishes one session and disposes the previous cache on change', () => {
    const first = new ConsoleReadCache(scope);
    setConsoleSession({ enabled: true, permissions: null, cache: first });
    expect(currentConsoleSession()?.cache).to.equal(first);
    // Same cache, new choice: the cache survives.
    setConsoleSession({ enabled: false, permissions: null, cache: first });
    expect(first.disposed).to.equal(false);
    const second = new ConsoleReadCache({ ...scope, account: 'account-2' });
    setConsoleSession({ enabled: true, permissions: null, cache: second });
    expect(first.disposed).to.equal(true);
    setConsoleSession(null);
    expect(second.disposed).to.equal(true);
    expect(currentConsoleSession()).to.equal(null);
  });

  it('lets a leaf attached on a cold load wait for the choice', async () => {
    beginConsoleSession();
    const ready = consoleSessionReady();
    const cache = new ConsoleReadCache(scope);
    setConsoleSession({ enabled: true, permissions: null, cache });
    settleConsoleSession();
    expect((await ready)?.cache).to.equal(cache);
    // Outside a resolving shell it answers at once.
    expect((await consoleSessionReady())?.enabled).to.equal(true);
  });

  it('hides a session whose cache was disposed elsewhere (sign-out)', () => {
    const cache = new ConsoleReadCache(scope);
    setConsoleSession({ enabled: true, permissions: null, cache });
    cache.dispose();
    expect(currentConsoleSession()).to.equal(null);
    expect(flowListSession()).to.equal(undefined);
  });

  it('hands the Flows list the choice, permissions, cache and Back flag', () => {
    const cache = new ConsoleReadCache(scope);
    setConsoleSession({ enabled: true, permissions: ['view_flows'], cache });
    markHistoryTraversal(true);
    expect(isHistoryTraversal()).to.equal(true);
    expect(flowListSession()).to.deep.equal({
      enabled: true,
      cache,
      permissions: ['view_flows'],
      back: true,
    });
  });
});

describe('console route loading renderer', () => {
  afterEach(() => setConsoleSession(null));

  function pending(pathname: string, enabled: boolean): HTMLElement {
    const parent = document.createElement('div');
    document.body.append(parent);
    setConsoleSession({
      enabled,
      permissions: ['view_flows'],
      cache: new ConsoleReadCache(scope),
    });
    consoleRouteLoadingRenderer.pending({ parent, atOutlet: false, pathname });
    return parent;
  }

  it('draws the Flows skeleton at once in the new frame', () => {
    const parent = pending('/console/flows', true);
    // The opted-in renderer does not wait out the 150 ms grace period.
    expect(parent.querySelector('console-route-skeleton')).to.exist;
    parent.remove();
  });

  it('reserves rows and counts on the canonical and legacy lists', async () => {
    for (const [path, title] of [
      ['/console/artifacts', 'Artifacts'],
      ['/console/audit/artifacts', 'Artifacts'],
      ['/console/audit', 'Audit log'],
      ['/console/agents', 'Agents'],
      ['/console/agents/extensions', 'Extensions'],
      ['/console/agents/connections', 'Connections'],
      ['/console/agents/connections/ci', 'CI identities'],
      ['/console/settings/ci-identities', 'CI identities'],
      ['/console/runs', 'Runs'],
      ['/console/flow-executions', 'Runs'],
      ['/console/flows/executions', 'Runs'],
    ]) {
      const parent = pending(path, true);
      const view = parent.querySelector('console-route-skeleton')!;
      await view.updateComplete;
      expect(view.shadowRoot!.querySelector('h1')!.textContent).to.contain(
        title
      );
      const table = view.shadowRoot!.querySelector('console-windowed-list')!;
      await table.updateComplete;
      expect(table.shadowRoot!.querySelector('[data-skeleton-row]')).to.exist;
      expect(view.shadowRoot!.querySelector('[data-skeleton-count]')).to.exist;
      parent.remove();
    }
  });

  it('uses the run case chain for both detail paths without the collection tabs', async () => {
    for (const path of [
      '/console/runs/example',
      '/console/flows/executions/example',
    ]) {
      const parent = pending(path, true);
      const view = parent.querySelector('console-route-skeleton')!;
      await view.updateComplete;
      expect(view.shadowRoot!.querySelector('h1')!.textContent).to.contain(
        'Run'
      );
      expect(
        view.shadowRoot!.querySelector('.case-chain')!.textContent
      ).to.contain('Triggered by');
      expect(view.shadowRoot!.querySelector('nav')).not.to.exist;
      parent.remove();
    }
  });

  it('keeps route-loading for the old frame and other routes', () => {
    for (const [path, enabled] of [
      ['/console/flows', false],
      ['/console/runs', false],
      ['/console/flows/executions', false],
      ['/console/audit', false],
      ['/console/agents', false],
      ['/console/agents/connections', false],
      ['/console/agents/connections/ci', false],
      ['/console/agents/extensions', false],
    ] as const) {
      const parent = pending(path, enabled);
      expect(parent.querySelector('console-route-skeleton')).to.equal(null);
      parent.remove();
    }
  });
});
