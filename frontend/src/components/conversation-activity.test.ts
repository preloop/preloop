import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { consoleRouteLoaders } from './console-route-loaders';
import { inboxRoutes } from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import '../views/authed/approvals-view';
import '../views/authed/cost-view';

describe('Owner conversation links', () => {
  const original = location.href;
  let cache: ConsoleReadCache;
  let calls: string[];
  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    setNewConsoleForTest(true);
    cache = new ConsoleReadCache({
      person: 'owner',
      effectivePerson: 'owner',
      account: 'account',
      scope: 'own',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    calls = [];
    const request = window.fetch.bind(window);
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (!url.pathname.startsWith('/api/')) return request(input, init);
      calls.push(url.pathname);
      const data = url.pathname.endsWith('/spend')
        ? {
            requests: 2,
            measured: '0.20',
            reserved: '0.25',
          }
        : {
            items: [
              {
                action: 'Pause a flow',
                status: 'committed',
                requested_at: '2026-01-01T00:00:00Z',
                audit_ids: ['receipt-1'],
              },
            ],
            next_offset: null,
          };
      return new Response(JSON.stringify(data), {
        status: url.pathname.includes('/missing/') ? 404 : 200,
        headers: { 'content-type': 'application/json' },
      });
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.clear();
    history.replaceState(null, '', original);
    sinon.restore();
  });
  it('keeps private decisions out of the unified list on both approval paths', () => {
    for (const path of ['inbox/approvals', 'approvals']) {
      const match = inboxRoutes().find(
        (route) => route.path === path
      )!.matchesSearch!;
      expect(match(new URLSearchParams('conversation_id=thread-1'))).to.equal(
        false
      );
      expect(match(new URLSearchParams('state=decided'))).to.equal(true);
    }
  });

  it('loads private decisions without the Inbox bundle and clears a late read', async () => {
    const loadList = sinon.spy(consoleRouteLoaders, 'inbox-view');
    history.replaceState(
      null,
      '',
      '/console/inbox/approvals?conversation_id=thread-1'
    );
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | undefined;
    (window.fetch as sinon.SinonStub).callsFake((input, init) => {
      if (String(input).includes('/thread-1/decisions')) {
        signal = init.signal;
        return pending.promise;
      }
      return Promise.resolve(Response.json({ items: [] }));
    });
    const host = await fixture<HTMLElement>(
      html`<approvals-view></approvals-view>`
    );
    await waitUntil(
      () => !!host.shadowRoot!.querySelector('conversation-activity')
    );
    await waitUntil(() => !!signal);
    const root = host.shadowRoot!.querySelector(
      'conversation-activity'
    )!.shadowRoot!;
    cache.dispose();
    pending.resolve(
      Response.json({
        items: [{ action: 'Late result', audit_ids: ['receipt-1'] }],
        next_offset: null,
      })
    );
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(signal?.aborted).to.equal(true);
    expect(loadList.called).to.equal(false);
    expect(
      root.querySelectorAll('a[href$="/talk"],a[href*="receipt-1"]')
    ).to.have.length(0);
    expect(root.textContent).not.to.contain('Late result');
  });

  it('shows an unpriced own model as unknown, never as zero', async () => {
    (window.fetch as sinon.SinonStub).callsFake(() =>
      Promise.resolve(
        Response.json({ requests: 2, measured: null, reserved: null })
      )
    );
    const host = await fixture<HTMLElement>(
      html`<conversation-activity
        section="spend"
        conversation="thread-1"
      ></conversation-activity>`
    );
    const text = () => host.shadowRoot!.querySelector('section')!.textContent!;
    await waitUntil(() => text().includes('Measured spend'));
    expect(text()).to.contain('Unknown');
    expect(text()).to.contain('At least one call has no price.');
    expect(text()).not.to.match(/\$|reserved/);
  });

  for (const section of ['spend', 'decisions']) {
    it(`keeps ${section} scoped and clears on access loss`, async () => {
      const spend = section === 'spend';
      history.replaceState(
        null,
        '',
        (spend ? '/console/spend' : '/console/inbox/approvals') +
          '?conversation_id=thread-1'
      );
      const host = await fixture<HTMLElement>(
        spend
          ? html`<cost-view></cost-view>`
          : html`<approvals-view></approvals-view>`
      );
      const activity = () =>
        host.shadowRoot!.querySelector('conversation-activity')?.shadowRoot;
      await waitUntil(() => !!activity()?.querySelector('a[href$="/talk"]'));
      expect(calls).to.include(
        '/api/v1/agent/conversations/thread-1/' + section
      );
      expect(
        host.shadowRoot!.querySelector('inbox-view,spend-console')
      ).to.equal(null);
      const root = activity()!;
      expect(root.textContent).to.contain(
        spend ? 'Still reserved' : 'Pause a flow'
      );
      if (!spend)
        expect(root.querySelector('a[href="/console/audit?entry=receipt-1"]'))
          .to.exist;
      cache.dispose();
      await waitUntil(() => !!root.querySelector('[role=alert]'));
      expect(
        root.querySelector('a[href$="/talk"],a[href*="receipt-1"]')
      ).to.equal(null);
      expect(root.textContent).not.to.contain(
        spend ? 'Still reserved' : 'Pause a flow'
      );
    });
  }
});
