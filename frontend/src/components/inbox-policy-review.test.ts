import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  inboxBadge,
  inboxBreakdown,
  pendingDecision,
  readInboxCounts,
  type InboxRow,
} from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { unifiedWebSocketManager } from '../services/unified-websocket-manager';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import '../views/authed/inbox-view';
import './inbox-needs-you';
import type { InboxView } from '../views/authed/inbox-view';

const path = '/api/v1/policies/proposals';
const review = (id = 'example') => ({
  id,
  kind: 'policy_change',
  status: 'pending',
  summary: { added: 1, removed: 0, changed: 2, loosens: true },
  expires_at: new Date(Date.now() + 3600000).toISOString(),
});
const routed: InboxRow = {
  id: 'failure:example',
  kind: 'failures',
  priority: 4,
  deadline: null,
  requested_at: null,
  decided_at: null,
  revision: '1',
  eligible: true,
  title: 'Scheduled review failed',
  detail: 'The runner is offline.',
  evidence: { flow_id: 'example', count: 1 },
  case_id: null,
  fingerprint: 'example',
  state: 'waiting',
};

/** An item a person has to answer, so Review next stops at it. */
const found: InboxRow = {
  ...routed,
  id: 'discovery:example',
  kind: 'discoveries',
  title: 'New agent',
  evidence: { count: 1, agent_kind: 'example' },
};

describe('Pending rule reviews in the new Inbox', () => {
  let cache: ConsoleReadCache;
  let answer: () => Promise<Response> | Response;
  let rows: InboxRow[];
  let partial: boolean;
  let reads: string[];
  let writes: string[];

  function session(
    permissions = ['manage_policies', 'view_policies'],
    enabled = true,
    account = 'team'
  ): void {
    cache = new ConsoleReadCache({
      person: 'member',
      effectivePerson: 'member',
      account,
      scope: account,
      accessRevision: permissions.join(','),
    });
    setNewConsoleForTest(enabled);
    setConsoleSession({ enabled, cache, permissions });
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    session();
    reads = [];
    writes = [];
    rows = [];
    partial = false;
    answer = () => Response.json([review()]);
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if ((init?.method ?? 'GET') !== 'GET') {
        writes.push(url.pathname);
        return new Response(null, { status: 405 });
      }
      if (url.pathname === path) {
        reads.push(url.search);
        return answer();
      }
      if (url.pathname.endsWith('/console/inbox/count'))
        return Response.json({
          scope: 'team',
          waiting: rows.length,
          partial,
          count: 0,
          decided: 0,
          mine: 0,
          by_kind: { discoveries: rows.length },
        });
      if (url.pathname.endsWith('/console/inbox'))
        return Response.json({ scope: 'team', items: rows, next_cursor: null });
      return Response.json({ items: [] });
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    sinon.restore();
    expect(writes).to.eql([]);
  });

  const inbox = (search = ''): Promise<InboxView> =>
    fixture<InboxView>(
      html`<inbox-view
        .location=${{ pathname: '/console/inbox', search }}
      ></inbox-view>`
    );
  const home = (): Promise<HTMLElement> =>
    fixture(html`<inbox-needs-you></inbox-needs-you>`);
  const link = (host: HTMLElement) =>
    host.shadowRoot!.querySelector<HTMLAnchorElement>('a[href*="proposal="]');
  const next = (view: InboxView) =>
    view.shadowRoot!.querySelector<HTMLElement>(
      '.header-actions sl-button[variant=primary]'
    );
  const text = (host: HTMLElement) =>
    host.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  it('finds only pending changes once and focuses an exact link without deciding', async () => {
    const row = review('change & one');
    answer = () =>
      Response.json([
        row,
        row,
        { ...review('other'), kind: 'tool' },
        { ...review('old'), status: 'applied' },
        { ...review('past'), expires_at: '2000-01-01T00:00:00Z' },
      ]);
    const view = await inbox();
    // The review may be on show before the count reply is in.
    await waitUntil(() => link(view) && view['counts']);
    expect(reads).to.eql(['?offset=0&decidable=true']);
    expect(link(view)!.getAttribute('href')).to.equal(
      '/console/rules?proposal=change%20%26%20one'
    );
    expect(text(view)).to.include('May loosen access');
    expect(text(view)).not.to.match(
      /Nothing is waiting|Requests for you|0 of 0/
    );
    expect(
      view.shadowRoot!.querySelector(
        'policy-proposals, inbox-decision, inbox-access, sl-checkbox'
      )
    ).to.be.null;
    expect(view['counts']?.waiting).to.equal(0);
    expect(inboxBadge(cache)?.waiting).to.equal(1);
    expect(next(view)?.textContent).to.contain('Review next');
    next(view)!.click();
    await waitUntil(() => view.shadowRoot!.activeElement === link(view));
    next(view)!.click();
    await waitUntil(() => text(view).includes('Back to first'));
    next(view)!.click();
    await waitUntil(() => next(view)?.textContent?.includes('Review next'));
  });

  it('goes on from the row that is open, then reaches a review and the next native item', async () => {
    rows = [found, { ...found, id: 'discovery:second' }];
    const view = await inbox();
    await waitUntil(
      () =>
        view.shadowRoot!.querySelector('article') &&
        link(view) &&
        view['counts']
    );
    view.shadowRoot!.querySelector<HTMLElement>('article .row')!.click();
    await view.updateComplete;
    next(view)!.click();
    await nextFrame();
    expect(link(view)).to.exist;
    expect(view.shadowRoot!.activeElement).to.equal(link(view));
    next(view)!.click();
    await waitUntil(() => view['reviewAt'] === 'discovery:second');
    expect(view['selected'].size).to.equal(0);
    expect(text(view)).to.include('1 waiting for you.');
    expect(text(view)).to.include('Other items · 2 of 2');
  });

  it('retains a policy-only Home with no hide, notice, selection or decision controls', async () => {
    session(['manage_policies', 'manage_agents']);
    const host = await home();
    await waitUntil(() => link(host) && text(host).includes('waiting'));
    expect(host.hidden).to.be.false;
    expect(text(host)).to.include('1 waiting');
    expect(text(host)).to.include('Needs you');
    expect(link(host)!.getAttribute('href')).to.equal(
      '/console/inbox?proposal=example'
    );
    expect(
      host.shadowRoot!.querySelector(
        'button,sl-button,inbox-notice,inbox-decision,inbox-access'
      )
    ).to.be.null;
    expect(
      host.shadowRoot!.querySelector('header a')?.getAttribute('href')
    ).to.equal('/console/inbox');
    expect(text(host)).not.to.match(/hidden|further down|0 waiting/);
  });

  it('shares a slow read, preserves live routed totals and never guesses beyond a full page', async () => {
    rows = [routed];
    let release!: (response: Response) => void;
    answer = () => new Promise((resolve) => (release = resolve));
    const host = await home();
    const view = await inbox();
    await waitUntil(
      () =>
        view.shadowRoot!.querySelector('article') &&
        host.shadowRoot!.querySelector('article')
    );
    expect(reads).to.eql(['?offset=0&decidable=true']);
    release(
      Response.json(Array.from({ length: 50 }, (_, i) => review('change-' + i)))
    );
    // Home has usable rows by now, so it offers the reviews and moves nothing.
    const latest = () =>
      host.shadowRoot!.querySelector<HTMLButtonElement>('button.latest');
    await waitUntil(() => latest() && link(view) && inboxBadge(cache));
    expect(link(host)).not.to.exist;
    expect(text(host)).to.match(/at least 50 rule reviews/i);
    latest()!.click();
    await waitUntil(() => link(host));
    expect(inboxBadge(cache)).to.include({ waiting: 51, partial: true });
    expect(text(host)).to.match(/at least 50 rule reviews/i);
    expect(text(view)).to.match(/at least 50 rule reviews/i);
    const all = view.shadowRoot!.querySelector('a[href="/console/rules"]');
    expect(all).to.exist;
    next(view)!.click();
    await nextFrame();
    next(view)!.click();
    await waitUntil(() => view.shadowRoot!.activeElement === all);
    expect(reads).to.have.length(1);
    const undo = pendingDecision();
    await nextFrame();
    expect(inboxBadge(cache)?.waiting).to.equal(50);
    expect(link(host)).to.exist;
    undo(true);
    rows = [routed, routed];
    await readInboxCounts();
    expect(inboxBadge(cache)?.waiting).to.equal(52);
    expect(inboxBreakdown(cache)).to.eql({ decisions: 0, others: 2 });
    expect(reads).to.have.length(1);
  });

  it('preserves partial routed counts and clears the preview when a warm read is refused', async () => {
    partial = true;
    const host = await home();
    await waitUntil(
      () =>
        link(host) && inboxBadge(cache) && text(host).includes('Some sources')
    );
    expect(inboxBadge(cache)).to.include({ waiting: 1, partial: true });
    expect(text(host)).to.contain('Some sources');
    let reply!: (response: Response) => void;
    answer = () => new Promise((resolve) => (reply = resolve));
    const view = await inbox();
    await waitUntil(() => reads.length === 2);
    expect(link(view)).to.exist;
    reply(new Response(null, { status: 403 }));
    await waitUntil(() => !link(host) && !link(view));
    expect(cache.disposed).to.be.false;
    expect(inboxBadge(cache)?.waiting).to.equal(0);
    const fresh = await home();
    expect(link(fresh)).to.be.null;
  });

  it('leaves other work usable on error and retries the optional read alone', async () => {
    rows = [routed];
    answer = () => new Response(null, { status: 503 });
    const host = await home();
    // The routed row replaces its placeholder when page and count are in.
    await waitUntil(
      () =>
        text(host).includes('Could not check rule reviews') &&
        text(host).includes(routed.title)
    );
    answer = () => Response.json([]);
    host
      .shadowRoot!.querySelector<HTMLButtonElement>('[data-policy-retry]')!
      .click();
    await waitUntil(
      () => reads.length === 2 && !text(host).includes('Could not check')
    );
    expect(link(host)).to.be.null;
    expect(inboxBadge(cache)?.waiting).to.equal(1);
  });

  it('drops delayed results when the active identity changes', async () => {
    let reply!: (response: Response) => void;
    answer = () => new Promise((resolve) => (reply = resolve));
    const host = await home();
    await waitUntil(() => reads.length === 1);
    const previous = cache;
    session(['manage_policies', 'view_policies'], true, 'another-team');
    reply(Response.json([review()]));
    await nextFrame();
    expect(link(host)).to.be.null;
    expect(inboxBadge(previous)).to.be.undefined;
    expect(inboxBadge(cache)).to.be.undefined;
  });

  it('drops a delayed policy page when the login changes before scope disposal', async () => {
    let reply!: (response: Response) => void;
    answer = () => new Promise((resolve) => (reply = resolve));
    const host = await home();
    // The count must be in first: a reply after the login change is dropped.
    await waitUntil(() => reads.length === 1 && inboxBadge(cache));
    localStorage.setItem('accessToken', 'another-session');
    reply(Response.json([review()]));
    await nextFrame();
    expect(!!link(host)).to.be.false;
    expect(inboxBadge(cache)?.waiting).to.equal(0);
  });

  it('drops the policy link when a live refresh empties the queue', async () => {
    const host = await home();
    await waitUntil(() => link(host) && inboxBadge(cache));
    answer = () => Response.json([]);
    const ready = sinon.spy();
    host.addEventListener('inbox-ready', ready);
    window.dispatchEvent(new Event('focus'));
    await waitUntil(() => host.hidden && !link(host) && ready.called);
    expect(inboxBadge(cache)?.waiting).to.equal(0);
  });

  it('rechecks the first expiry without paging or keeping an expired link', async () => {
    const clock = sinon.useFakeTimers({
      toFake: ['Date', 'setTimeout', 'clearTimeout'],
    });
    try {
      const host = await home();
      for (let i = 0; i < 20 && !link(host); i++) await clock.tickAsync(1);
      expect(link(host)).to.exist;
      answer = () => Response.json([]);
      await clock.tickAsync(3600000);
      expect(link(host)).to.be.null;
      expect(reads).to.eql([
        '?offset=0&decidable=true',
        '?offset=0&decidable=true',
      ]);
    } finally {
      clock.restore();
    }
  });

  it('does not lose an optional reply that arrives after the last routed item', async () => {
    rows = [found];
    let reply!: (response: Response) => void;
    answer = () => new Promise((resolve) => (reply = resolve));
    const view = await inbox();
    await waitUntil(() => view.shadowRoot!.querySelector('article'));
    view.shadowRoot!.querySelector<HTMLElement>('article .row')!.click();
    await view.updateComplete;
    next(view)!.click();
    await nextFrame();
    expect(text(view)).not.to.include('No more items to review.');
    reply(Response.json([review()]));
    await waitUntil(
      () => link(view) && next(view)?.textContent?.includes('Review next')
    );
    next(view)!.click();
    await waitUntil(() => view.shadowRoot!.activeElement === link(view));
  });

  it('clears a warm link and ignores the refresh on loss of the review grant', async () => {
    const host = await home();
    await waitUntil(() => link(host));
    let reply!: (response: Response) => void;
    answer = () => new Promise((resolve) => (reply = resolve));
    const view = await inbox();
    await waitUntil(() => reads.length === 2);
    expect(link(view)).to.exist;
    session([]);
    reply(Response.json([review('late')]));
    await nextFrame();
    expect(link(host)).to.be.null;
    expect(link(view)).to.be.null;
    expect(inboxBadge(cache)).to.be.undefined;
  });

  it('does not request unfiltered reviews on filtered and history pages or without authority', async () => {
    for (const search of [
      '?kind=access',
      '?q=example',
      '?range=7d',
      '?state=decided',
      '?kind=approvals&q=test',
    ]) {
      const view = await inbox(search);
      expect(link(view)).to.be.null;
    }
    session(['view_approvals', 'view_policies']);
    await inbox();
    await home();
    session(['manage_policies'], false);
    await home();
    expect(reads).to.eql([]);
  });

  it('lists older proposals even when no comparison was recorded', async () => {
    answer = () =>
      Response.json(
        ['abcd1234', 'abcd5678'].map((id) => ({
          ...review(id),
          proposer_name: 'Jane Doe',
        }))
      );
    const view = await inbox();
    await waitUntil(() => link(view));
    const links =
      view.shadowRoot!.querySelectorAll<HTMLAnchorElement>('.proposal-link a');
    expect(links).to.have.length(2);
    expect(links[1].getAttribute('href')).to.equal(
      '/console/rules?proposal=abcd5678'
    );
    expect(text(view)).to.include('Caller · Not recorded');
    expect(text(view)).to.include('Jane Doe');
    expect(text(view)).not.to.include('Member unavailable');
  });
  it('keeps individual rule proposals visible in the waiting list', async () => {
    answer = () =>
      Response.json(
        ['abcd1234', 'abcd5678'].map((id, i) => ({
          ...review(id),
          status: i ? 'conflict' : 'pending',
          proposer_name: 'Jane Doe',
          effect: {
            decision: 'Deny',
            caller: 'Billing operator',
            groups: [
              {
                server: 'Billing',
                tools: ['refund'],
                before: 'Allowed',
                after: 'Blocked',
              },
            ],
            risk: 'tightens',
          },
        }))
      );
    const view = await inbox();
    await waitUntil(
      () => view.shadowRoot!.querySelectorAll('.proposal-link').length === 2
    );
    expect(text(view)).to.include('Deny · 1 Billing tool');
    expect(text(view)).to.include('Conflict');
    expect(text(view)).to.include('#abcd1234');
    expect(text(view)).to.include('#abcd5678');
  });
  it('finds a conflict by prefix and opens the only matching review', async () => {
    answer = () =>
      Response.json([
        {
          ...review('abcdef12-0000-4000-8000-000000000001'),
          status: 'conflict',
          proposer_name: 'Jane Doe',
          proposer: { user_id: 'example' },
          effect: {
            decision: 'Deny',
            caller: 'Billing operator',
            groups: [
              {
                server: 'Billing',
                tools: ['refund'],
                before: 'Allowed',
                after: 'Blocked',
              },
            ],
            risk: 'tightens',
          },
          checks: { examples: [], warnings: [] },
          simulation: { compared: 0 },
          diff: { changes: [] },
        },
      ]);
    const view = await inbox('?q=ABCDEF12');
    const card = () =>
      view.shadowRoot!.querySelector('policy-proposals')?.shadowRoot;
    await waitUntil(() => card()?.querySelector('details[open]'));
    expect(reads).to.include('?offset=0&prefix=abcdef12');
    expect(card()!.textContent).to.include('Request an update');
    expect(card()!.textContent).to.include('Billing operator');
    expect(card()!.textContent).to.include('Jane Doe');
  });
});
