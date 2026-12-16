import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import {
  inboxFilters,
  inboxHref,
  inboxRoutes,
  type InboxRow,
} from '../../console-inbox-item';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import type { InboxView } from './inbox-view';
import { inboxViewName, registerInboxPinHandler } from './inbox-view';
import './inbox-view';
import './attention-view';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  beginConsoleSession,
  setConsoleSession,
  settleConsoleSession,
} from '../../console-session';
import { unifiedInboxKnownOff } from '../../console-inbox-item';

function approval(i: number, extra: Partial<InboxRow> = {}): InboxRow {
  return {
    id: `approval:req-${i}`,
    kind: 'approvals',
    priority: 0,
    deadline: new Date(Date.now() + (4 + i) * 60_000).toISOString(),
    requested_at: new Date(Date.now() - 60_000).toISOString(),
    decided_at: null,
    revision: 'pending:0:1',
    eligible: true,
    title: `Example agent asks to refund ${i}`,
    detail: 'Refunds over 100 need approval',
    evidence: {
      request_id: `req-${i}`,
      agent: 'Example agent',
      tool: 'stripe_create_refund',
      server: 'Stripe',
      arguments: { amount: 24000, customer: 'cus_example' },
      rule: 'Refunds over 100 need approval.',
      status: 'pending',
      votes: [],
    },
    case_id: `req-${i}`,
    fingerprint: null,
    state: 'waiting',
    ...extra,
  };
}

const failure: InboxRow = {
  ...approval(9),
  id: 'failure:flow-1:tool_error',
  kind: 'failures',
  priority: 4,
  deadline: null,
  eligible: true,
  title: 'Review pull requests failed 3 times',
  detail: 'Tool error',
  evidence: { flow_id: 'flow-1', flow: 'Review pull requests', count: 3 },
  fingerprint: 'tool_error:123',
};

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Inbox, the routed queue', () => {
  let fetchStub: sinon.SinonStub;
  let pages: (url: URL) => Response | Promise<Response>;
  let counts: Record<string, unknown>;
  const requests: URL[] = [];

  const mount = (
    pathname = '/console/inbox',
    search = ''
  ): Promise<InboxView> =>
    fixture<InboxView>(
      html`<inbox-view .location=${{ pathname, search }}></inbox-view>`
    );
  const root = (view: InboxView) => view.shadowRoot!;
  const ready = (view: InboxView) =>
    waitUntil(() =>
      root(view).querySelector('article, .empty, [role="alert"]')
    );

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    requests.length = 0;
    counts = {
      waiting: 3,
      decided: 327,
      mine: 0,
      by_kind: { approvals: 2, failures: 1 },
    };
    pages = () =>
      json({ items: [approval(1), approval(2), failure], next_cursor: null });
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      requests.push(url);
      if (url.pathname.endsWith('/console/inbox/count')) return json(counts);
      if (url.pathname.endsWith('/console/inbox/dismissed'))
        return json({ items: [] });
      if (url.pathname.endsWith('/console/inbox')) return pages(url);
      if (url.pathname.includes('/attention/dismissals/'))
        return json({ item_id: 'x' });
      return json({});
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    registerInboxPinHandler(null);
    resetConsolePreferencesForTest();
  });

  it('states the routed count and opens the first item without a click', async () => {
    const view = await mount();
    await ready(view);
    await waitUntil(() =>
      root(view).querySelector('.state')!.textContent!.includes('3 waiting')
    );
    expect(root(view).querySelector('h1')!.textContent).to.equal('Inbox');
    expect(root(view).querySelector('.state')!.textContent).to.contain(
      '3 waiting for you.'
    );
    const rows = root(view).querySelectorAll('.row');
    expect(rows).to.have.length(3);
    expect(rows[0].getAttribute('aria-expanded')).to.equal('true');
    expect(rows[1].getAttribute('aria-expanded')).to.equal('false');
    const decision = root(view).querySelector('inbox-decision')!;
    await decision.updateComplete;
    const buttons = Array.from(
      decision.shadowRoot!.querySelectorAll('sl-button')
    ).map((b) => b.textContent!.trim());
    expect(buttons).to.deep.equal(['Approve', 'Deny']);
    expect(
      root(view).querySelector('sl-button[variant="primary"]')!.textContent
    ).to.contain('Review next');
    await waitUntil(() =>
      root(view).querySelector('.count')!.textContent!.includes('of')
    );
    expect(root(view).querySelector('.count')!.textContent).to.contain(
      '3 of 3'
    );
  });

  it('orders the tabs Waiting then Decided and keeps filters in the URL', async () => {
    const view = await mount(
      '/console/inbox',
      '?kind=failures&range=7d&q=refund'
    );
    await ready(view);
    const tabs = Array.from(root(view).querySelectorAll('nav.tabs a'));
    expect(tabs.map((a) => a.textContent!.trim())).to.deep.equal([
      'Waiting',
      'Decided',
    ]);
    expect(tabs[1].getAttribute('href')).to.equal(
      '/console/inbox?state=decided&kind=failures&q=refund&range=7d'
    );
    const read = requests.find((u) => u.pathname.endsWith('/console/inbox'))!;
    expect(read.searchParams.get('kind')).to.equal('failures');
    expect(read.searchParams.get('range')).to.equal('7d');
    expect(read.searchParams.get('q')).to.equal('refund');
    expect(read.searchParams.get('limit')).to.equal('50');
  });

  it('restores Decided from a case link and respects an explicit state', () => {
    expect(inboxFilters('/console/inbox', '?tab=decided').state).to.equal(
      'decided'
    );
    expect(
      inboxFilters('/console/inbox', '?tab=decided&state=waiting').state
    ).to.equal('waiting');
  });

  it('keeps unresolved prices visible with no dismissal action', async () => {
    pages = () =>
      json({
        items: [
          approval(1, {
            kind: 'limits',
            id: 'price:example',
            evidence: {
              price_gap: true,
              model: 'example',
              ai_model_id: 'model-1',
              requests: 4,
            },
          }),
        ],
        next_cursor: null,
      });
    const view = await mount();
    await ready(view);
    const actions = root(view).querySelector('.advisory-actions')!;
    expect(actions.querySelector('a')!.getAttribute('href')).to.contain(
      '/console/models/model-1?pricing=edit&back='
    );
    expect(actions.querySelector('button,sl-button')).not.to.exist;
  });

  it('reads the approvals alias as the approvals kind', async () => {
    for (const path of ['/console/approvals', '/console/inbox/approvals']) {
      requests.length = 0;
      const view = await mount(path, '?x=1#top');
      await ready(view);
      const read = requests.find((u) => u.pathname.endsWith('/console/inbox'))!;
      expect(read.searchParams.get('kind')).to.equal('approvals');
    }
    expect(inboxFilters('/console/attention', '?kind=access').kind).to.equal(
      'access'
    );
    expect(inboxHref({ kind: 'approvals', state: 'decided' })).to.equal(
      '/console/inbox/approvals?state=decided'
    );
  });

  it('mounts on every Inbox address with the new console only', () => {
    const routes = inboxRoutes();
    expect(routes.map((r) => r.path)).to.deep.equal([
      'inbox',
      'inbox/approvals',
      'attention',
      'approvals',
    ]);
    const matches = (search: string) =>
      routes[0].matchesSearch!(new URLSearchParams(search));
    setNewConsoleForTest(false);
    expect(matches('')).to.equal(false);
    setNewConsoleForTest(true);
    expect(matches('?kind=access')).to.equal(true);
    expect(matches('?classic=1')).to.equal(false);
  });

  it('shows Decided newest first with Open latest and the record links', async () => {
    pages = (url) => {
      expect(url.searchParams.get('state')).to.equal('decided');
      return json({
        items: [
          approval(1, {
            state: 'decided',
            eligible: false,
            decided_at: new Date().toISOString(),
            evidence: {
              ...approval(1).evidence,
              status: 'approved',
              votes: [{ username: 'Jane Doe', approved: true }],
            },
          }),
        ],
        next_cursor: 'next',
      });
    };
    const view = await mount('/console/inbox', '?state=decided');
    await ready(view);
    expect(
      root(view).querySelector('sl-button[variant="primary"]')!.textContent
    ).to.contain('Open latest');
    const decision = root(view).querySelector('inbox-decision')!;
    await decision.updateComplete;
    const links = Array.from(decision.shadowRoot!.querySelectorAll('a')).map(
      (a) => a.textContent!.trim()
    );
    expect(links).to.include.members([
      'Open case',
      'Create a rule from this call',
      'Audit log',
    ]);
    expect(
      decision.shadowRoot!.querySelector('sl-badge')!.textContent
    ).to.contain('Approved');
    expect(root(view).querySelector('.more sl-button')).to.exist;
  });

  it('pages by cursor and keeps the rows above in place', async () => {
    pages = (url) =>
      url.searchParams.get('cursor')
        ? json({ items: [approval(60)], next_cursor: null })
        : json({
            items: Array.from({ length: 50 }, (_, i) => approval(i)),
            next_cursor: 'c1',
          });
    const view = await mount();
    await ready(view);
    const first = root(view).querySelector('article')!;
    const list = root(view).querySelector('.list')!;
    const offset = () =>
      first.getBoundingClientRect().top - list.getBoundingClientRect().top;
    const top = offset();
    root(view).querySelector<HTMLElement>('.more sl-button')!.click();
    await waitUntil(() => root(view).querySelectorAll('article').length === 51);
    expect(offset()).to.equal(top);
    const second = requests.filter((u) => u.searchParams.get('cursor'));
    expect(second[0].searchParams.get('cursor')).to.equal('c1');
  });

  it('keeps at most two pages live and restores the previous window', async () => {
    pages = (url) => {
      const start = Number(url.searchParams.get('cursor') ?? 0);
      return json({
        items: Array.from({ length: 50 }, (_, i) => approval(start + i)),
        next_cursor: start < 100 ? String(start + 50) : null,
      });
    };
    const view = await mount();
    await ready(view);
    const buttons = () =>
      root(view).querySelectorAll<HTMLElement>('.more sl-button');
    buttons()[0].click();
    await waitUntil(
      () => root(view).querySelectorAll('article').length === 100
    );
    buttons()[0].click();
    await waitUntil(() => root(view).textContent!.includes('Previous 50'));
    expect(root(view).querySelectorAll('article').length).to.equal(100);
    expect(root(view).querySelector('article .title')!.textContent).to.contain(
      'refund 50'
    );
    buttons()[0].click();
    await waitUntil(() =>
      root(view)
        .querySelector('article .title')!
        .textContent!.includes('refund 0')
    );
    expect(root(view).querySelectorAll('article').length).to.equal(100);
  });

  it('opens a directly linked item', async () => {
    const view = await mount(
      '/console/inbox',
      `?item=${encodeURIComponent(failure.id)}`
    );
    await ready(view);
    const rows = root(view).querySelectorAll('.row');
    expect(rows[2].getAttribute('aria-expanded')).to.equal('true');
    expect(rows[0].getAttribute('aria-expanded')).to.equal('false');
  });

  it('moves between rows by keyboard and Review next focuses the decision', async () => {
    const view = await mount();
    await ready(view);
    const rows = root(view).querySelectorAll<HTMLElement>('.row');
    rows[0].focus();
    rows[0].dispatchEvent(
      new KeyboardEvent('keydown', { key: 'j', bubbles: true, composed: true })
    );
    expect(root(view).activeElement).to.equal(rows[1]);
    root(view)
      .querySelector<HTMLElement>('sl-button[variant="primary"]')!
      .click();
    const decision = root(view).querySelector('inbox-decision')!;
    await waitUntil(
      () =>
        decision.shadowRoot!.activeElement?.textContent?.trim() === 'Approve'
    );
  });

  it('collapses an expanded row without moving the rows above', async () => {
    const view = await mount();
    await ready(view);
    const rows = root(view).querySelectorAll<HTMLElement>('.row');
    const top = rows[0].getBoundingClientRect().top;
    rows[1].click();
    await view.updateComplete;
    expect(rows[1].getAttribute('aria-expanded')).to.equal('true');
    expect(rows[0].getBoundingClientRect().top).to.equal(top);
  });

  it('dismisses an advisory with its fingerprint', async () => {
    const view = await mount();
    await ready(view);
    root(view).querySelectorAll<HTMLElement>('.row')[2].click();
    await view.updateComplete;
    const snooze = Array.from(
      root(view).querySelectorAll<HTMLElement>('.advisory-actions sl-button')
    ).find((b) => b.textContent!.includes('Snooze 7 days'))!;
    snooze.click();
    await waitUntil(() =>
      requests.some((u) => u.pathname.includes('/attention/dismissals/'))
    );
    const call = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).includes('/attention/dismissals/'))!;
    expect(JSON.parse(call.args[1].body)).to.deep.equal({
      fingerprint: 'tool_error:123',
      reason: 'snoozed',
      snooze_days: 7,
    });
  });

  it('says Requests for you will appear here when truly empty', async () => {
    counts = { waiting: 0, decided: 0, mine: 0, by_kind: {} };
    pages = () => json({ items: [], next_cursor: null });
    const view = await mount();
    await ready(view);
    await waitUntil(() =>
      root(view).querySelector('.state')!.textContent!.includes('Nothing')
    );
    expect(root(view).querySelector('.empty')!.textContent).to.contain(
      'Requests for you will appear here.'
    );
    expect(root(view).querySelector('.empty a')!.getAttribute('href')).to.equal(
      '/console'
    );
    expect(root(view).querySelector('sl-button[variant="primary"]')).to.equal(
      null
    );
  });

  it('offers Clear filters when filters match nothing', async () => {
    pages = () => json({ items: [], next_cursor: null });
    const view = await mount('/console/inbox', '?kind=limits');
    await ready(view);
    expect(root(view).querySelector('.empty')!.textContent).to.contain(
      'Nothing matches these filters.'
    );
  });

  it('names the failed region and retries it', async () => {
    let fail = true;
    pages = () =>
      fail
        ? json({ detail: 'no' }, 500)
        : json({ items: [approval(1)], next_cursor: null });
    const view = await mount();
    await ready(view);
    const alert = root(view).querySelector('[role="alert"]')!;
    expect(alert.textContent).to.contain('Could not load the Inbox.');
    fail = false;
    alert.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => root(view).querySelector('article'));
  });

  it('shows skeleton rows at once and no spinner over content', async () => {
    pages = () => new Promise(() => {});
    const view = await mount();
    await nextFrame();
    expect(root(view).querySelector('h1')!.textContent).to.equal('Inbox');
    expect(root(view).querySelector('nav.tabs')).to.exist;
    expect(root(view).querySelectorAll('.skeleton-row').length).to.equal(3);
    expect(root(view).querySelector('sl-spinner')).to.equal(null);
  });

  it('offers Pin view only when the pinned-views owner registers', async () => {
    const view = await mount('/console/inbox', '?kind=failures');
    await ready(view);
    const pin = () =>
      Array.from(root(view).querySelectorAll('.filters sl-button')).find((b) =>
        b.textContent!.includes('Pin view')
      );
    expect(pin()).to.equal(undefined);
    const saved = sinon.spy();
    registerInboxPinHandler(saved);
    view.requestUpdate();
    await view.updateComplete;
    (pin() as HTMLElement).click();
    expect(saved.firstCall.args[0].name).to.equal('Inbox: Waiting, failures');
    expect(saved.firstCall.args[0].href).to.equal(
      '/console/inbox?kind=failures'
    );
    expect(
      inboxViewName({ state: 'decided', kind: null, q: '', range: '7d' })
    ).to.equal('Inbox: Decided, 7d');
  });

  for (const width of [390, 820, 1280, 1440]) {
    it(`fits without sideways scroll at ${width}px`, async () => {
      await setViewport({ width, height: 900 });
      const long = approval(1, {
        title: 'Example agent asks ' + 'x'.repeat(300),
        evidence: {
          ...approval(1).evidence,
          arguments: { note: 'y'.repeat(4000) },
        },
      });
      pages = () => json({ items: [long, failure], next_cursor: null });
      const view = await mount();
      await ready(view);
      await nextFrame();
      const wide = Array.from(root(view).querySelectorAll<HTMLElement>('*'))
        .filter((el) => el.scrollWidth > width)
        .map((el) => `${el.tagName}.${el.className}:${el.scrollWidth}`);
      expect(wide, wide.join(' ')).to.deep.equal([]);
      expect(view.scrollWidth).to.be.at.most(width);
      if (width < 768) {
        const row = root(view).querySelector<HTMLElement>('.row')!;
        expect(row.getBoundingClientRect().height).to.be.at.least(44);
      }
    });
  }

  it('hands a cold-loaded legacy page to the Inbox once the new frame resolves', async () => {
    beginConsoleSession();
    const legacy = await fixture<HTMLElement>(
      html`<attention-view></attention-view>`
    );
    expect(legacy.shadowRoot!.querySelector('inbox-view')).to.equal(null);
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: '1',
    });
    setNewConsoleForTest(true);
    setConsoleSession({ enabled: true, permissions: null, cache });
    settleConsoleSession();
    await waitUntil(() => legacy.shadowRoot!.querySelector('inbox-view'));
    setConsoleSession(null);
  });

  it('keeps the legacy page in the old frame and with classic=1', () => {
    setNewConsoleForTest(false);
    expect(unifiedInboxKnownOff('')).to.equal(true);
    setNewConsoleForTest(true);
    expect(unifiedInboxKnownOff('')).to.equal(false);
    expect(unifiedInboxKnownOff('?classic=1')).to.equal(true);
  });
});
