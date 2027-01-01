import { setUndoWindowForTest } from '../../approval-hold';
import {
  bulkGroups,
  selectable,
  selectedByAll,
} from '../../console-inbox-bulk';
import { clearTypedReasonsForTest } from '../../components/inbox-decision';
import { INBOX_CHANGED_EVENT } from '../../console-inbox-item';
import { putAwayRefusal, refusedDecisions } from '../../console-refusals';
import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../../test-helpers/live-gap';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import type SlSwitch from '@shoelace-style/shoelace/dist/components/switch/switch.js';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import {
  inboxBadge,
  inboxOrigin,
  inboxFilters,
  inboxHref,
  inboxRoutes,
  type InboxRow,
} from '../../console-inbox-item';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
  setNewConsoleForTest,
  takeInitialViews,
} from '../../utils/console-preferences';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { InboxView } from './inbox-view';
import { readPins } from '../../console-pins';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import './inbox-view';
import './attention-view';
import { workerRow } from '../../test-helpers/worker-row';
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
      can_approve: true,
      high_risk: false,
      arguments_complete: true,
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
  evidence: {
    flow_id: 'flow-1',
    flow: 'Review pull requests',
    cause: 'tool_error',
    count: 3,
  },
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
  let priceGaps: Record<string, unknown>[] = [];
  let dismissed: Record<string, unknown>[] = [];
  const requests: URL[] = [];

  const mount = (
    pathname = '/console/inbox',
    search = ''
  ): Promise<InboxView> =>
    fixture<InboxView>(
      html`<inbox-view .location=${{ pathname, search }}></inbox-view>`
    );
  const root = (view: InboxView) => view.shadowRoot!;
  // The frame hands its permissions over before the page mounts. Here they come
  // from the profile, which may answer after the list.
  const ready = (view: InboxView) =>
    waitUntil(
      () =>
        view['permissions'] !== undefined &&
        root(view).querySelector('article, .empty, [role="alert"]')
    );

  /** The list, with its first row opened by a press. */
  const opened = async (view: InboxView, at = 0) => {
    await ready(view);
    root(view).querySelectorAll<HTMLElement>('.row')[at].click();
    await view.updateComplete;
  };

  beforeEach(async () => {
    setUndoWindowForTest(0);
    clearTypedReasonsForTest();
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    requests.length = 0;
    priceGaps = [];
    dismissed = [];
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
        return json({ items: dismissed });
      if (url.pathname.endsWith('/console/price-gaps'))
        return json({ items: priceGaps });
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
    resetConsolePreferencesForTest();
  });

  describe('supervised workers', () => {
    const question = workerRow();
    const broken = workerRow(
      { worker_state: 'failed', question: null, summary: 'No disk space.' },
      {
        id: 'worker:spawn-2',
        kind: 'failures',
        title: 'Worker docs-2 failed',
        detail: 'No disk space. · Refresh docs',
        fingerprint: 'failed:outcome-2',
      }
    );
    const article = (view: InboxView, id: string) =>
      root(view).querySelector<HTMLElement>(`article[data-id="${id}"]`);

    const mixed = async () => {
      const first = workerRow(
        {},
        {
          can_dismiss: true,
          deadline: new Date(Date.now() + 604800000).toISOString(),
          title: 'Which branch should the next release use? '.repeat(3),
        }
      );
      pages = () =>
        json({
          items: [
            first,
            ...Array.from({ length: 35 }, (_, i) => approval(i + 1)),
          ],
          next_cursor: null,
        });
      counts = {
        waiting: 36,
        decisions: 36,
        mine: 0,
        decided: 4,
        by_kind: { questions: 1, approvals: 35 },
      };
      const view = await mount();
      await ready(view);
      const item = article(view, first.id)!;
      const open = async () => {
        item.querySelector<HTMLElement>('.open-row')!.click();
        await waitUntil(() =>
          item
            .querySelector('inbox-worker')
            ?.shadowRoot?.querySelector('sl-textarea')
        );
        await nextFrame();
        return item.querySelector('inbox-worker')!;
      };
      return { view, item, open, first };
    };

    it('renders every loaded row in the two-page window even across tall headings', async () => {
      const { view } = await mixed();
      root(view).querySelector<HTMLElement>('.group')!.style.height = '700px';
      await nextFrame();
      expect(root(view).querySelectorAll('article')).to.have.length(36);
    });

    for (const selector of ['inbox-dismiss', '.title'])
      it('preserves the position and width of ' + selector, async () => {
        const { view, item, open } = await mixed();
        // Measure the row after the page entrance animation.
        for (const animation of root(view)
          .querySelector('.page')!
          .getAnimations())
          animation.finish();
        const bounds = () =>
          item.querySelector(selector)!.getBoundingClientRect();
        const before = bounds();
        await open();
        expect(bounds().x).to.be.closeTo(before.x, 1);
        expect(bounds().y).to.be.closeTo(before.y, 1);
        expect(bounds().width).to.be.closeTo(before.width, 1);
      });

    it('focuses the answer on open', async () => {
      const { open } = await mixed();
      expect((await open()).shadowRoot!.activeElement?.localName).to.equal(
        'sl-textarea'
      );
    });

    it('leaves age visible beside a request that has a deadline', async () => {
      const { item } = await mixed();
      expect(item.querySelector('time.when')).to.exist;
    });

    it('gives Answer the primary style', async () => {
      const { item } = await mixed();
      expect(item.querySelector('.open-row')!.getAttribute('variant')).to.equal(
        'primary'
      );
    });

    for (const check of ['draft', 'controls', 'count', 'busy'])
      it('keeps sending state consistent: ' + check, async () => {
        const { view, item, open } = await mixed();
        const worker = await open();
        const field = worker.shadowRoot!.querySelector('sl-textarea')!;
        field.value = 'Release';
        field.dispatchEvent(new CustomEvent('sl-input'));
        await worker.updateComplete;
        let release!: () => void;
        const response = new Promise<Response>((resolve) => {
          release = () => resolve(json({}));
        });
        fetchStub.callsFake(() => response);
        const send =
          worker.shadowRoot!.querySelector<HTMLElement>('[data-send]')!;
        send.click();
        await nextFrame();
        try {
          if (check === 'busy') expect(send.textContent).to.contain('Sending…');
          if (check === 'controls')
            expect(item.querySelector('inbox-dismiss')).to.equal(null);
          if (check === 'count') expect(view['counts']?.waiting).to.equal(35);
          if (check === 'draft') {
            root(view).querySelectorAll<HTMLElement>('.row')[1].click();
            await nextFrame();
            expect(field.isConnected && field.value).to.equal('Release');
          }
        } finally {
          release();
        }
      });

    it('replaces stale actions immediately and expires the receipt', async () => {
      const { view, item, first } = await mixed();
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        item.dispatchEvent(
          new CustomEvent('inbox-decided', {
            bubbles: true,
            detail: { id: first.id, text: 'Answered' },
          })
        );
        await view.updateComplete;
        expect(article(view, first.id)).to.equal(null);
        expect(root(view).querySelector('.decided-line')).to.exist;
        await clock.tickAsync(6100);
        expect(root(view).querySelector('.decided-line')).to.equal(null);
        expect(article(view, first.id)).to.equal(null);
      } finally {
        clock.restore();
      }
    });

    it('retains compatible counts while switching waiting filters', async () => {
      const { view } = await mixed();
      const previous = view['counts'];
      view['apply']({ ...view['filters'], kind: 'approvals' }, false);
      expect(view['counts']).to.deep.equal(previous);
    });

    it('lists a question under decisions and a failure under failures', async () => {
      pages = () => json({ items: [question, broken], next_cursor: null });
      const view = await mount();
      await ready(view);
      expect(
        [...root(view).querySelectorAll('.group h2')].map((h) => h.textContent)
      ).to.deep.equal(['Needs your decision', 'Failures']);
      const row = article(view, 'worker:spawn-1')!;
      expect(row.querySelector('.title')!.textContent).to.equal(
        'Worker docs-1 has a question'
      );
      expect(row.querySelector('.detail')!.textContent).to.contain(
        'Which branch? · Refresh docs · under Release conductor'
      );
      if (!row.querySelector('inbox-worker'))
        row.querySelector<HTMLElement>('.open-row')!.click();
      await waitUntil(() =>
        row
          .querySelector('inbox-worker')
          ?.shadowRoot?.querySelector('sl-textarea')
      );
    });

    it('says on the closed row what an answer does next, and what it did (#3597)', async () => {
      const planned = workerRow(
        {},
        {
          if_decided: {
            action: 'resume',
            session_id: 'worker-session',
            name: 'docs-1',
            host: 'example-host',
            reason: 'The session that asked has ended and is resumed.',
            until: null,
            alternatives: [
              { action: 'hold', session_id: null, name: 'Record only' },
            ],
          },
        }
      );
      pages = () => json({ items: [planned, broken], next_cursor: null });
      const view = await mount();
      await ready(view);
      expect(
        article(view, 'worker:spawn-1')!.querySelector('.detail')!.textContent
      ).to.contain(
        'Your answer resumes docs-1 on example-host · Which branch? · Refresh docs'
      );
      // A failure asked nothing, and a row without a plan reads as before.
      expect(
        article(view, 'worker:spawn-2')!.querySelector('.detail')!.textContent
      ).to.contain('No disk space. · Refresh docs');

      const answered = workerRow(
        {
          comment: 'Use main',
          continuation: {
            action: 'start',
            session_id: null,
            name: 'Example agent',
            host: 'example-host',
            state: 'started',
            reason: null,
            fallback_from: ['resume'],
            until: null,
            command_id: 'command-1',
          },
        },
        {
          state: 'decided',
          decided_at: new Date().toISOString(),
          detail: 'Use main · docs-1',
        }
      );
      pages = () => json({ items: [answered], next_cursor: null });
      const earlier = await mount('/console/inbox', '?state=decided');
      await ready(earlier);
      expect(
        article(earlier, 'worker:spawn-1')!.querySelector('.detail')!
          .textContent
      ).to.contain(
        'Use main · docs-1 · Could not resume, started a new session on example-host instead'
      );
    });

    it('opens the linked worker and marks its failure as handled with Undo', async () => {
      let items = [question, broken];
      pages = () => json({ items, next_cursor: null });
      const view = await mount('/console/inbox', '?item=worker:spawn-2');
      await ready(view);
      const button = () =>
        article(view, 'worker:spawn-2')
          ?.querySelector('inbox-worker')
          ?.shadowRoot?.querySelector<HTMLElement>('[data-handled]');
      await waitUntil(button);
      items = [question];
      button()!.click();
      await waitUntil(() =>
        root(view).querySelector('[data-decided="worker:spawn-2"]')
      );
      const line = root(view).querySelector('[data-decided="worker:spawn-2"]')!;
      expect(line.textContent).to.contain(
        'Worker docs-2 failed: marked as handled for everyone.'
      );
      expect(line.textContent).to.contain('Undo');
      const write = fetchStub
        .getCalls()
        .find((c) => String(c.args[0]).includes('/attention/dismissals/'))!;
      expect(JSON.parse(write.args[1].body)).to.deep.equal({
        fingerprint: 'failed:outcome-2',
        reason: 'fixed',
      });
    });

    it('re-reads for worker events, not for every session step', async () => {
      pages = () => json({ items: [question], next_cursor: null });
      const view = await mount();
      await ready(view);
      const subscribe = unifiedWebSocketManager.subscribe as sinon.SinonStub;
      const live = subscribe
        .getCalls()
        .find((call) => call.args[0] === 'runtime_sessions')!.args[1];
      const request = sinon.spy(view['activity'], 'request');
      live({ type: 'runtime_session_tool_ended' });
      expect(request.callCount).to.equal(0);
      live({ type: 'runtime_session_outcome_declared' });
      expect(request.callCount).to.equal(1);
    });
  });

  describe('a request raised while live updates were away', () => {
    beforeEach(startLive);
    afterEach(endLive);

    it('leaves the same gap under the tabs as the other pages', async () => {
      const view = await mount();
      await ready(view);
      const tabs = root(view).querySelector('.page-tabs')!;
      const bar = root(view).querySelector('.filters')!;
      const gap = () =>
        bar.getBoundingClientRect().top - tabs.getBoundingClientRect().bottom;
      await setViewport({ width: 1440, height: 900 });
      expect(gap()).to.be.closeTo(16, 1);
      await setViewport({ width: 390, height: 844 });
      expect(gap()).to.be.closeTo(12, 1);
      await setViewport({ width: 1440, height: 900 });
    });

    it('appears after the return, with the count, the open item and its typed text', async () => {
      let rows = [approval(1), approval(2)];
      pages = () => json({ items: rows, next_cursor: null });
      const view = await mount();
      await opened(view);
      const decision = root(view).querySelector<
        HTMLElement & { updateComplete: Promise<unknown> }
      >('inbox-decision')!;
      await decision.updateComplete;
      [...decision.shadowRoot!.querySelectorAll('button')]
        .find((b) => /reason/i.test(b.textContent!))!
        .click();
      await waitUntil(() => decision.shadowRoot!.querySelector('textarea'));
      const field = decision.shadowRoot!.querySelector('textarea')!;
      field.value = 'Half a sentence';
      field.dispatchEvent(new Event('input'));
      field.focus();
      // From the title: the page may still be moving in.
      const top = (selector: string): number =>
        root(view).querySelector(selector)!.getBoundingClientRect().top;
      const place = (): number =>
        top('article[data-id="approval:req-1"]') - top('h1');
      const before = place();

      dropLive();
      rows = [approval(1), approval(2), approval(3)];
      counts = { ...counts, waiting: 4 };
      const asked = requests.length;
      await new Promise((resolve) => setTimeout(resolve, 100));
      expect(requests.length, 'nothing is asked while away').to.equal(asked);
      view['activity'].reset();
      returnLive();

      await waitUntil(() =>
        root(view).querySelector('article[data-id="approval:req-3"]')
      );
      await waitUntil(() =>
        requests.slice(asked).some((url) => url.pathname.endsWith('/count'))
      );
      expect(root(view).querySelector('inbox-decision')).to.equal(decision);
      expect(field.isConnected).to.equal(true);
      expect(field.value).to.equal('Half a sentence');
      expect(decision.shadowRoot!.activeElement).to.equal(field);
      expect(place()).to.be.closeTo(before, 1);
    });

    it('reads the list once for several drops in a row', async () => {
      const view = await mount();
      await ready(view);
      await new Promise((resolve) => setTimeout(resolve, 50));
      const lists = () =>
        requests.filter((url) => url.pathname.endsWith('/console/inbox'))
          .length;
      const before = lists();
      view['activity'].reset();
      for (let i = 0; i < 10; i++) {
        dropLive();
        returnLive();
        await new Promise((resolve) => setTimeout(resolve, 15));
      }
      await waitUntil(() => lists() > before);
      await new Promise((resolve) => setTimeout(resolve, 400));
      expect(lists()).to.equal(before + 1);
    });
  });

  it('keeps one line for each decision after its row leaves the list', async () => {
    let rows = [approval(1), approval(2), approval(3)];
    pages = () => json({ items: rows, next_cursor: null });
    const view = await mount();
    await ready(view);
    const decide = async (n: number, text: string): Promise<void> => {
      const article = root(view).querySelector<HTMLElement>(
        `article[data-id="approval:req-${n}"]`
      )!;
      if (!article.querySelector('inbox-decision'))
        article.querySelector<HTMLElement>('.row')!.click();
      await view.updateComplete;
      rows = rows.filter((item) => item.id !== `approval:req-${n}`);
      article.querySelector('inbox-decision')!.dispatchEvent(
        new CustomEvent('inbox-decided', {
          bubbles: true,
          composed: true,
          detail: {
            id: `approval:req-${n}`,
            approved: true,
            text,
            href: `/console/approvals/req-${n}`,
          },
        })
      );
      await waitUntil(() => !article.isConnected, 'the row leaves', {
        timeout: 4000,
      });
    };
    const order = () =>
      [
        ...root(view).querySelectorAll<HTMLElement>('article, .decided-line'),
      ].map((el) =>
        el.dataset.decided
          ? el.querySelector('span')!.textContent!.trim()
          : el.dataset.id
      );
    await decide(2, 'Approved create_refund.');
    expect(order()).to.deep.equal([
      'approval:req-1',
      'Approved create_refund.',
      'approval:req-3',
    ]);
    expect(
      root(view).querySelector('.decided-line a')!.getAttribute('href')
    ).to.equal('/console/approvals/req-2');
    await decide(1, 'Answered: Friday');
    expect(order()).to.have.members([
      'Answered: Friday',
      'Approved create_refund.',
      'approval:req-3',
    ]);
    expect(order().at(-1)).to.equal('approval:req-3');
    // The last decision still says what happened above the empty Inbox.
    await decide(3, 'Denied delete_branch.');
    expect(order()).to.include('Denied delete_branch.');
    expect(root(view).querySelector('.empty')).to.exist;
  });

  it('shows the owner sentence once in each opened rollout notice', async () => {
    const sentence = 'Onboard agents is still with Jane Doe.';
    const notices = ['expired', 'insufficient_access'].map((notice, i) =>
      approval(i, {
        id: 'plan-notice:' + notice,
        kind: 'assignments',
        deadline: null,
        detail: sentence,
        evidence: { step: 'agents', notice },
      })
    );
    pages = () => json({ items: notices, next_cursor: null });
    const view = await mount();
    await ready(view);
    const articles = root(view).querySelectorAll('article');
    expect(articles).to.have.length(2);
    for (const article of articles) {
      const button = article.querySelector<HTMLButtonElement>('button.row')!;
      if (button.getAttribute('aria-expanded') === 'false') button.click();
      await waitUntil(() =>
        article.querySelector('inbox-notice')?.shadowRoot?.querySelector('a')
      );
      const notice = article.querySelector('inbox-notice')!;
      expect(article.querySelector('.detail')!.textContent).to.equal(sentence);
      expect(notice.shadowRoot!.textContent).not.to.contain(sentence);
      expect(
        notice.shadowRoot!.querySelector('a')!.getAttribute('href')
      ).to.equal('/console/plan#agents');
    }
  });

  it('lists price notices dismissed for this person apart from account-wide ones', async () => {
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    // Spend access only: no agent management, so no account-wide list.
    setConsoleSession({ enabled: true, cache, permissions: ['view_cost'] });
    priceGaps = [
      {
        id: 'price:example/hidden',
        model_alias: 'example/hidden',
        requests: 2,
        first_at: '2026-11-02T09:30:00+00:00',
        last_at: '2026-11-05T09:30:00+00:00',
        providers: [],
        cause: 'id_absent',
        ai_model_id: null,
        model_name: null,
        current_alias: null,
        fingerprint: 'a'.repeat(64),
        editor: { available: false, ai_model_id: null },
        historical: { available: false, reason: 'no_model_record' },
        dismissed: true,
      },
    ];
    try {
      const view = await mount('/console/inbox');
      await ready(view);
      const mine = () =>
        root(view).querySelector('price-gap-dismissed')?.shadowRoot
          ?.textContent ?? '';
      await waitUntil(() => mine().includes('Dismissed for you (1)'));
      // Collapsed it holds only the count; rows are read when opened.
      expect(mine()).not.to.contain('example/hidden');
      root(view)
        .querySelector('price-gap-dismissed')!
        .shadowRoot!.querySelector('details')!.open = true;
      await waitUntil(() => mine().includes('example/hidden'));
      expect(root(view).querySelector('details.dismissed')).to.equal(null);
      const decided = await mount('/console/inbox', '?state=decided');
      await ready(decided);
      expect(root(decided).querySelector('price-gap-dismissed')).to.equal(null);
    } finally {
      setConsoleSession(null);
    }
  });

  it('names the answer to a server request on its closed row', async () => {
    const asked = (id: string, state: string): InboxRow =>
      approval(1, {
        id,
        kind: 'access',
        state: 'decided',
        decided_at: new Date().toISOString(),
        title: id,
        evidence: { server_request: true, request_id: id, state },
      });
    pages = () =>
      json({
        items: [asked('a', 'connected'), asked('b', 'declined')],
        next_cursor: null,
      });
    const view = await mount('/console/inbox', '?state=decided');
    await ready(view);
    expect(
      [...root(view).querySelectorAll('article sl-badge.chip')].map((chip) =>
        chip.textContent!.trim()
      )
    ).to.eql(['Connected', 'Declined']);
  });

  it('scopes a standalone Inbox to a fresh Web Crypto identity', async () => {
    const uuid = sinon.stub(crypto, 'randomUUID');
    uuid.onFirstCall().returns('00000000-0000-4000-8000-000000000001');
    uuid.onSecondCall().returns('00000000-0000-4000-8000-000000000002');
    const first = await mount();
    const second = await mount();
    expect(first['cache']!.scope.person).to.equal(
      'inbox-00000000-0000-4000-8000-000000000001'
    );
    expect(second['cache']!.scope.person).to.equal(
      'inbox-00000000-0000-4000-8000-000000000002'
    );
  });

  it('requires secure bytes when randomUUID is unavailable', () => {
    sinon.stub(crypto, 'randomUUID').value(undefined);
    sinon.stub(crypto, 'getRandomValues').throws(new Error('No secure bytes'));
    const view = document.createElement('inbox-view') as InboxView;
    expect(() => view.connectedCallback()).to.throw('No secure bytes');
    expect(view['cache']).to.equal(undefined);
  });

  it('states the routed count and opens a row only when it is pressed', async () => {
    const view = await mount();
    await ready(view);
    await waitUntil(() =>
      root(view).querySelector('.state')!.textContent!.includes('2 waiting')
    );
    expect(root(view).querySelector('h1')!.textContent).to.equal('Inbox');
    expect(root(view).querySelector('.state')!.textContent).to.contain(
      '2 waiting for you.'
    );
    const rows = root(view).querySelectorAll('.row');
    expect(rows).to.have.length(3);
    expect(root(view).querySelector('.row[aria-expanded="true"]')).to.equal(
      null
    );
    (rows[0] as HTMLElement).click();
    await view.updateComplete;
    expect(rows[0].getAttribute('aria-expanded')).to.equal('true');
    const decision = root(view).querySelector('inbox-decision')!;
    await decision.updateComplete;
    const buttons = Array.from(
      decision.shadowRoot!.querySelectorAll('sl-button')
    ).map((b) => b.textContent!.trim());
    expect(buttons).to.deep.equal(['Deny', 'Approve']);
    expect(
      root(view).querySelector('sl-button[variant="primary"]')!.textContent
    ).to.contain('Review next');
    await waitUntil(() =>
      root(view).querySelector('.count')!.textContent!.includes('of')
    );
    expect(root(view).querySelector('.count')!.textContent).to.contain(
      '2 of 2'
    );
  });

  it('says how one kind relates to the number in the menu', async () => {
    counts = {
      ...counts,
      waiting: 5,
      decisions: 4,
      by_kind: { approvals: 2, questions: 2, failures: 1 },
    };
    const view = await mount('/console/inbox', '?kind=approvals');
    await ready(view);
    await waitUntil(() =>
      root(view).querySelector('.state')!.textContent!.includes('waiting')
    );
    expect(root(view).querySelector('.state')!.textContent).to.contain(
      'Approvals: 2 waiting for you, of 4 requests that need your decision.'
    );
  });

  it('opens nothing by itself, whatever waits', async () => {
    counts = { ...counts, waiting: 4, by_kind: { approvals: 3, failures: 1 } };
    pages = () =>
      json({
        items: [
          failure,
          approval(1, {
            evidence: { ...approval(1).evidence, arguments_complete: false },
          }),
          approval(2),
          approval(3),
        ],
        next_cursor: null,
      });
    const view = await mount();
    await ready(view);
    await nextFrame();
    expect(root(view).querySelector('.row[aria-expanded="true"]')).to.equal(
      null
    );
    expect(
      root(view).querySelector('[data-id="approval:req-3"] .detail')
        ?.textContent
    ).to.include('stripe_create_refund');
  });

  describe('requests first, then grouped notices', () => {
    const press = async (view: InboxView, id: string, key: string) => {
      const row = root(view).querySelector<HTMLElement>(
        `[data-id="${id}"] .row`
      )!;
      row.focus();
      row.dispatchEvent(
        new KeyboardEvent('keydown', { key, bubbles: true, composed: true })
      );
      await view.updateComplete;
    };
    const votes = () =>
      requests.filter((url) => /\/(approve|decline)$/.test(url.pathname));
    const said = (view: InboxView) => root(view).textContent!;
    const dialogButton = async (name: 'confirm' | 'cancel') => {
      const selector =
        name === 'confirm'
          ? '[data-testid="confirm-dialog-confirm"]'
          : '.cancel';
      const find = () =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector<HTMLElement>(selector);
      await waitUntil(find);
      find()!.click();
    };
    afterEach(() => resetConfirmDialogForTests());

    it('heads each group once, decisions before notices', async () => {
      const limit = (id: string, priority: number): InboxRow => ({
        ...failure,
        id,
        kind: 'limits',
        priority,
      });
      pages = () =>
        json({
          items: [
            approval(1),
            approval(2),
            limit('limit:1', 2),
            failure,
            { ...failure, id: 'failure:2' },
            limit('limit:2', 5),
          ],
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      const headings = [...root(view).querySelectorAll('.list .group')].map(
        (group) => group.querySelector('h2')!.textContent!.trim()
      );
      expect(headings).to.deep.equal([
        'Needs your decision',
        'Limits stopping work',
        'Failures',
        'Limits and prices',
      ]);
    });

    it('decides a closed row in place and keeps the next one where it was', async () => {
      const view = await mount();
      await ready(view);
      const second = () =>
        root(view).querySelector('[data-id="approval:req-2"]')!;
      const bar = second().querySelector('inbox-decision')!;
      expect(bar.bar).to.equal(true);
      expect(second().querySelector('.when')).to.exist;
      const height = second()
        .querySelector('.line')!
        .getBoundingClientRect().height;
      bar
        .shadowRoot!.querySelector<HTMLElement>('sl-button[variant=success]')!
        .click();
      await waitUntil(() => votes().length === 1);
      expect(votes()[0].pathname).to.contain('/req-2/approve');
      expect(second()).not.to.exist;
      const line = () =>
        root(view).querySelector<HTMLElement>('.decided-line')!;
      pages = () => json({ items: [approval(1), failure], next_cursor: null });
      await waitUntil(line, 'no confirmation', { timeout: 4000 });
      expect(line().textContent).to.contain('Approved');
      expect(line().offsetHeight).to.be.lessThan(height);
    });

    it('opens a request that must be read, and takes no vote', async () => {
      pages = () =>
        json({
          items: [
            approval(1),
            approval(2, {
              evidence: { ...approval(2).evidence, high_risk: true },
            }),
            approval(3, { kind: 'questions', title: 'Which region?' }),
          ],
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      const row = (n: number) =>
        root(view).querySelector(`[data-id="approval:req-${n}"]`)!;
      expect(row(3).querySelector('.open-row')!.textContent!.trim()).to.equal(
        'Answer'
      );
      const review = [
        ...row(2)
          .querySelector('inbox-decision')!
          .shadowRoot!.querySelectorAll<HTMLElement>('sl-button'),
      ].find((b) => b.textContent!.trim() === 'Review')!;
      review.click();
      await waitUntil(() => row(2).querySelector('.body inbox-decision'));
      expect(row(2).querySelector('inbox-decision[bar]')).to.equal(null);
      expect(root(view).activeElement).to.equal(row(2).querySelector('.row'));
      expect(votes().length).to.equal(0);
    });

    it('decides and dismisses nothing while somebody types', async () => {
      pages = () =>
        json({
          items: [1, 2, 3].map((i) => approval(i, { can_dismiss: true })),
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      const before = requests.length;
      for (const text of ['banana', 'please check', 'DEAD'])
        for (const key of text) await press(view, 'approval:req-1', key);
      await nextFrame();
      expect(votes().length).to.equal(0);
      expect(
        requests.slice(before).filter((url) => /dismiss$/.test(url.pathname))
      ).to.deep.equal([]);
      expect(document.querySelector('confirm-dialog sl-dialog[open]')).to.equal(
        null
      );
      expect(root(view).querySelector('textarea')).to.equal(null);
    });

    describe('one deliberate press', () => {
      const buttonOf = (view: InboxView, id: string, label: string) => {
        const bar = root(view).querySelector(
          `[data-id="${id}"] inbox-decision`
        )!;
        return Array.from(
          bar.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')
        ).find((button) => button.textContent!.trim() === label)!;
      };

      it('takes no repeat of a held key on any button of the page', async () => {
        const view = await mount();
        await ready(view);
        const targets = [
          buttonOf(view, 'approval:req-1', 'Approve'),
          buttonOf(view, 'approval:req-2', 'Deny'),
          root(view).querySelector<HTMLElement>('.row')!,
          root(view).querySelector<HTMLElement>(
            'sl-button[variant="primary"]'
          )!,
        ];
        for (const target of targets)
          for (const repeat of [false, true]) {
            const event = new KeyboardEvent('keydown', {
              key: 'Enter',
              repeat,
              bubbles: true,
              composed: true,
              cancelable: true,
            });
            target.dispatchEvent(event);
            expect(event.defaultPrevented, target.outerHTML).to.equal(repeat);
          }
      });

      it('takes no second click of a double click as a decision', async () => {
        const view = await mount();
        await ready(view);
        for (const label of ['Approve', 'Deny'])
          buttonOf(view, 'approval:req-2', label).dispatchEvent(
            new MouseEvent('click', {
              detail: 2,
              bubbles: true,
              composed: true,
            })
          );
        await nextFrame();
        expect(votes().length).to.equal(0);
      });
    });

    describe('Undo', () => {
      const bar = (view: InboxView, id: string) =>
        root(view).querySelector(`[data-id="${id}"] .line inbox-decision`)!
          .shadowRoot!;
      const approve = (view: InboxView, id: string) =>
        bar(view, id).querySelector<HTMLElement>(
          'sl-button[variant="success"]'
        );

      it('sends an approval only once it can no longer be undone', async () => {
        setUndoWindowForTest(200);
        const view = await mount();
        await ready(view);
        const id = 'approval:req-2';
        approve(view, id)!.click();
        await waitUntil(() => bar(view, id).querySelector('[data-undo]'));
        expect(bar(view, id).textContent).to.include('Nothing has run yet');
        expect(approve(view, id)).to.equal(null);
        expect(votes().length).to.equal(0);
        bar(view, id).querySelector<HTMLElement>('[data-undo]')!.click();
        await waitUntil(() => approve(view, id));
        await new Promise((resolve) => setTimeout(resolve, 250));
        expect(votes().length, 'sent after Undo').to.equal(0);

        approve(view, id)!.click();
        await waitUntil(() => votes().length === 1);
        expect(votes()[0].pathname).to.include('req-2/approve');
      });

      it('sends it at once when the page goes away', async () => {
        setUndoWindowForTest(60_000);
        const view = await mount();
        await ready(view);
        // Enough time is left on this one to offer Undo for a minute.
        pages = () => json({ items: [], next_cursor: null });
        const row = root(view).querySelector<InboxDecision>(
          '[data-id="approval:req-2"] .line inbox-decision'
        )!;
        approve(view, 'approval:req-2')!.click();
        await waitUntil(() => row.shadowRoot!.querySelector('[data-undo]'));
        window.dispatchEvent(new Event('pagehide'));
        await waitUntil(() => votes().length === 1);
      });

      it('does not wait when the deadline is close, and never for a denial', async () => {
        setUndoWindowForTest(5000);
        pages = () =>
          json({
            items: [
              approval(1),
              approval(2, {
                deadline: new Date(Date.now() + 10_000).toISOString(),
              }),
              approval(3),
            ],
            next_cursor: null,
          });
        const view = await mount();
        await ready(view);
        approve(view, 'approval:req-2')!.click();
        await waitUntil(() => votes().length === 1);
        Array.from(
          bar(view, 'approval:req-3').querySelectorAll<HTMLElement>('sl-button')
        )
          .find((button) => button.textContent!.trim() === 'Deny')!
          .click();
        await waitUntil(() => votes().length === 2);
      });
    });

    describe('a request that somebody else decides', () => {
      const id = 'approval:req-1';
      const settled = (): InboxRow =>
        approval(1, {
          state: 'decided',
          decided_at: new Date().toISOString(),
          evidence: {
            ...approval(1).evidence,
            status: 'approved',
            votes: [{ username: 'Ana', approved: true }],
          },
        });
      const decideElsewhere = (): void => {
        pages = (url) =>
          json({
            items:
              url.searchParams.get('state') === 'decided'
                ? [settled()]
                : [approval(2), approval(3)],
            next_cursor: null,
          });
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
      };
      const body = (view: InboxView) =>
        root(view).querySelector<InboxDecision>(
          `[data-id="${id}"] .body inbox-decision`
        )?.shadowRoot;
      const typeReason = async (view: InboxView, text: string) => {
        await root(view)
          .querySelector<InboxDecision>(
            `[data-id="${id}"] .body inbox-decision`
          )!
          .askReason();
        const field = body(view)!.querySelector('textarea')!;
        field.value = text;
        field.dispatchEvent(new Event('input'));
        return field;
      };

      it('keeps the row, the typed text and the cursor, and names who', async () => {
        const view = await mount();
        await opened(view);
        const field = await typeReason(view, 'Wrong customer, ask');
        decideElsewhere();
        await waitUntil(() => body(view)?.textContent?.includes('by Ana'));
        expect(body(view)!.activeElement).to.equal(field);
        expect(field.isConnected).to.equal(true);
        expect(field.value).to.equal('Wrong customer, ask');
        expect(body(view)!.textContent).to.include('It was not sent');
        expect(body(view)!.querySelector('[data-decide]')).to.equal(null);
        expect(said(view)).to.include('Approved by Ana');
      });

      it('moves focus from a button that is gone to the same request', async () => {
        const view = await mount();
        await opened(view);
        body(view)!.querySelector<HTMLElement>('[data-decide]')!.focus();
        decideElsewhere();
        await waitUntil(() => body(view)?.textContent?.includes('by Ana'));
        const row = root(view).querySelector(`[data-id="${id}"] .row`);
        await waitUntil(() => root(view).activeElement === row);
        // It leaves the list once the person is done with it.
        root(view)
          .querySelector<HTMLElement>('[data-id="approval:req-2"] .row')!
          .click();
        root(view)
          .querySelector<HTMLElement>('[data-id="approval:req-2"] .row')!
          .focus();
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
        await waitUntil(() => !root(view).querySelector(`[data-id="${id}"]`));
      });

      it('reads the rest of a sentence as text, not as keys', async () => {
        const view = await mount();
        await opened(view);
        const field = await typeReason(view, 'Wrong');
        const type = (key: string, target: EventTarget) => {
          const event = new KeyboardEvent('keydown', {
            key,
            bubbles: true,
            composed: true,
            cancelable: true,
          });
          target.dispatchEvent(event);
          return event;
        };
        type('x', field);
        field.blur();
        const row = root(view).querySelector<HTMLElement>(
          '[data-id="approval:req-2"] .row'
        )!;
        row.focus();
        field.remove();
        for (const key of 'ad jxkad') type(key, row);
        await view.updateComplete;
        expect(votes()).to.have.length(0);
        expect(root(view).activeElement).to.equal(row);
        expect(view['selected'].size).to.equal(0);
        expect(type(' ', row).defaultPrevented).to.equal(true);
        // Leaving a field with Tab ends the text at once.
        type('Tab', row);
        type('x', row);
        expect(view['selected'].size).to.equal(1);
      });

      it('keeps a typed reason while another request is open', async () => {
        const view = await mount();
        await opened(view);
        await typeReason(view, 'Wrong customer, ask first');
        const row = (which: string) =>
          root(view).querySelector<HTMLElement>(`[data-id="${which}"] .row`)!;
        row('approval:req-2').click();
        await waitUntil(() => !body(view));
        // The closed row does not send a reason nobody can see.
        const closed = root(view).querySelector<HTMLElement>(
          `[data-id="${id}"] .line inbox-decision`
        )!.shadowRoot!;
        expect(closed.textContent).not.to.include('Approve');
        row(id).click();
        await waitUntil(() => body(view)?.querySelector('textarea'));
        expect(body(view)!.querySelector('textarea')!.value).to.equal(
          'Wrong customer, ask first'
        );
      });
    });

    describe('with no row focused', () => {
      const key = async (
        view: InboxView,
        name: string,
        target: EventTarget = document.body
      ) => {
        target.dispatchEvent(
          new KeyboardEvent('keydown', {
            key: name,
            bubbles: true,
            composed: true,
          })
        );
        await view.updateComplete;
        await nextFrame();
      };
      const at = (view: InboxView) =>
        root(view).activeElement?.classList.contains('row')
          ? root(view).activeElement!.closest('article')!.dataset.id
          : undefined;
      const open = async () => {
        const view = await mount();
        await ready(view);
        (document.activeElement as HTMLElement | null)?.blur();
        return view;
      };

      it('ignores stray words and auto-focus, including when a row disappears', async () => {
        const view = await open();
        for (const word of ['banana', 'Dana said'])
          for (const letter of word) await key(view, letter);
        expect(votes()).to.have.length(0);
        await key(view, 'Escape');
        await key(view, 'j');
        expect(at(view)).to.equal('approval:req-1');
        view['removeCompleted']([approval(1)]);
        await view.updateComplete;
        expect(root(view).querySelector('[data-id="approval:req-1"]')).to.equal(
          null
        );
        for (const letter of 'ad') await press(view, 'approval:req-2', letter);
        expect(votes()).to.have.length(0);
        expect(root(view).querySelector('.body inbox-decision')).to.equal(null);
      });

      it('opens a request that needs reading on A and approves it on the next A', async () => {
        setUndoWindowForTest(5000);
        pages = () =>
          json({
            items: [
              approval(1, {
                evidence: { ...approval(1).evidence, high_risk: true },
              }),
            ],
            next_cursor: null,
          });
        const view = await open();
        await key(view, 'j');
        await key(view, 'a', root(view).activeElement!);
        await waitUntil(() => root(view).querySelector('.body inbox-decision'));
        const undo = () =>
          root(view)
            .querySelector('.body inbox-decision')!
            .shadowRoot!.querySelector<HTMLElement>('[data-undo]');
        // A quick second press is not an answer to what just opened.
        await key(view, 'a', root(view).activeElement!);
        expect(undo()).to.equal(null);
        await new Promise((resolve) => setTimeout(resolve, 700));
        await key(view, 'a', root(view).activeElement!);
        await waitUntil(undo);
        expect(votes()).to.have.length(0);
        undo()!.click();
        await waitUntil(() => !undo());
        expect(votes()).to.have.length(0);
      });

      it('J takes the request that got the focus after a decision', async () => {
        const view = await open();
        await key(view, 'j');
        expect(at(view)).to.equal('approval:req-1');
        await view['focusAfter']('approval:req-1');
        expect(at(view)).to.equal('approval:req-2');
        await key(view, 'a', root(view).activeElement!);
        expect(votes()).to.have.length(0);
        await key(view, 'j', root(view).activeElement!);
        expect(at(view)).to.equal('approval:req-2');
        // Once taken, J moves on again.
        await key(view, 'j', root(view).activeElement!);
        expect(at(view)).not.to.equal('approval:req-2');
      });

      it('ignores a held key and modifiers, and offers Undo on a deliberate approval', async () => {
        setUndoWindowForTest(5000);
        pages = () =>
          json({
            items: [
              approval(1, {
                evidence: {
                  ...approval(1).evidence,
                  arguments: { region: 'West' },
                },
              }),
            ],
            next_cursor: null,
          });
        const view = await open();
        await key(view, 'j');
        const row = root(view).activeElement!;
        for (const options of [
          { repeat: true },
          { shiftKey: true },
          { metaKey: true },
          { ctrlKey: true },
          { altKey: true },
        ])
          row.dispatchEvent(
            new KeyboardEvent('keydown', {
              key: 'a',
              bubbles: true,
              composed: true,
              ...options,
            })
          );
        const undo = () =>
          root(view)
            .querySelector('inbox-decision')!
            .shadowRoot!.querySelector<HTMLElement>('[data-undo]');
        await nextFrame();
        expect(undo()).to.equal(null);
        await key(view, 'a', row);
        await waitUntil(undo);
        undo()!.click();
        await waitUntil(() => !undo());
        expect(votes()).to.have.length(0);
      });

      it('opens a focused reason on D and Enter sends an optional blank denial', async () => {
        const view = await open();
        await key(view, 'j');
        await key(view, 'd', root(view).activeElement!);
        const decision = root(view).querySelector(
          '.body inbox-decision'
        )!.shadowRoot!;
        await waitUntil(() => decision.activeElement?.id === 'reason');
        await key(view, 'Enter', decision.activeElement!);
        await waitUntil(() => votes().length === 1);
        expect(votes()[0].pathname).to.include('/req-1/decline');
      });

      it('J and K start at the first row', async () => {
        const view = await open();
        await key(view, 'j');
        expect(at(view)).to.equal('approval:req-1');
        await key(view, 'j', root(view).activeElement!);
        expect(at(view)).to.equal('approval:req-2');
        // Focus is lost, not the place in the list.
        (root(view).activeElement as HTMLElement).blur();
        await key(view, 'k');
        expect(at(view)).to.equal('approval:req-1');
      });

      it('has a switch that turns the letters off and is remembered', async () => {
        const view = await open();
        const toggle = () =>
          root(view).querySelector<SlSwitch>('.group sl-switch')!;
        expect(toggle().checked).to.equal(true);
        const hint = root(view).querySelector('.group')!.textContent;
        expect(hint).to.include('J and K move · X select');
        expect(hint).to.include('Enter to press it');
        toggle().click();
        await view.updateComplete;
        expect(root(view).querySelector('.group')!.textContent).not.to.include(
          'J and K move'
        );
        for (const name of ['j', 'a', 'd', 'x']) await key(view, name);
        expect(at(view)).to.equal(undefined);
        expect(
          document.querySelector('confirm-dialog sl-dialog[open]')
        ).to.equal(null);
        // The arrows are no letters: they still move from a focused row.
        const row = root(view).querySelector<HTMLElement>(
          '[data-id="approval:req-1"] .row'
        )!;
        row.focus();
        await key(view, 'ArrowDown', row);
        expect(at(view)).to.equal('approval:req-2');

        view.remove();
        const again = await open();
        const saved = root(again).querySelector<SlSwitch>('.group sl-switch')!;
        expect(saved.checked).to.equal(false);
        await key(again, 'j');
        expect(at(again)).to.equal(undefined);
        saved.click();
        await again.updateComplete;
        await key(again, 'j');
        expect(at(again)).to.equal('approval:req-1');
      });

      it('goes on to the title of the next row after a decision', async () => {
        const view = await open();
        root(view)
          .querySelector<HTMLElement>('[data-id="approval:req-1"] .row')!
          .click();
        await view.updateComplete;
        await nextFrame();
        const deny = Array.from(
          root(view)
            .querySelector('[data-id="approval:req-1"] .body inbox-decision')!
            .shadowRoot!.querySelectorAll<HTMLElement>('sl-button')
        ).find((button) => button.textContent!.trim() === 'Deny')!;
        deny.focus();
        deny.click();
        await waitUntil(() => votes().length === 1);
        expect(votes()[0].pathname).to.include('req-1/decline');
        await waitUntil(() => at(view) === 'approval:req-2');
      });

      it('stays quiet while typing, in a menu and with a dialog open', async () => {
        const view = await open();
        const box = document.createElement('div');
        box.innerHTML = '<input /><sl-menu><i></i></sl-menu>';
        document.body.append(box);
        try {
          for (const target of box.querySelectorAll('input, i'))
            for (const name of ['j', 'a', 'd', 'x'])
              await key(view, name, target);
          document.documentElement.classList.add('sl-scroll-lock');
          for (const name of ['j', 'a', 'd', 'x']) await key(view, name);
        } finally {
          document.documentElement.classList.remove('sl-scroll-lock');
          box.remove();
        }
        expect(at(view)).to.equal(undefined);
        expect(votes().length).to.equal(0);
        expect(
          document.querySelector('confirm-dialog sl-dialog[open]')
        ).to.equal(null);
      });
    });

    it('ignores A and D where the person may not decide, and with modifiers', async () => {
      pages = () =>
        json({
          items: [
            approval(1, { eligible: false }),
            approval(2, {
              evidence: { ...approval(2).evidence, own: true },
            }),
            failure,
            approval(3),
          ],
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      for (const id of ['approval:req-1', 'approval:req-2', failure.id])
        for (const key of ['a', 'a', 'd']) await press(view, id, key);
      const row = root(view).querySelector<HTMLElement>(
        '[data-id="approval:req-3"] .row'
      )!;
      row.focus();
      row.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'a', metaKey: true, bubbles: true })
      );
      await nextFrame();
      expect(votes().length).to.equal(0);
    });
  });

  it('offers All time for decided items only, and never by default', async () => {
    const waiting = await mount('/console/inbox', '?range=all');
    await ready(waiting);
    const options = (view: InboxView) =>
      [...root(view).querySelectorAll('sl-option')].map((o) =>
        o.textContent!.trim()
      );
    expect(options(waiting)).not.to.include('All time');
    expect(inboxFilters('/console/inbox', '?range=all').range).to.equal('30d');
    expect(inboxFilters('/console/inbox', '?state=decided').range).to.equal(
      '30d'
    );
    requests.length = 0;
    const decided = await mount('/console/inbox', '?state=decided&range=all');
    await ready(decided);
    expect(options(decided)).to.include('All time');
    expect(
      requests.some(
        (url) =>
          url.pathname.endsWith('/console/inbox') &&
          url.searchParams.get('range') === 'all'
      )
    ).to.equal(true);
  });

  it('counts requests apart from notices and leads with the request (#3355)', async () => {
    counts = {
      waiting: 91,
      decisions: 1,
      decided: 0,
      mine: 0,
      by_kind: { approvals: 1, discoveries: 90 },
    };
    const notice = (n: number): InboxRow => ({
      ...failure,
      id: `discovery:${n}`,
      kind: 'discoveries',
      title: 'A plugin changed outside its pin',
    });
    pages = () =>
      json({
        items: [
          approval(1, {
            evidence: {
              ...approval(1).evidence,
              requester: 'Jane Doe',
              rule_name: 'Large refunds',
              why: 'amount exceeds 100',
            },
          }),
          ...Array.from({ length: 20 }, (_, n) => notice(n)),
        ],
        next_cursor: null,
      });
    const view = await mount();
    await opened(view);
    await waitUntil(() =>
      root(view).querySelector('.state')!.textContent!.includes('decision')
    );
    expect(root(view).querySelector('.state')!.textContent!.trim()).to.equal(
      '1 request needs your decision. 90 new or changed extensions to review.'
    );
    const first = root(view).querySelector('article')!;
    expect(first.dataset.id).to.equal('approval:req-1');
    expect(first.querySelector('.detail')!.textContent).to.equal(
      'Jane Doe via Example agent · stripe_create_refund · amount: 24000 · customer: cus_example · Held by Large refunds · 5 min left'
    );
    const body = first.querySelector('.body inbox-decision')!;
    expect(body.shadowRoot!.textContent).to.contain('amount exceeds 100');
    expect(body.shadowRoot!.textContent).not.to.contain('cus_example');
    expect(first.querySelector('.row')!.getAttribute('aria-expanded')).to.equal(
      'true'
    );
  });

  it('lists extensions below every other request, whatever is open', async () => {
    counts = {
      waiting: 92,
      decisions: 1,
      decided: 0,
      mine: 0,
      by_kind: { approvals: 1, limits: 1, discoveries: 90 },
    };
    const limit = {
      ...failure,
      id: 'limit:one',
      kind: 'limits',
      title: 'The weekly Example agent budget reached its warning',
    } as InboxRow;
    const found = Array.from({ length: 48 }, (_, n) => ({
      ...failure,
      id: `discovery:${n}`,
      kind: 'discoveries',
      title: 'Claude Code loaded a new plugin',
      evidence: { agent_kind: 'claude_code', extension_kind: 'plugin' },
    })) as InboxRow[];
    pages = () =>
      json({ items: [approval(1), limit, ...found], next_cursor: 'next' });
    const view = await mount();
    await ready(view);
    const ids = () =>
      [...root(view).querySelectorAll<HTMLElement>('.list > *')]
        .filter((el) => el.localName === 'article' || el.ariaHidden)
        .map((el) => el.dataset.id ?? 'below');
    const before = ids();
    expect(before.slice(0, 3)).to.deep.equal([
      'approval:req-1',
      'limit:one',
      'discovery:0',
    ]);
    expect(before).to.have.length(50);
    // Opening and closing a row changes nothing about which rows are listed.
    const row = root(view).querySelector<HTMLElement>(
      '[data-id="discovery:0"] .row'
    )!;
    row.click();
    await view.updateComplete;
    expect(ids()).to.have.length(50);
    row.click();
    await view.updateComplete;
    expect(ids()).to.deep.equal(before);
    expect(root(view).textContent).to.contain('Skills and extensions');
  });

  it('reads only what is routed to me by name (#3355)', async () => {
    counts = { ...counts, routed_to_me: 1 };
    const view = await mount('/console/inbox', '?routed=me');
    await ready(view);
    for (const endpoint of ['/console/inbox']) {
      const params = requests.find((u) =>
        u.pathname.endsWith(endpoint)
      )!.searchParams;
      expect(params.get('routed')).to.equal('me');
    }
    await waitUntil(() =>
      root(view).querySelector('.state')!.textContent!.includes('routed')
    );
    expect(root(view).querySelector('.state')!.textContent!.trim()).to.equal(
      '1 routed to you by name.'
    );
    const current = root(view).querySelector(
      'nav.tabs a[aria-current="page"]'
    )!;
    expect(current.textContent!.trim()).to.equal('Routed to me (1)');
    expect(inboxFilters('/console/inbox', '?routed=me&state=decided').routed).to
      .be.undefined;
    expect(inboxHref({ state: 'waiting', routed: true })).to.equal(
      '/console/inbox?routed=me'
    );
  });

  describe('requests that other people decide', () => {
    const theirs = () => {
      const row = approval(1);
      return {
        ...row,
        eligible: false,
        evidence: {
          ...(row as { evidence: object }).evidence,
          can_approve: false,
          for_others: true,
          workflow: 'Finance review',
        },
      };
    };
    const text = (el: Element | null) =>
      el!.textContent!.replace(/\s+/g, ' ').trim();

    beforeEach(() => {
      counts = {
        waiting: 0,
        decisions: 0,
        decided: 0,
        mine: 0,
        by_kind: {},
        for_others: 599,
      };
      pages = (url) =>
        json({
          items: url.searchParams.get('routed') === 'others' ? [theirs()] : [],
          next_cursor: null,
        });
    });

    for (const path of ['/console/inbox', '/console/inbox/approvals'])
      it(
        'says how many wait for others and opens that list at ' + path,
        async () => {
          const view = await mount(path);
          await waitUntil(() => root(view).querySelector('[data-others]'));
          const link =
            root(view).querySelector<HTMLAnchorElement>('[data-others]')!;
          expect(text(link)).to.equal('599 requests wait for others');
          expect(link.getAttribute('href')).to.equal(
            '/console/inbox?routed=others'
          );
          link.click();
          await waitUntil(() => root(view).querySelector('article'));
          expect(text(root(view).querySelector('.state'))).to.contain(
            '599 requests wait for other people.'
          );
          expect(
            root(view).querySelector(
              'article sl-button, article inbox-decision'
            )
          ).not.to.exist;
          // Nothing here offers a decision: not the row, its body or a selection.
          root(view).querySelector<HTMLElement>('article .row')!.click();
          await waitUntil(() =>
            root(view).querySelector('article inbox-decision')
          );
          const body = root(view).querySelector<InboxDecision>(
            'article inbox-decision'
          )!;
          await body.updateComplete;
          expect(text(body.shadowRoot!.querySelector('.consequence'))).to.equal(
            'Finance review decides it.'
          );
          expect(body.shadowRoot!.querySelector('sl-button')).not.to.exist;
          expect(root(view).querySelector('[data-select-several]')).not.to
            .exist;
          // Requests stays the place, and leads back.
          const tab = root(view).querySelector<HTMLAnchorElement>(
            'nav.tabs a[aria-current="page"]'
          )!;
          expect(tab.textContent).to.contain('Requests');
          tab.click();
          await waitUntil(() => root(view).querySelector('.empty'));
          expect(location.search).not.to.contain('others');
        }
      );

    it('offers the same list under Decided', async () => {
      const view = await mount('/console/inbox', '?state=decided');
      await waitUntil(() => root(view).querySelector('[data-others]'));
      const link = root(view).querySelector('[data-others]')!;
      expect(text(link)).to.equal('599 decided by others');
      expect(link.getAttribute('href')).to.equal(
        '/console/inbox?state=decided&routed=others'
      );
    });

    it('says nothing about others when the server counts none', async () => {
      counts = { ...counts, for_others: 0 };
      const view = await mount();
      await ready(view);
      await waitUntil(() =>
        text(root(view).querySelector('.state')).includes('Nothing')
      );
      expect(root(view).querySelector('[data-others]')).not.to.exist;
    });
  });

  for (const path of ['/console/approvals', '/console/inbox/approvals']) {
    it(
      'opens the Decided tab for the old history link at ' + path,
      async () => {
        const view = await mount(path, '?status=decided&tool=export&q=review');
        await ready(view);
        for (const endpoint of ['/console/inbox', '/console/inbox/count']) {
          const params = requests.find((u) =>
            u.pathname.endsWith(endpoint)
          )!.searchParams;
          expect(params.get('kind')).to.equal('approvals');
          expect(params.get('state')).to.equal('decided');
          expect(params.has('status')).to.be.false;
          expect(params.get('tool')).to.equal('export');
          expect(params.get('q')).to.equal('review');
        }
      }
    );
  }

  it('keeps explicit Waiting and treats all as a tool sentinel only on the legacy page', () => {
    expect(
      inboxFilters('/console/approvals', '?state=waiting&status=decided').state
    ).to.equal('waiting');
    expect(
      inboxFilters('/console/approvals', '?status=decided&tool=all').tool
    ).to.equal(undefined);
    expect(
      inboxFilters('/console/inbox/approvals', '?status=decided&tool=all').tool
    ).to.equal('all');
  });

  it('keeps Decided status and full tool choices in the URL, page and count', async () => {
    counts = { ...counts, decided: 1, tools: ['publish', 'export'] };
    const search = '?state=decided&status=declined&tool=export';
    const view = await mount('/console/inbox/approvals', search);
    await ready(view);
    expect(document.title).to.match(/^Inbox/);
    const tool = root(view).querySelector(
      'sl-select[aria-label="Tool"]'
    ) as HTMLElementTagNameMap['sl-select'];
    await waitUntil(() => tool?.querySelectorAll('sl-option').length === 3);
    expect(tool.value).to.equal('export');
    expect(
      root(view).querySelector<HTMLElementTagNameMap['sl-select']>(
        '[aria-label="Status"]'
      )!.value
    ).to.equal('declined');
    for (const path of ['/console/inbox', '/console/inbox/count']) {
      const params = requests.find((u) =>
        u.pathname.endsWith(path)
      )!.searchParams;
      expect(params.get('status')).to.equal('declined');
      expect(params.get('tool')).to.equal('export');
      expect(params.get('kind')).to.equal('approvals');
    }
    const next = root(view).querySelector<HTMLAnchorElement>('nav a')!;
    expect(next.href).not.to.contain('status=');
    expect(
      inboxHref(inboxFilters('/console/inbox/approvals', search))
    ).to.equal('/console/inbox/approvals' + search);
  });

  it('shows an incomplete agent with a quoted repair command and scoped actions', async () => {
    pages = () =>
      json({
        items: [
          {
            ...failure,
            id: 'agent:one',
            title: "Build's worker",
            detail: 'Setup incomplete',
            evidence: {
              source: 'agent',
              agent_id: 'one',
              agent_kind: 'codex',
              onboarding_state: 'incomplete',
              can_manage: true,
            },
          },
        ],
        next_cursor: null,
      });
    const view = await mount();
    await opened(view);
    const notice = root(view).querySelector('inbox-notice')!;
    await notice.updateComplete;
    const body = notice.shadowRoot!;
    expect(body.textContent).to.include(
      "preloop agents onboard 'Build'\\''s worker'"
    );
    expect(body.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/agents/one'
    );
    expect(body.textContent).to.contain('Copy command');
    expect(body.textContent).to.contain('Remove agent');
    expect(body.textContent).to.contain('Remind me in 7 days');
  });

  it('counts an own proposal found by prefix and keeps it out of Routed to me', async () => {
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      cache,
      permissions: ['view_approvals', 'manage_policies'],
    });
    counts = { waiting: 0, decided: 0, by_kind: {} };
    pages = () => json({ items: [], next_cursor: null });
    fetchStub.withArgs(sinon.match(/policies\/proposals/)).callsFake(async () =>
      json([
        {
          id: 'abcdef01',
          kind: 'policy_change',
          own_proposal: true,
          can_withdraw: true,
          status: 'pending',
          summary: { changed: 1, added: 0, removed: 0, loosens: false },
          proposer: {},
          expires_at: new Date(Date.now() + 3600000).toISOString(),
          checks: { schema: 'passed', examples: [], warnings: [] },
          simulation: { days: 7, compared: 1, changed: 1, sampled: 1 },
          diff: { changes: [] },
        },
      ])
    );
    try {
      const view = await mount('/console/inbox/approvals', '?q=abcdef');
      await waitUntil(() => root(view).textContent!.includes('1 of 1'));
      expect(root(view).textContent).to.include('1 matching item.');
      expect(root(view).textContent).not.to.include('No matching items');
      const routed = await mount('/console/inbox', '?routed=me');
      await waitUntil(() => routed['counts'] !== undefined);
      expect(root(routed).querySelector('policy-proposals')).not.to.exist;
    } finally {
      cache.dispose();
      setConsoleSession(null);
    }
  });

  it('keeps rule reviews separate from approval counts and selection', async () => {
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      cache,
      permissions: ['view_approvals', 'manage_policies'],
    });
    try {
      const view = await mount('/console/inbox/approvals');
      await ready(view);
      expect(
        root(view).querySelector(
          'nav.tabs a[href="/console/inbox/approval-routes"]'
        )
      ).to.exist;
      const proposals = () => root(view).querySelector('policy-proposals');
      expect(proposals()).to.exist;
      expect(
        requests.filter((u) => u.pathname.endsWith('/policies/proposals'))
      ).to.have.length(1);
      expect(view['counts']?.waiting).to.equal(3);
      const history = await mount('/console/inbox', '?state=decided');
      await ready(history);
      expect(root(history).querySelector('policy-proposals')).to.equal(null);
      cache.dispose();
      await view.updateComplete;
      expect(proposals()).to.equal(null);
    } finally {
      setConsoleSession(null);
    }
  });

  it('never publishes a search or Decided count over the current scoped badge', async () => {
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, cache, permissions: null });
    try {
      const first = await mount();
      await ready(first);
      await waitUntil(() => inboxBadge(cache)?.waiting === 3);
      counts = { ...counts, waiting: 1 };
      const next = await mount(
        '/console/inbox',
        '?state=decided&q=publish&status=approved'
      );
      await waitUntil(() => next['counts']?.waiting === 1);
      expect(inboxBadge(cache)?.waiting).to.equal(3);
      counts = { ...counts, scope: 'elsewhere', waiting: 9 };
      await mount('/console/inbox', '?q=other');
      await waitUntil(() => cache.disposed);
      expect(inboxBadge(cache)).to.equal(undefined);
    } finally {
      setConsoleSession(null);
    }
  });

  for (const width of [390, 1280]) {
    it(
      'keeps Decided visible and Problems stationary at ' + width,
      async () => {
        await setViewport({ width, height: 844 });
        try {
          const view = await mount();
          await ready(view);
          const tabs = root(view).querySelectorAll('nav.tabs a');
          expect(tabs[0].parentElement!.offsetHeight).to.equal(
            width === 390 ? 45 : 36
          );
          const left = tabs[2].getBoundingClientRect().left;
          expect(tabs[3].getBoundingClientRect().right).to.be.at.most(width);
          view['counts'] = undefined;
          await view.updateComplete;
          expect(tabs[2].getBoundingClientRect().left).to.be.closeTo(left, 1);
        } finally {
          await setViewport({ width: 1280, height: 800 });
        }
      }
    );
  }

  it('orders the tabs Requests, Problems, Decided and keeps filters in the URL', async () => {
    const view = await mount(
      '/console/inbox',
      '?kind=failures&range=7d&q=refund'
    );
    await ready(view);
    const tabs = Array.from(root(view).querySelectorAll('nav.tabs a'));
    expect(tabs.map((a) => a.textContent!.trim())).to.deep.equal([
      'Requests (2)',
      'Routed to me',
      'Problems (1)',
      'Decided',
      'Approval routes',
    ]);
    expect(tabs[4].getAttribute('href')).to.equal(
      '/console/inbox/approval-routes'
    );
    expect(tabs[1].getAttribute('href')).to.equal(
      '/console/inbox?q=refund&range=7d&routed=me'
    );
    expect(tabs[3].getAttribute('href')).to.equal(
      '/console/inbox?state=decided&kind=failures&q=refund&range=7d'
    );
    const read = requests.find((u) => u.pathname.endsWith('/console/inbox'))!;
    expect(read.searchParams.get('kind')).to.equal('failures');
    expect(read.searchParams.get('range')).to.equal('7d');
    expect(read.searchParams.get('q')).to.equal('refund');
    expect(read.searchParams.get('limit')).to.equal('50');
  });

  it('finds the place of an old address', () => {
    const place = (search: string, path = '/console/inbox') =>
      inboxFilters(path, search).group;
    expect(place('')).to.equal('requests');
    expect(place('?tab=problems')).to.equal('problems');
    expect(place('?kind=failures')).to.equal('problems');
    expect(place('?kind=limits&range=7d')).to.equal('problems');
    expect(place('?kind=questions')).to.equal('requests');
    expect(place('?kind=discoveries')).to.equal('requests');
    expect(place('?item=approval%3Areq-1')).to.equal('requests');
    expect(place('?item=failure%3Aone')).to.equal('problems');
    expect(place('?q=price%3Aexample')).to.equal('problems');
    expect(place('', '/console/inbox/approvals')).to.equal('requests');
    expect(place('?state=decided')).to.equal(undefined);
    expect(
      inboxHref(inboxFilters('/console/inbox', '?kind=failures'))
    ).to.equal('/console/inbox?kind=failures');
  });

  it('does not say that nothing waits while a discovery or a handed step does', async () => {
    counts = {
      waiting: 3,
      decisions: 0,
      decided: 0,
      mine: 0,
      by_kind: { discoveries: 1, steps: 1, failures: 1 },
    };
    pages = () => json({ items: [], next_cursor: null });
    const view = await mount();
    await waitUntil(() =>
      root(view).querySelector('.state')?.textContent?.includes('extension')
    );
    expect(root(view).querySelector('.state')!.textContent!.trim()).to.equal(
      '1 plan step was handed to you. 1 new or changed extension to review.'
    );
    const tabs = root(view).querySelector('nav.page-tabs')!.textContent!;
    expect(tabs).to.contain('Requests (1)');
    expect(tabs).to.contain('Problems (1)');
  });

  it('opens on requests, says calmly that there are none and names the problems', async () => {
    counts = {
      waiting: 4,
      decisions: 0,
      decided: 0,
      mine: 0,
      by_kind: { failures: 3, limits: 1 },
    };
    pages = (url) =>
      json({
        items: url.searchParams.get('group') === 'problems' ? [failure] : [],
        next_cursor: null,
      });
    const view = await mount();
    await waitUntil(() => root(view).querySelector('[data-elsewhere]'));
    expect(root(view).querySelector('.state')!.textContent!.trim()).to.equal(
      'Nothing needs your decision.'
    );
    const link = root(view).querySelector<HTMLElement>('[data-elsewhere]')!;
    expect(link.textContent!.trim()).to.equal('See 4 problems');
    link.click();
    await waitUntil(() => root(view).querySelector('article'));
    expect(location.search).to.equal('?tab=problems');
    expect(
      root(view)
        .querySelector('nav.tabs a[aria-current="page"]')!
        .textContent!.trim()
    ).to.equal('Problems (4)');
  });

  it('counts new decisions instead of moving the history that is being read', async () => {
    const past = (n: number) => ({
      ...approval(n),
      state: 'decided' as const,
      eligible: false,
      decided_at: new Date().toISOString(),
    });
    let rows = [past(1), past(2)];
    pages = () => json({ items: rows, next_cursor: null });
    const view = await mount('/console/inbox', '?state=decided');
    await ready(view);
    const ids = () =>
      [...root(view).querySelectorAll<HTMLElement>('article')].map(
        (el) => el.dataset.id
      );
    expect(ids()).to.deep.equal(['approval:req-1', 'approval:req-2']);
    rows = [past(3), ...rows];
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    await waitUntil(
      () =>
        root(view).querySelector('.state')!.textContent!.includes('1 newer'),
      'not counted',
      { timeout: 5000 }
    );
    expect(ids()).to.deep.equal(['approval:req-1', 'approval:req-2']);
    root(view).querySelector<HTMLElement>('.state button')!.click();
    await waitUntil(() => ids().length === 3);
    expect(ids()[0]).to.equal('approval:req-3');
  });

  it('says on a decided row and on the kept line when the call has run', async () => {
    const live = (extra: Record<string, unknown>) =>
      (unifiedWebSocketManager.subscribe as sinon.SinonStub)
        .getCalls()
        .filter((call) => call.args[0] === 'approvals')
        .forEach((call) =>
          call.args[1]({
            type: 'approval_updated',
            approval_request_id: 'req-1',
            status: 'approved',
            awaiting_poll: false,
            ...extra,
          })
        );
    const base = approval(1);
    const past = {
      ...base,
      state: 'decided' as const,
      eligible: false,
      decided_at: new Date().toISOString(),
      evidence: { ...base.evidence, status: 'approved', awaiting_poll: true },
    };
    pages = () => json({ items: [past], next_cursor: null });
    const view = await mount('/console/inbox', '?state=decided');
    await ready(view);
    const said = () => root(view).querySelector('article')!.textContent!;
    expect(said()).to.contain('Approved, not run yet');
    expect(said()).to.contain('Runs when the agent asks again');
    live({ call_state: 'running' });
    await waitUntil(() => !said().includes('not run yet'));
    expect(said()).not.to.contain('asks again');

    view['decided'] = [
      {
        id: 'approval:req-9',
        text: 'Approved a. The call has not run yet: it runs when the agent asks again.',
        after: null,
      },
    ];
    live({ approval_request_id: 'req-9', call_state: 'failed' });
    expect(view['decided'][0].text).to.equal(
      'Approved a. The call was let through and failed.'
    );
  });

  const news = (id: string, extra: Record<string, unknown>) =>
    (unifiedWebSocketManager.subscribe as sinon.SinonStub)
      .getCalls()
      .filter((call) => call.args[0] === 'approvals')
      .forEach((call) =>
        call.args[1]({
          type: 'approval_updated',
          approval_request_id: id,
          tool_name: 'stripe_create_refund',
          status: 'approved',
          awaiting_poll: false,
          ...extra,
        })
      );
  const voted = (n: number, evidence: Record<string, unknown> = {}) => {
    const base = approval(n);
    return {
      ...base,
      state: 'decided' as const,
      eligible: false,
      decided_at: new Date().toISOString(),
      evidence: {
        ...base.evidence,
        status: 'pending',
        my_vote: true,
        ...evidence,
      },
    };
  };
  const listed = (view: InboxView) =>
    [...root(view).querySelectorAll<HTMLElement>('article')].map(
      (el) => el.dataset.id
    );

  it('gives a Decided row the later decision where it stands', async () => {
    let first = [voted(1), voted(2), voted(3)];
    let second = [voted(4), voted(5)];
    pages = (url) =>
      new URL(url, location.origin).searchParams.get('cursor')
        ? json({ items: second, next_cursor: null })
        : json({ items: first, next_cursor: 'older' });
    const view = await mount('/console/inbox', '?state=decided');
    await ready(view);
    await view['pager']!.loadMore();
    await waitUntil(() => listed(view).length === 5);
    const before = listed(view);
    const row = (n: number) =>
      root(view).querySelector<HTMLElement>(
        `article[data-id="approval:req-${n}"]`
      )!;
    row(4).querySelector<HTMLElement>('.row')!.click();
    await waitUntil(() => row(4).querySelector('inbox-decision'));
    const opened = row(4).querySelector('inbox-decision')!;
    const inside = () => opened.shadowRoot!.textContent!;
    await waitUntil(() => inside().includes('Waiting on others'));
    expect(row(2).textContent).to.contain('Waiting on others');

    // Others voted: the server now lists both rows first, under a new one.
    const settled = (n: number, status: string) =>
      voted(n, { status, votes: [{ approved: true, mine: true }] });
    first = [voted(9), settled(4, 'approved'), settled(2, 'declined')];
    second = [voted(1), voted(3), voted(5)];
    // Skip the gap kept between two passive reads.
    view['activity'].reset();
    news('req-4', { type: 'approval_approved' });
    await waitUntil(
      () => row(4).textContent!.includes('Approved by you'),
      'the later decision did not arrive',
      { timeout: 5000 }
    );
    expect(row(4).textContent).not.to.contain('Waiting on others');
    expect(row(2).textContent).not.to.contain('Waiting on others');
    expect(row(1).textContent).to.contain('Waiting on others');
    await waitUntil(() => !inside().includes('Waiting on others'));
    expect(row(4).querySelector('inbox-decision')).to.equal(opened);
    expect(listed(view)).to.deep.equal(before);
    expect(root(view).querySelector('.state')!.textContent).to.contain(
      '1 newer decision.'
    );
  });

  it('says in place that an approved call did not run', async () => {
    pages = () =>
      json({ items: [voted(1, { status: 'approved' })], next_cursor: null });
    const view = await mount('/console/inbox', '?state=decided');
    await ready(view);
    const said = () => root(view).querySelector('article')!.textContent!;
    expect(said()).not.to.contain('did not run');
    view['decided'] = [
      { id: 'approval:req-9', text: 'Approved a refund.', after: null },
    ];
    const gone = {
      rule_context: { caller_stopped_at: '2026-01-01T10:00:00Z' },
    };
    pages = () => new Promise<Response>(() => undefined);
    news('req-1', gone);
    news('req-9', gone);
    await waitUntil(() => said().includes('Approved, did not run'));
    expect(said()).to.contain('The agent had stopped waiting');
    expect(view['decided'][0].text).to.equal(
      'Approved a refund, did not run. The agent had stopped waiting.'
    );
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
              can_edit_model: true,
              requests: 4,
            },
          }),
        ],
        next_cursor: null,
      });
    const view = await mount();
    await opened(view);
    const notice = root(view).querySelector('inbox-notice')!;
    await notice.updateComplete;
    const actions = notice.shadowRoot!.querySelector('.actions')!;
    expect(actions.querySelector('sl-button')!.textContent!.trim()).to.equal(
      'Set price'
    );
    expect(!!actions.querySelector('sl-dropdown')).to.equal(false);
  });

  it('opens a linked server finding once, outside the queue count, and clears on scope loss', async () => {
    const cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions: ['view_mcp_findings'],
      cache,
    });
    history.replaceState(null, '', '/console/attention#item-mcp%3Afinding-1');
    try {
      fetchStub.callsFake(async (input) => {
        const url = new URL(String(input), location.origin);
        requests.push(url);
        if (url.pathname.endsWith('/features'))
          return json({ features: { mcp_findings: true } });
        if (url.pathname.endsWith('/mcp-findings'))
          return json({
            items: [
              {
                id: 'finding-1',
                server_id: 'server-1',
                state: 'open',
                limitation: 'Configuration only',
              },
            ],
          });
        if (url.pathname.endsWith('/console/inbox/count')) return json(counts);
        if (url.pathname.endsWith('/console/inbox')) return pages(url);
        return json({ items: [] });
      });
      const view = await mount('/console/attention');
      await ready(view);
      const finding = () =>
        root(view).querySelector(
          'section[aria-label="Server finding"] inbox-notice'
        );
      await waitUntil(finding);
      expect(finding()!.shadowRoot!.textContent).to.contain('server-1');
      expect(finding()!.shadowRoot!.querySelector('sl-button')).to.equal(null);
      expect(root(view).querySelector('.state')!.textContent).to.contain(
        '1 problem'
      );
      expect(
        root(view).querySelector('a[href="/console/inbox/approvals"]')
      ).to.equal(null);
      expect(
        requests.filter((u) => u.pathname.endsWith('/mcp-findings'))
      ).to.have.length(1);
      cache.dispose();
      await view.updateComplete;
      expect(finding()).to.equal(null);
    } finally {
      history.replaceState(null, '', '/');
      setConsoleSession(null);
    }
  });

  it('does not present a partial total as an empty Inbox', async () => {
    counts = { ...counts, waiting: 0, partial: true, by_kind: {} };
    pages = () => json({ items: [], next_cursor: null });
    const view = await mount();
    await ready(view);
    await waitUntil(() =>
      root(view).textContent!.includes('count is incomplete')
    );
    expect(root(view).textContent).not.to.contain('Nothing is waiting');
  });

  it('labels capped matches without deriving totals from the visible page', async () => {
    counts = {
      ...counts,
      waiting: 500,
      partial: true,
      by_kind: { failures: 500 },
    };
    pages = () => json({ items: [failure], next_cursor: null });
    const view = await mount('/console/inbox', '?kind=failures');
    await ready(view);
    expect(root(view).querySelector('.state')!.textContent).to.include(
      'At least 500'
    );
    expect(root(view).querySelector('.count')!.textContent).to.include(
      '1 of at least 500'
    );
    expect(
      requests.filter((url) => url.pathname.endsWith('/inbox/count'))
    ).to.have.length(1);
  });

  for (const width of [390, 1440]) {
    it(`keeps the approvals link and tabs still through both reads at ${width}px`, async () => {
      await setViewport({ width, height: 844 });
      let finishCount!: (value: Response) => void;
      let finishPage!: (value: Response) => void;
      const count = new Promise<Response>((resolve) => (finishCount = resolve));
      const page = new Promise<Response>((resolve) => (finishPage = resolve));
      fetchStub.withArgs(sinon.match(/inbox\/count$/)).returns(count);
      pages = () => page;
      const view = await mount();
      const approvals = () => root(view).querySelector('header a');
      await waitUntil(approvals);
      const positions = () => {
        const link = approvals() as HTMLElement;
        return [
          link.offsetLeft,
          link.offsetTop,
          root(view).querySelector<HTMLElement>('nav.tabs')!.offsetTop,
        ];
      };
      const before = positions();
      finishCount(json({ ...counts, waiting: 2751 }));
      await waitUntil(() =>
        root(view).querySelector('.state')!.textContent!.includes('waiting')
      );
      expect(positions()).to.deep.equal(before);
      finishPage(json({ items: [approval(1)], next_cursor: null }));
      await ready(view);
      await nextFrame();
      expect(positions()).to.deep.equal(before);
    });
  }

  it('offers the full approvals list even with nothing waiting', async () => {
    counts = { waiting: 0, decided: 0, mine: 0, by_kind: {} };
    pages = () => json({ items: [], next_cursor: null });
    const view = await mount();
    await ready(view);
    expect(
      root(view)
        .querySelector('a[href="/console/inbox/approvals"]')
        ?.textContent?.trim()
    ).to.equal('All approvals');
  });

  it('selects the approvals alias from More without losing Decided filters', async () => {
    await setViewport({ width: 390, height: 844 });
    const old = location.href;
    try {
      const view = await mount(
        '/console/inbox',
        '?state=decided&status=declined'
      );
      await ready(view);
      const menu = root(view).querySelector('header sl-menu')!;
      expect(menu).to.exist;
      menu.dispatchEvent(
        new CustomEvent('sl-select', {
          detail: { item: menu.querySelector('sl-menu-item') },
        })
      );
      await view.updateComplete;
      expect(location.pathname + location.search).to.equal(
        '/console/inbox/approvals?state=decided&status=declined'
      );
      expect(
        inboxFilters('/console/approvals', '?status=denied').status
      ).to.equal('declined');
      expect(
        inboxFilters('/console/approvals', '?status=unknown').state
      ).to.equal('waiting');
    } finally {
      history.replaceState(null, '', old);
      await setViewport({ width: 1280, height: 800 });
    }
  });

  it('returns to the same decision on a warm mount and rejects a different scope', async () => {
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, cache, permissions: null });
    const old = history.state;
    const original = location.href;
    try {
      const first = await mount('/console/inbox', '?q=refund');
      await ready(first);
      root(first).querySelectorAll<HTMLButtonElement>('.row')[1].click();
      await first.updateComplete;
      const decision = root(first).querySelector('.body inbox-decision')!;
      await decision.updateComplete;
      const link =
        decision.shadowRoot!.querySelector<HTMLAnchorElement>('[data-case]')!;
      link.addEventListener('click', (event) => event.preventDefault());
      link.click();

      history.pushState({}, '', link.href);
      expect(inboxOrigin()).to.equal('/console/inbox?q=refund');
      history.replaceState({}, '', inboxOrigin());
      first.remove();
      const back = await mount(location.pathname, location.search);
      await waitUntil(
        () =>
          root(back).activeElement?.closest('article')?.dataset.id ===
          'approval:req-2'
      );
      expect(
        root(back).activeElement?.shadowRoot?.activeElement?.matches(
          '[data-case]'
        )
      ).to.equal(true);
      pages = () =>
        json({ scope: 'other', items: [approval(99)], next_cursor: null });
      const other = await mount('/console/inbox', '?q=other');
      await waitUntil(() => cache.disposed);
      await other.updateComplete;
      expect(root(back).querySelector('article')).not.to.exist;
      expect(root(other).querySelector('article')).not.to.exist;
    } finally {
      history.replaceState(old, '', original);
      setConsoleSession(null);
    }
  });

  it('returns to the exact nested failure link, leaving the URL and row identity private', async () => {
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, cache, permissions: null });
    const old = history.state;
    try {
      pages = () => json({ items: [failure], next_cursor: null });
      const first = await mount();
      await opened(first);
      const notice = root(first).querySelector('inbox-notice')!;
      await notice.updateComplete;
      const link = notice.shadowRoot!.querySelector<HTMLAnchorElement>(
        'a[href="/console/runs?group=cause&status=failed&range=7d&flow_id=flow-1&cause=tool_error"]'
      )!;
      link.addEventListener('click', (event) => event.preventDefault());
      link.focus();
      link.click();
      expect(JSON.stringify(history.state)).not.to.contain('flow-1');
      first.remove();
      const back = await mount();
      await waitUntil(
        () =>
          root(back).activeElement?.shadowRoot?.activeElement?.getAttribute(
            'href'
          ) ===
          '/console/runs?group=cause&status=failed&range=7d&flow_id=flow-1&cause=tool_error'
      );
    } finally {
      history.replaceState(old, '');
      setConsoleSession(null);
    }
  });

  it('lets a keyboard user move on before a delayed return read finishes', async () => {
    const cache = new ConsoleReadCache({
      scope: 'one',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, cache, permissions: null });
    const old = history.state;
    try {
      const first = await mount();
      await opened(first);
      const link = root(first)
        .querySelector('inbox-decision')!
        .shadowRoot!.querySelector<HTMLAnchorElement>('[data-case]')!;
      link.addEventListener('click', (event) => event.preventDefault());
      link.click();
      first.remove();
      cache.invalidate('console.inbox');
      let finish!: (value: Response) => void;
      const delayed = new Promise<Response>((resolve) => (finish = resolve));
      pages = () => delayed;
      const back = await mount();
      const input =
        root(back).querySelector<HTMLInputElement>('input[type=search]')!;
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab' }));
      input.focus();
      finish(json({ items: [approval(1)], next_cursor: null }));
      await ready(back);
      await nextFrame();
      expect(root(back).activeElement === input).to.be.true;
    } finally {
      history.replaceState(old, '');
      setConsoleSession(null);
    }
  });

  it('keeps the classic all-tools sentinel separate from an exact tool name', () => {
    const query = '?status=decided&tool=all';
    expect(inboxFilters('/console/approvals', query).tool).to.equal(undefined);
    expect(inboxFilters('/console/inbox/approvals', query).tool).to.equal(
      'all'
    );
  });

  it('names what a filtered history holds instead of calling it decided', async () => {
    counts = { ...counts, decided: 9 };
    pages = () => json({ items: [], next_cursor: null });
    for (const [query, words] of [
      ['?tab=decided', '9 closed in this range.'],
      ['?tab=decided&status=expired', '9 not answered in this range.'],
      ['?tab=decided&status=declined', '9 denied in this range.'],
    ]) {
      const view = await mount('/console/inbox', query);
      await waitUntil(() =>
        root(view).querySelector('.state')?.textContent?.includes(words)
      );
    }
  });

  it('says that waiting requests do not name you when none is routed', async () => {
    counts = {
      ...counts,
      waiting: 4,
      routed_to_me: 0,
      by_kind: { approvals: 4 },
    };
    pages = () => json({ items: [], next_cursor: null });
    const view = await mount('/console/inbox', '?routed=me');
    await ready(view);
    expect(
      root(view).querySelector('[data-elsewhere]')!.textContent!.trim()
    ).to.equal('See 4 requests that do not name you');
  });

  it('opens the Decided alias without turning decided into a status filter', () => {
    for (const path of ['/console/approvals', '/console/inbox/approvals']) {
      const f = inboxFilters(path, '?status=decided&q=notes&tool=write');
      expect(f.state).to.equal('decided');
      expect(f.status).to.equal(undefined);
      expect(f.tool).to.equal('write');
      expect(f.q).to.equal('notes');
      expect(
        inboxFilters(path, '?status=decided&state=waiting').state
      ).to.equal('waiting');
      expect(inboxFilters(path, '?status=pending').state).to.equal('waiting');
    }
  });

  it('does not claim a filter miss while the empty approvals count is pending', async () => {
    let finish!: (value: Response) => void;
    fetchStub
      .withArgs(sinon.match(/inbox\/count$/))
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    pages = () => json({ items: [], next_cursor: null });
    const view = await mount('/console/inbox/approvals');
    await waitUntil(() => view['pager']?.ready);
    await view.updateComplete;
    const placeholder = root(view).querySelector<HTMLElement>(
      '[data-skeleton-row]'
    )!;
    const list = placeholder.parentElement!;
    expect(list.getBoundingClientRect().height).to.be.below(window.innerHeight);
    expect(list.textContent).to.contain('Loading');
    const [title, detail] = placeholder.querySelectorAll('.stroke');
    expect(detail.getBoundingClientRect().width).to.be.below(
      title.getBoundingClientRect().width
    );
    expect(root(view).querySelector('.empty')).not.to.exist;
    finish(json({ waiting: 0, decided: 5, mine: 0, by_kind: {} }));
    await ready(view);
    expect(root(view).querySelector('.empty')!.textContent).to.contain(
      'Requests for you'
    );
  });

  it('distinguishes no waiting approvals from other work and no matches', async () => {
    counts = {
      ...counts,
      waiting: 11,
      by_kind: { approvals: 0, failures: 11 },
    };
    pages = () => json({ items: [], next_cursor: null });
    const view = await mount('/console/inbox/approvals');
    await ready(view);
    expect(root(view).querySelector('.state')!.textContent).to.contain(
      'No approvals to decide.'
    );
    // Each part goes by its own name and leads to its own rows.
    const parts = () =>
      [...root(view).querySelectorAll<HTMLAnchorElement>('.empty a')].map(
        (a) => [a.textContent, a.getAttribute('href')]
      );
    expect(parts()).to.deep.equal([
      ['11 problems', '/console/inbox?tab=problems'],
    ]);
    counts = {
      ...counts,
      waiting: 16,
      by_kind: { approvals: 0, questions: 2, failures: 11, discoveries: 3 },
    };
    window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
    await waitUntil(() => parts().length === 3);
    expect(parts().map(([text]) => text)).to.deep.equal([
      '2 other requests',
      '11 problems',
      '3 new or changed extensions',
    ]);
    expect(root(view).querySelector('header sl-button[variant=primary]')).not.to
      .exist;
    const search = await mount('/console/inbox/approvals', '?q=notes');
    await ready(search);
    expect(root(search).querySelector('.empty')!.textContent).to.include(
      'Clear filters'
    );
    expect(root(search).querySelector('.state')!.textContent).not.to.include(
      '11 waiting'
    );
  });

  it('opens only a named decision, including changes to the same history view', async () => {
    pages = () =>
      json({
        items: [1, 2].map((n) =>
          approval(n, { state: 'decided', eligible: false })
        ),
        next_cursor: null,
      });
    const view = await mount(
      '/console/inbox',
      '?state=decided&item=approval%3Areq-2'
    );
    await ready(view);
    const open = () =>
      root(view).querySelector('.row[aria-expanded=true]')?.closest('article')
        ?.dataset.id;
    expect(open()).to.equal('approval:req-2');
    view.location = {
      pathname: '/console/inbox',
      search: '?state=decided&item=approval%3Areq-1',
    };
    await view.updateComplete;
    expect(open()).to.equal('approval:req-1');
    view.location = { pathname: '/console/inbox', search: '?state=decided' };
    await view.updateComplete;
    expect(open()).to.equal(undefined);
  });

  it('keeps the first phone row in reach and opens the full set of filters', async () => {
    await setViewport({ width: 390, height: 844 });
    try {
      const view = await mount('/console/inbox', '?state=decided');
      await ready(view);
      await nextFrame();
      expect(root(view).querySelector('select')).not.to.exist;
      const toggle = root(view).querySelector<HTMLElement>(
        '.filters [aria-expanded]'
      )!;
      expect(toggle.offsetHeight).to.be.at.least(44);
      expect(
        root(view).querySelector('article')!.getBoundingClientRect().top -
          view.getBoundingClientRect().top
      ).to.be.lessThan(300);
      toggle.click();
      await view.updateComplete;
      expect(root(view).querySelectorAll('sl-select')).to.have.length(4);
      const kind = root(view).querySelector(
        'sl-select[aria-label=Kind]'
      ) as HTMLElement & { value: string };
      expect(kind.offsetHeight).to.be.at.least(44);
      kind.value = 'approvals';
      kind.dispatchEvent(new Event('sl-change'));
      await view.updateComplete;
      expect(location.pathname).to.equal('/console/inbox/approvals');
    } finally {
      history.replaceState(null, '', '/');
      await setViewport({ width: 1280, height: 800 });
    }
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

  it('shows the answer of a decided question, not an approval', async () => {
    pages = () =>
      json({
        items: [
          approval(1, {
            kind: 'questions',
            state: 'decided',
            eligible: false,
            decided_at: new Date().toISOString(),
            evidence: {
              ...approval(1).evidence,
              status: 'approved',
              question: 'Which day?',
              comment: 'Friday',
            },
          }),
        ],
        next_cursor: null,
      });
    const view = await mount('/console/inbox', '?state=decided');
    await ready(view);
    const meta = root(view).querySelector('.meta .chip')!.parentElement!;
    expect(meta.textContent!.replace(/\s+/g, ' ')).to.match(/Friday ?Answered/);
    expect(meta.textContent).not.to.contain('Approved');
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
      root(view).querySelector('header sl-button')!.textContent
    ).to.contain('Open latest');
    expect(root(view).querySelector('inbox-decision')).not.to.exist;
    root(view).querySelector<HTMLElement>('header sl-button')!.click();
    await view.updateComplete;
    const decision = root(view).querySelector('inbox-decision')!;
    await decision.updateComplete;
    const links = Array.from(decision.shadowRoot!.querySelectorAll('a')).map(
      (a) => a.textContent!.trim()
    );
    expect(
      decision
        .shadowRoot!.querySelector('a[href^="/console/rule-editor"]')!
        .getAttribute('href')
    ).to.equal(
      '/console/rule-editor?from_approval=' +
        encodeURIComponent(approval(1).evidence.request_id)
    );
    expect(links).to.include.members([
      'Open case',
      'Rule from this call',
      'Audit log',
    ]);
    expect(
      decision.shadowRoot!.querySelector('sl-badge')!.textContent
    ).to.contain('Approved');
    expect(root(view).querySelector('.more sl-button')).to.exist;
  });

  it('keeps Show more readable on a cached refresh and shows progress for a new page', async () => {
    const cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: [], cache });
    const page = () => json({ items: [approval(1)], next_cursor: 'c1' });
    let refresh!: (response: Response) => void;
    let append!: (response: Response) => void;
    try {
      pages = page;
      const first = await mount();
      await ready(first);
      first.remove();
      pages = (url) =>
        new Promise((resolve) => {
          if (url.searchParams.has('cursor')) append = resolve;
          else refresh = resolve;
        });
      const view = await mount();
      await ready(view);
      const more = root(view).querySelector<HTMLElement>('.more sl-button')!;
      expect(more.hasAttribute('loading')).to.be.false;
      expect(more.hasAttribute('disabled')).to.be.true;
      expect(more.shadowRoot!.querySelector('sl-spinner')).to.equal(null);
      refresh(page());
      await waitUntil(() => !more.hasAttribute('disabled'));
      more.click();
      await waitUntil(() => more.hasAttribute('loading'));
      expect(more.shadowRoot!.querySelector('sl-spinner')).to.exist;
      append(json({ items: [approval(2)], next_cursor: null }));
      await waitUntil(() => !more.isConnected);
      expect(view['pager']?.rows).to.have.length(2);
    } finally {
      cache.dispose();
      setConsoleSession(null);
    }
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
    await opened(view);
    const first = root(view).querySelector('article')!;
    const list = root(view).querySelector('.list')!;
    const offset = () =>
      first.getBoundingClientRect().top - list.getBoundingClientRect().top;
    // Take both measurements after the page entrance transform settles.
    const animations = root(view).querySelector('.page')!.getAnimations();
    await Promise.all(animations.map((animation) => animation.finished));
    const top = offset();
    root(view).querySelector<HTMLElement>('.more sl-button')!.click();
    await waitUntil(() => view['pager']?.rows.length === 51);
    expect(root(view).querySelectorAll('article').length).to.equal(51);
    expect(offset()).to.equal(top);
    const second = requests.filter((u) => u.searchParams.get('cursor'));
    expect(second[0].searchParams.get('cursor')).to.equal('c1');
  });

  it('keeps both ends of a loaded page rendered during a scroll jump', async () => {
    pages = () =>
      json({
        items: Array.from({ length: 50 }, (_, i) => approval(i)),
        next_cursor: null,
      });
    const view = await mount();
    await ready(view);
    await nextFrame();
    const spacers = root(view).querySelectorAll<HTMLElement>(
      '.list > div[aria-hidden="true"]'
    );
    expect(spacers.length).to.equal(0);
    const articles = root(view).querySelectorAll('article');
    for (const article of [articles[49], articles[0]]) {
      article.scrollIntoView();
      await nextFrame();
      expect(article.getBoundingClientRect().height).to.be.greaterThan(0);
    }
  });

  it('follows the shell scroll port even if it mounts after the list', async () => {
    pages = () =>
      json({
        items: Array.from({ length: 50 }, (_, i) => approval(i)),
        next_cursor: null,
      });
    const host = await fixture<HTMLElement>(
      html`<div><inbox-view></inbox-view></div>`
    );
    const view = host.querySelector('inbox-view') as InboxView;
    await ready(view);
    // Mount the shell after the list has settled. No pending render or
    // resize of the Inbox itself should be needed to discover the port.
    await waitUntil(
      () => !view['frame'] && !!root(view).querySelector('article')
    );
    const shadow = host.attachShadow({ mode: 'open' });
    shadow.innerHTML = `
      <style>.main-content { overflow: auto; height: 540px; }</style>
      <div class="main-content"><slot></slot></div>
      <div class="main-content"><slot name="next"></slot></div>
    `;
    const port = shadow.querySelector<HTMLElement>('.main-content')!;
    await waitUntil(() => view['scroller'] === port, 'late shell port');
    expect(port.style.scrollPaddingTop).not.to.equal('');
    await waitUntil(() => !view['frame']);
    // Keep both ports mounted and the same size. Only assignment changes.
    view.slot = 'next';
    const replacement = shadow.querySelector<HTMLElement>(
      '.main-content:last-child'
    )!;
    await waitUntil(() => view['scroller'] === replacement, 'replacement port');
    expect(port.style.scrollPaddingTop).to.equal('');
    replacement.scrollTop = replacement.scrollHeight;
    await waitUntil(() =>
      root(view).querySelector('article[data-id="approval:req-49"]')
    );
    expect(root(view).querySelectorAll('article').length).to.equal(50);
    replacement.scrollTop = 0;
    await waitUntil(() =>
      root(view).querySelector('article[data-id="approval:req-0"]')
    );
    view.remove();
    expect(replacement.style.scrollPaddingTop).to.equal('');
  });

  it('reads the next cursor on scroll without taking focus or losing the anchor', async () => {
    pages = (url) => {
      const start = Number(url.searchParams.get('cursor') || 0);
      return json({
        items: Array.from({ length: 50 }, (_, i) => approval(start + i)),
        next_cursor: start < 100 ? String(start + 50) : null,
      });
    };
    const view = await mount();
    await ready(view);
    const previous = window.scrollY;
    try {
      for (const size of [100, 150]) {
        const end = root(view)
          .querySelector('.list')!
          .getBoundingClientRect().bottom;
        window.scrollBy(0, end - window.innerHeight - 30);
        await waitUntil(() => view['pager']?.rows.length === size);
        await nextFrame();
        await nextFrame();
        const article = root(view).querySelector(
          `article[data-id="approval:req-${size - 51}"]`
        )!;
        expect(article).to.exist;
        expect(
          Math.abs(article.getBoundingClientRect().bottom - window.innerHeight)
        ).to.be.lessThan(120);
        expect(root(view).activeElement?.tagName).to.equal('H1');
        expect(root(view).querySelectorAll('article').length).to.equal(100);
      }
    } finally {
      window.scrollTo(0, previous);
    }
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
    await waitUntil(() => view['pager']?.rows.length === 100);
    buttons()[0].click();
    await waitUntil(() => root(view).textContent!.includes('Previous 50'));
    expect(root(view).querySelectorAll('article').length).to.equal(100);
    expect(view['windowStart']).to.equal(50);
    await waitUntil(
      () =>
        root(view).activeElement?.closest('article')?.dataset.id ===
        'approval:req-100'
    );
    buttons()[0].click();
    await waitUntil(() =>
      root(view)
        .querySelector('article .title')!
        .textContent!.includes('refund 0')
    );
    expect(root(view).querySelectorAll('article').length).to.equal(100);
  });

  it('clears the linked governor hold without exposing a search identifier', async () => {
    const view = await mount(
      '/console/inbox',
      '?kind=limits&q=governor-hold%3Aflow&item=governor-hold%3Aflow'
    );
    await ready(view);
    const clear = root(view).querySelector<HTMLElement>('.filters sl-button')!;
    expect(clear.textContent).to.contain('Show all holds');
    clear.click();
    await waitUntil(() => root(view).querySelector('input[type=search]'));
    expect(
      root(view).querySelector<HTMLInputElement>('input[type=search]')!.value
    ).to.equal('');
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

  it('moves between rows by keyboard and Review next focuses the title', async () => {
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
    // The first row is already open, so Review next moves to the second.
    await waitUntil(() =>
      root(view).querySelector(
        'article[data-id="approval:req-2"] inbox-decision'
      )
    );
    await waitUntil(() => root(view).activeElement === rows[1]);
  });

  describe('Review next', () => {
    const primary = (view: InboxView) =>
      root(view).querySelector<HTMLElement>('sl-button[variant="primary"]')!;
    const press = async (view: InboxView) => {
      primary(view).click();
      await waitUntil(() => !view['reviewing'] && view.updateComplete);
      await view.updateComplete;
      await nextFrame();
    };
    const deepActive = (): Element | null => {
      let el: Element | null = document.activeElement;
      while (el?.shadowRoot?.activeElement && !el.tagName.startsWith('SL-'))
        el = el.shadowRoot.activeElement;
      return el;
    };
    const current = (view: InboxView) => view['reviewAt'];

    it('moves past the row already open, then forward on each press', async () => {
      const view = await mount();
      await opened(view);
      expect(current(view)).to.equal('approval:req-1');
      await press(view);
      expect(current(view)).to.equal('approval:req-2');
      const article = root(view).querySelector(
        'article[data-id="approval:req-2"]'
      )!;
      expect(
        article.querySelector('.row')!.getAttribute('aria-expanded')
      ).to.equal('true');
      // Never a decision: the key that was pressed may still be down.
      await waitUntil(() => deepActive() === article.querySelector('.row'));
      expect(requests.some((u) => u.pathname.includes('/decide'))).to.equal(
        false
      );
      // The failure below is a notice: nothing there waits for an answer.
      await press(view);
      expect(current(view)).to.equal('approval:req-2');
      expect(
        fetchStub.getCalls().some((c) => /dismissals/.test(String(c.args[0])))
      ).to.equal(false);
      expect(location.pathname).to.not.contain('flows');
    });

    it('says when it reached the end and then starts again', async () => {
      const view = await mount();
      await opened(view);
      await press(view);
      await press(view);
      expect(primary(view).textContent).to.contain('Back to first');
      expect(root(view).querySelector('.review-said')!.textContent).to.contain(
        'No more items to review'
      );
      await press(view);
      expect(current(view)).to.equal('approval:req-1');
      expect(primary(view).textContent).to.contain('Review next');
    });

    it('offers no button when only notices wait', async () => {
      pages = () => json({ items: [failure], next_cursor: null });
      const view = await mount();
      await opened(view);
      expect(primary(view)).to.equal(null);
      // The first notice is open, with its own way to act.
      expect(!!root(view).querySelector('inbox-notice')).to.equal(true);
    });

    it('offers no button when nothing can be reviewed', async () => {
      pages = () =>
        json({
          items: [approval(1, { eligible: false })],
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      expect(root(view).querySelector('sl-button[variant="primary"]')).to.be
        .null;
    });

    it('loads the next page when the next reviewable row is beyond it', async () => {
      pages = (url) =>
        url.searchParams.get('cursor')
          ? json({ items: [approval(7)], next_cursor: null })
          : json({
              items: [approval(1), approval(2, { eligible: false })],
              next_cursor: 'c2',
            });
      const view = await mount();
      await opened(view);
      await press(view);
      await waitUntil(() => current(view) === 'approval:req-7');
    });

    const cursorReads = () =>
      requests.filter(
        (u) =>
          u.pathname.endsWith('/console/inbox') && u.searchParams.get('cursor')
      ).length;
    const said = (view: InboxView) =>
      root(view)
        .querySelector('.review-said')!
        .textContent!.replace(/\s+/g, ' ');

    it('a failed next page says so, keeps Review next and retries', async () => {
      let fail = true;
      pages = (url) =>
        url.searchParams.get('cursor')
          ? fail
            ? json({ detail: 'unavailable' }, 503)
            : json({ items: [approval(7)], next_cursor: null })
          : json({
              items: [approval(1), approval(2, { eligible: false })],
              next_cursor: 'c2',
            });
      const view = await mount();
      await opened(view);
      await press(view);
      await waitUntil(() => said(view).includes('Could not load'));
      expect(said(view)).not.to.contain('No more items');
      expect(primary(view).textContent).to.contain('Try again');
      fail = false;
      await press(view);
      await waitUntil(() => current(view) === 'approval:req-7');
    });

    it('a press while a page is still loading does not claim the end', async () => {
      let release!: () => void;
      const gate = new Promise<void>((r) => (release = r));
      pages = async (url) => {
        if (!url.searchParams.get('cursor'))
          return json({
            items: [approval(1), approval(2, { eligible: false })],
            next_cursor: 'c2',
          });
        await gate;
        return json({ items: [approval(7)], next_cursor: null });
      };
      const view = await mount();
      await opened(view);
      // Another reader (scrolling) starts the next page first.
      void view['pager']!.loadMore();
      primary(view).click();
      primary(view).click();
      await new Promise((r) => setTimeout(r, 30));
      expect(said(view)).not.to.contain('No more items');
      release();
      await waitUntil(() => current(view) === 'approval:req-7');
      expect(cursorReads()).to.equal(1);
      expect(said(view)).not.to.contain('No more items');
    });

    it('stops after a bounded scan of rows that cannot be reviewed', async () => {
      let page = 0;
      pages = (url) =>
        url.searchParams.get('cursor')
          ? json({
              items: [approval(100 + ++page, { eligible: false })],
              next_cursor: `c${page + 1}`,
            })
          : json({ items: [approval(1)], next_cursor: 'c1' });
      const view = await mount();
      await opened(view);
      await press(view);
      await waitUntil(() => said(view).includes('None of the next'));
      expect(cursorReads()).to.equal(2);
      expect(said(view)).not.to.contain('No more items');
      expect(primary(view).textContent).to.contain('Keep looking');
    });

    it('a filter change during a press takes no focus and opens nothing', async () => {
      let release!: () => void;
      const gate = new Promise<void>((r) => (release = r));
      pages = async (url) => {
        if (!url.searchParams.get('cursor'))
          return json({
            items: [approval(1), approval(2, { eligible: false })],
            next_cursor: 'c2',
          });
        await gate;
        return json({ items: [approval(7)], next_cursor: null });
      };
      const view = await mount();
      await opened(view);
      primary(view).click();
      await waitUntil(() => cursorReads() === 1);
      view.location = { pathname: '/console/inbox', search: '?kind=failures' };
      await view.updateComplete;
      const before = document.activeElement;
      release();
      await new Promise((r) => setTimeout(r, 50));
      // The new list opens its own first row; the stale press opens nothing.
      expect(current(view)).not.to.equal('approval:req-7');
      expect(
        root(view).querySelector('article[data-id="approval:req-7"]')
      ).to.equal(null);
      expect(document.activeElement).to.equal(before);
      expect(said(view)).not.to.contain('No more items');
    });

    it('shows and says it is busy at once while a page is read', async () => {
      let release!: () => void;
      const gate = new Promise<void>((r) => (release = r));
      pages = async (url) => {
        if (!url.searchParams.get('cursor'))
          return json({
            items: [approval(1), approval(2, { eligible: false })],
            next_cursor: 'c2',
          });
        await gate;
        return json({ items: [approval(7)], next_cursor: null });
      };
      const view = await mount();
      await opened(view);
      const header = root(view).querySelector('header')!;
      const height = header.getBoundingClientRect().height;
      const before = document.activeElement;
      primary(view).click();
      await view.updateComplete;
      const state = root(view).querySelector<HTMLElement>('.state')!;
      expect(state.innerText).to.contain('Loading more items');
      expect(state.querySelector('sl-spinner')).to.exist;
      expect(said(view)).to.contain('Loading more items');
      expect(said(view)).not.to.contain('Reviewing');
      expect(primary(view).getAttribute('aria-busy')).to.equal('true');
      expect(document.activeElement).to.equal(before);
      expect(header.getBoundingClientRect().height).to.equal(height);
      // A second press while busy starts nothing new.
      primary(view).click();
      release();
      await waitUntil(() => current(view) === 'approval:req-7');
      await view.updateComplete;
      expect(cursorReads()).to.equal(1);
      expect(state.innerText).not.to.contain('Loading');
      expect(primary(view).getAttribute('aria-busy')).to.equal('false');
      expect(said(view)).to.contain('Reviewing');
    });

    it('says a status in place of the count without moving the list', async () => {
      for (const width of [390, 1280]) {
        await setViewport({ width, height: 900 });
        pages = (url) =>
          url.searchParams.get('cursor')
            ? json({ detail: 'unavailable' }, 503)
            : json({
                items: [approval(1), approval(2, { eligible: false })],
                next_cursor: 'c2',
              });
        const view = await mount();
        await opened(view);
        const tabs = root(view).querySelector('nav.tabs')!;
        const header = root(view).querySelector('header')!;
        // Relative to the header: a reveal may scroll the page itself.
        const offset = () =>
          tabs.getBoundingClientRect().top - header.getBoundingClientRect().top;
        const top = offset();
        await press(view);
        await waitUntil(() => said(view).includes('Could not load'));
        await view.updateComplete;
        const state = root(view).querySelector<HTMLElement>('.state')!;
        expect(state.innerText).to.contain('Could not load more items.');
        expect(offset(), `${width}px`).to.be.closeTo(top, 0.5);
        // One line, across the full width at 390 px.
        expect(state.getBoundingClientRect().height, `${width}px`).to.be.below(
          24
        );
        // The count stays readable in the list's own count.
        expect(root(view).querySelector('.count')).to.exist;
      }
      await setViewport({ width: 1280, height: 900 });
    });

    it('shows where it is by focus, never by a colored edge', async () => {
      const view = await mount();
      await opened(view);
      await press(view);
      const row = root(view).querySelector<HTMLElement>(
        '[data-id="approval:req-2"] .row'
      )!;
      await waitUntil(() => deepActive() === row);
      expect(getComputedStyle(row.closest('.line')!).boxShadow).to.equal(
        'none'
      );
    });

    it('keeps the header with Review next pinned while the list scrolls', async () => {
      const view = await mount();
      await ready(view);
      const header = root(view).querySelector('header')!;
      expect(getComputedStyle(header).position).to.equal('sticky');
      expect(getComputedStyle(header).top).to.match(/^-?\d+px$/);
    });

    it('continues after a decided row once the refresh removes it', async () => {
      let rows = [approval(1), approval(2), approval(3), approval(4)];
      pages = () => json({ items: rows, next_cursor: null });
      const view = await mount();
      await opened(view);
      await press(view);
      expect(current(view)).to.equal('approval:req-2');
      // The decision component reports a decision on the second row; the
      // server then drops it from the waiting list.
      rows = [approval(1), approval(3), approval(4)];
      root(view)
        .querySelector('article[data-id="approval:req-2"] inbox-decision')!
        .dispatchEvent(
          new CustomEvent('inbox-decided', {
            detail: { id: 'approval:req-2', approved: true, text: 'Approved.' },
            bubbles: true,
            composed: true,
          })
        );
      await waitUntil(
        () => !root(view).querySelector('article[data-id="approval:req-2"]'),
        'refresh removes the decided row',
        { timeout: 4000 }
      );
      await press(view);
      expect(current(view)).to.equal('approval:req-3');
      await press(view);
      expect(current(view)).to.equal('approval:req-4');
      // Deciding the last row, then pressing, reaches the honest end.
      rows = [approval(1), approval(3)];
      root(view)
        .querySelector('article[data-id="approval:req-4"] inbox-decision')!
        .dispatchEvent(
          new CustomEvent('inbox-decided', {
            detail: { id: 'approval:req-4', approved: true, text: 'Approved.' },
            bubbles: true,
            composed: true,
          })
        );
      await waitUntil(
        () => !root(view).querySelector('article[data-id="approval:req-4"]'),
        'refresh removes the last decided row',
        { timeout: 4000 }
      );
      await press(view);
      expect(said(view)).to.contain('No more items to review');
      expect(requests.some((u) => u.pathname.includes('/decide'))).to.equal(
        false
      );
    });

    it('losing access during a press claims no end and moves no focus', async () => {
      let release!: () => void;
      const gate = new Promise<void>((r) => (release = r));
      pages = async (url) => {
        if (!url.searchParams.get('cursor'))
          return json({
            items: [approval(1), approval(2, { eligible: false })],
            next_cursor: 'c2',
          });
        await gate;
        return json({ detail: 'Not allowed' }, 403);
      };
      const view = await mount();
      await opened(view);
      primary(view).click();
      await waitUntil(() => cursorReads() === 1);
      expect(said(view)).to.contain('Loading more items');
      const before = document.activeElement;
      release();
      await waitUntil(() => !view['reviewLoading']);
      await view.updateComplete;
      // The refused read ends the scope: a refusal, never an end claim.
      expect(root(view).textContent).not.to.contain('No more items');
      expect(root(view).textContent).not.to.contain('Loading');
      expect(view['reviewEnd']).to.equal(false);
      expect(document.activeElement).to.equal(before);
    });

    it('after a refused next page shows a refusal, not skeletons, and rechecks only on a press', async () => {
      pages = async (url) => {
        if (!url.searchParams.get('cursor'))
          return json({
            items: [approval(1), approval(2, { eligible: false })],
            next_cursor: 'c2',
          });
        return json({ detail: 'Not allowed' }, 403);
      };
      const view = await mount();
      await opened(view);
      primary(view).click();
      await waitUntil(
        () => root(view).querySelector('permission-denied'),
        'a refusal replaces the list'
      );
      const denied = root(view).querySelector('permission-denied')!;
      await view.updateComplete;
      // Nothing of the earlier rows, no endless placeholders, no end claim.
      expect(root(view).querySelector('[data-skeleton-row]')).to.equal(null);
      expect(root(view).querySelector('article[data-id]')).to.equal(null);
      expect(root(view).textContent).not.to.contain('No more items');
      expect(denied.getAttribute('title')).to.equal('Inbox is not available');
      // No automatic retry: the reads stop until the person asks.
      const before = requests.length;
      await new Promise((r) => setTimeout(r, 300));
      expect(requests.length).to.equal(before);
      const reload = sinon.stub(InboxView, 'reloadPage');
      await nextFrame();
      denied.shadowRoot!.querySelector<HTMLElement>('sl-button')!.click();
      expect(reload.calledOnce).to.equal(true);
    });

    it('keeps Open latest in Decided', async () => {
      const view = await mount('/console/inbox', '?state=decided');
      await ready(view);
      const latest = root(view).querySelector<HTMLElement>('header sl-button')!;
      expect(latest.textContent).to.contain('Open latest');
      latest.click();
      await view.updateComplete;
      expect(
        root(view).querySelector('.row')!.getAttribute('aria-expanded')
      ).to.equal('true');
    });
  });

  it('pads the row hover fill on both sides without moving the text', async () => {
    const notices = () =>
      json({ items: [failure, { ...failure, id: 'f2' }], next_cursor: null });
    for (const [width, items] of [
      [390, pages],
      [390, notices],
      [1280, pages],
      [1280, notices],
    ] as const) {
      await setViewport({ width, height: 900 });
      pages = items;
      const view = await mount();
      await ready(view);
      const list = root(view).querySelector<HTMLElement>('.list')!;
      const row = root(view).querySelectorAll<HTMLElement>('.line')[1];
      const style = getComputedStyle(list);
      const outer = list.getBoundingClientRect();
      const left = outer.left + parseFloat(style.paddingLeft);
      const right = outer.right - parseFloat(style.paddingRight);
      const box = row.getBoundingClientRect();
      const first = [
        ...row.querySelector('.row')!.children,
        row.querySelector('.chevron')!,
      ]
        .map((c) => c.getBoundingClientRect())
        .filter((r) => r.width > 0);
      const textLeft = Math.min(...first.map((r) => r.left));
      const textRight = Math.max(...first.map((r) => r.right));
      expect(textLeft - box.left, `${width} inner left`).to.be.at.least(8);
      expect(box.right - textRight, `${width} inner right`).to.be.at.least(8);
      expect(
        box.right - right,
        `${width} reaches past the text`
      ).to.be.at.least(8);
      expect(box.left).to.be.at.least(outer.left);
      expect(box.right).to.be.at.most(outer.right);
      // Text sits where it did before the fill was padded: on the content
      // edge, or one gap after the selection box.
      const pick = row.previousElementSibling?.getBoundingClientRect();
      const gap = parseFloat(getComputedStyle(row.parentElement!).columnGap);
      expect(Math.round(textLeft), `${width} text aligned`).to.equal(
        Math.round(pick ? pick.right + gap : left)
      );
    }
    await setViewport({ width: 1280, height: 900 });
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
    const notice = root(view).querySelector('inbox-notice')!;
    await notice.updateComplete;
    const menu = notice.shadowRoot!.querySelector('sl-menu')!;
    menu.dispatchEvent(
      new CustomEvent('sl-select', {
        detail: { item: { value: 'snoozed' } },
      })
    );
    await waitUntil(() =>
      requests.some((u) => u.pathname.includes('/attention/dismissals/'))
    );
    const call = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).includes('/attention/dismissals/'))!;
    expect(JSON.parse(call.args[1].body)).to.deep.equal({
      // Any later failure stays hidden until the seven days are over.
      fingerprint: '*',
      reason: 'snoozed',
      snooze_days: 7,
    });
    // One line takes the row's place, and Undo brings the row back.
    pages = () =>
      json({ items: [approval(1), approval(2)], next_cursor: null });
    await view['pager']!.refresh();
    await waitUntil(() => root(view).querySelector('.decided-line'));
    const line = root(view).querySelector('.decided-line')!;
    expect(line.textContent).to.contain('hidden for everyone for 7 days');
    line.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some(
          (c) =>
            String(c.args[0]).includes('/attention/dismissals/') &&
            c.args[1]?.method === 'DELETE'
        )
    );
    await waitUntil(() => !root(view).querySelector('.decided-line'));
  });

  it('opens one row at a time with its body under the title', async () => {
    const view = await mount();
    await ready(view);
    const rows = root(view).querySelectorAll<HTMLElement>('.row');
    rows[2].click();
    await view.updateComplete;
    const open = [...rows].filter(
      (row) => row.getAttribute('aria-expanded') === 'true'
    );
    expect(open).to.deep.equal([rows[2]]);
    const title = rows[2].querySelector('.title')!.getBoundingClientRect();
    const body = root(view)
      .querySelector('.body')!
      .firstElementChild!.getBoundingClientRect();
    expect(Math.round(body.left)).to.equal(Math.round(title.left));
  });

  it('allows the same revision to return after Restore in the same view', async () => {
    const view = await mount('/console/inbox', '?tab=problems');
    await ready(view);
    view['keepLine']({ id: failure.id, text: 'Dismissed' });
    await view.updateComplete;
    expect(view['completed'].has(failure.id)).to.equal(true);
    await view['restore']({
      ...failure,
      reason: 'expected',
      dismissed_at: null,
      snooze_until: null,
      dismissed_by_user_id: null,
    });
    expect(view['completed'].has(failure.id)).to.equal(false);
    expect(view['decided'].some((line) => line.id === failure.id)).to.equal(
      false
    );
    await waitUntil(() =>
      root(view).querySelector(`article[data-id="${failure.id}"]`)
    );
  });

  it('lists what was dismissed after everything that waits', async () => {
    dismissed = [
      {
        ...failure,
        reason: 'expected',
        dismissed_at: null,
        snooze_until: null,
      },
    ];
    const view = await mount();
    await ready(view);
    await waitUntil(() => root(view).querySelector('details.dismissed'));
    expect(
      Boolean(
        root(view)
          .querySelector('.list')!
          .compareDocumentPosition(
            root(view).querySelector('details.dismissed')!
          ) & Node.DOCUMENT_POSITION_FOLLOWING
      )
    ).to.equal(true);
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

  it('keeps classic controls without personal views outside the new frame', async () => {
    const view = await mount('/console/inbox', '?kind=failures');
    await ready(view);
    expect(
      root(view).querySelector('pin-view')?.shadowRoot?.querySelector('button')
    ).not.to.exist;
  });

  for (const [width, pane] of [
    [390, 358],
    [820, 724],
    [1280, 984],
    [1440, 1144],
  ]) {
    it(`keeps Inbox filters in place while revalidating Pin view at ${width}px`, async () => {
      await setViewport({ width, height: 900 });
      const cache = new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      });
      setConsoleSession({ enabled: true, permissions: [], cache });
      const prefs = {
        scope: 'one',
        pin_scope: 'personal',
        new_console: true,
        pins: [],
        revision: 'r'.repeat(64),
        revealed: [],
        sections: {},
      };
      let release!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        release = resolve;
      });
      try {
        fetchStub
          .withArgs(sinon.match(/console\/me$/))
          .onFirstCall()
          .resolves(json(prefs))
          .onSecondCall()
          .returns(pending);
        await setConsoleFramesAvailable(true);
        takeInitialViews();
        const view = await mount('/console/inbox/approvals');
        view.style.width = pane + 'px';
        await ready(view);
        // Compare the fill after the page's entrance has finished moving.
        await Promise.all(
          root(view)
            .querySelector('.page')!
            .getAnimations()
            .map((animation) => animation.finished)
        );
        await nextFrame();
        const pin = root(view).querySelector('pin-view')!;
        expect(pin.hidden).to.be.true;
        const positions = () =>
          [
            'input[type=search]',
            width < 768 ? '.filter-toggle' : 'sl-select',
            '.count',
            '.list',
          ].map((selector) => {
            const { x, y, width } = root(view)
              .querySelector(selector)!
              .getBoundingClientRect();
            expect(width).to.be.greaterThan(0);
            return [x, y, width];
          });
        const before = positions();
        release(json(prefs));
        await waitUntil(() => pin.shadowRoot?.querySelector('button'));
        await nextFrame();
        expect(positions()).to.deep.equal(before);
        expect(pin.getBoundingClientRect().right).to.be.at.most(
          view.getBoundingClientRect().right
        );
      } finally {
        release(json(prefs));
        cache.dispose();
        setConsoleSession(null);
      }
    });
  }

  it('pins the filtered view to the person and toggles to Unpin view', async () => {
    const cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: [], cache });
    try {
      let pins: unknown[] = [];
      fetchStub
        .withArgs(sinon.match(/console\/me$/))
        .callsFake(async (_: unknown, init?: RequestInit) => {
          if (init?.method === 'PATCH')
            pins = JSON.parse(String(init.body)).pins;
          return json({
            scope: 'one',
            pin_scope: 'personal',
            new_console: true,
            pins,
            revision: 'r'.repeat(64),
            revealed: [],
            sections: {},
          });
        });
      await setConsoleFramesAvailable(true);
      const view = await mount('/console/inbox', '?kind=failures&q=refund');
      await ready(view);
      const control = () =>
        root(view)
          .querySelector('pin-view')!
          .shadowRoot!.querySelector('button')!;
      await waitUntil(() => !!control());
      expect(control().textContent!.trim()).to.equal('Pin view');
      control().click();
      await waitUntil(() => control().textContent!.trim() === 'Unpin view');
      const [pin] = readPins();
      expect(pin.summary).to.equal('Problems · Failures · 30d');
      expect(pin.href).to.equal('/console/inbox?kind=failures');
      expect(JSON.stringify(pin)).not.to.contain('refund');
      control().click();
      await waitUntil(() => control().textContent!.trim() === 'Pin view');
      expect(readPins()).to.deep.equal([]);
    } finally {
      setConsoleSession(null);
    }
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

  it('opens discovery notification links inside Classic', async () => {
    const original = location.href;
    setNewConsoleForTest(false);
    history.replaceState(null, '', '/console/inbox?kind=discoveries');
    try {
      const legacy = await fixture<HTMLElement>(
        html`<attention-view></attention-view>`
      );
      await waitUntil(() => legacy.shadowRoot!.querySelector('inbox-view'));
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('keeps the legacy page in the old frame and with classic=1', () => {
    setNewConsoleForTest(false);
    expect(unifiedInboxKnownOff('')).to.equal(true);
    setNewConsoleForTest(true);
    expect(unifiedInboxKnownOff('')).to.equal(false);
    expect(unifiedInboxKnownOff('?classic=1')).to.equal(true);
  });
  describe('bulk decisions, notices and the summary', () => {
    const discovery = (i: number): InboxRow =>
      approval(i, {
        id: `discovery:claude_code:skill:notes-${i}`,
        kind: 'discoveries',
        priority: 3,
        deadline: null,
        title: `Example agent loaded a new skill ${i}`,
        detail: `notes-${i} · 2 devices`,
        evidence: {
          agent_kind: 'claude_code',
          extension_kind: 'skill',
          extension_id: `notes-${i}`,
          name: `notes-${i}`,
          devices: 2,
          approval_state: 'unknown',
        },
      });
    const confirmYes = async () => {
      await waitUntil(() =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('[data-testid="confirm-dialog-confirm"]')
      );
      document
        .querySelector('confirm-dialog')!
        .shadowRoot!.querySelector<HTMLElement>(
          '[data-testid="confirm-dialog-confirm"]'
        )!
        .click();
    };
    /** Checkboxes wait until somebody asks for them. */
    const several = async (view: InboxView) => {
      expect(root(view).querySelector('.pick')).to.equal(null);
      root(view)
        .querySelector<HTMLButtonElement>('[data-select-several]')!
        .click();
      await view.updateComplete;
    };
    const checkboxes = (view: InboxView) =>
      Array.from(root(view).querySelectorAll<HTMLInputElement>('.pick input'));

    const refund = (i: number, amount: number, extra = {}): InboxRow =>
      approval(i, {
        evidence: {
          ...approval(i).evidence,
          arguments: { amount, customer: `cus_${i}` },
          ...extra,
        },
      });

    it('leaves calls that must be read out of Select all, and says so', async () => {
      pages = () =>
        json({
          items: [
            refund(1, 12),
            refund(2, 12),
            refund(3, 12, { high_risk: true, tool: 'delete_customer' }),
          ],
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      await several(view);
      expect(root(view).querySelector('.pick-all')!.textContent).to.include(
        'Select the 2 shown'
      );
      root(view).querySelector<HTMLInputElement>('.pick-all input')!.click();
      await view.updateComplete;
      expect([...view['selected'].keys()]).to.deep.equal([
        'approval:req-1',
        'approval:req-2',
      ]);
      expect(
        root(view).querySelector('[data-left-out]')!.textContent
      ).to.include('1 left out: read it first.');
      // Its own checkbox still takes it.
      expect(checkboxes(view)).to.have.length(3);
    });

    it('leaves every approval that offers Review out of Select all', () => {
      const plain = refund(1, 12);
      expect(selectedByAll(plain)).to.equal(true);
      for (const extra of [
        { require_reason: true },
        { can_approve: false },
        { own: true, can_approve: false },
        { arguments: { note: 'x'.repeat(2000) } },
        { question: 'Which region?', high_risk: undefined },
      ]) {
        const row = { ...refund(2, 12, extra), can_dismiss: true };
        expect(selectable(row), JSON.stringify(extra)).to.equal(true);
        expect(selectedByAll(row), JSON.stringify(extra)).to.equal(false);
      }
    });

    it('puts what stands out first and alike calls together', () => {
      const groups = bulkGroups([
        ...[1, 2, 3, 4].map((i) => refund(i, 12)),
        refund(5, 98000),
        refund(6, 1250),
        refund(7, 12, { high_risk: true }),
      ]);
      expect(
        groups.map(({ rows, same, review }) => [
          rows.length,
          same.amount,
          review,
        ])
      ).to.deep.equal([
        [1, 12, true],
        [1, 98000, false],
        [1, 1250, false],
        [4, 12, false],
      ]);
      expect(groups[3].differ).to.deep.equal(['customer']);
      // A text that only some calls share does set them apart.
      const environments = bulkGroups(
        ['staging', 'staging', 'production'].map((environment, i) =>
          approval(i, {
            evidence: { ...approval(i).evidence, arguments: { environment } },
          })
        )
      );
      expect(environments.map(({ same }) => same.environment)).to.deep.equal([
        'production',
        'staging',
      ]);
    });

    it('confirms with the odd one first, and can be undone', async () => {
      setUndoWindowForTest(300);
      pages = () =>
        json({
          items: [refund(1, 12), refund(2, 12), refund(3, 12), refund(4, 1250)],
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      await several(view);
      const batches = () =>
        requests.filter((url) => url.pathname.endsWith('/decide-batch'));
      const approveAll = async () => {
        if (!view['selected'].size)
          root(view)
            .querySelector<HTMLInputElement>('.pick-all input')!
            .click();
        await view.updateComplete;
        Array.from(root(view).querySelectorAll<HTMLElement>('.bulk sl-button'))
          .find((b) => b.textContent!.includes('Approve'))!
          .click();
      };
      await approveAll();
      const dialog = () =>
        document.querySelector('confirm-dialog')?.shadowRoot ?? undefined;
      await waitUntil(() => dialog()?.querySelector('section'));
      const titles = Array.from(dialog()!.querySelectorAll('h3'), (title) =>
        title.textContent!.replace(/\s+/g, ' ').trim()
      );
      expect(titles[0]).to.include('1250');
      expect(titles[1]).to.match(/^3 × .*amount: 12$/);
      expect(dialog()!.textContent).to.include('Only customer differs');
      expect(
        dialog()!.querySelectorAll('details inbox-decision')
      ).to.have.length(3);
      await confirmYes();
      await waitUntil(() => root(view).querySelector('[data-bulk-undo]'));
      root(view).querySelector<HTMLElement>('[data-bulk-undo]')!.click();
      await waitUntil(() =>
        root(view)
          .querySelector('.bulk-result')
          ?.textContent!.includes('Nothing was approved')
      );
      await new Promise((resolve) => setTimeout(resolve, 350));
      expect(batches()).to.have.length(0);
    });

    it('offers selection only on rows decidable from the row', async () => {
      pages = () =>
        json({
          items: [
            approval(1),
            approval(2, {
              evidence: { ...approval(2).evidence, require_reason: true },
            }),
            approval(3, { evidence: { ...approval(3).evidence, own: true } }),
            approval(4, { evidence: { request_id: 'unverified' } }),
            approval(6, {
              evidence: { ...approval(6).evidence, arguments_complete: false },
            }),
            {
              ...discovery(5),
              evidence: {
                ...discovery(5).evidence,
                approval_state: 'unapproved',
              },
            },
            failure,
          ],
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      await several(view);
      const rows = root(view).querySelectorAll('article');
      expect(rows[0].querySelector('.pick input')).to.exist;
      expect(rows[1].querySelector('.pick input')).not.to.exist;
      expect(rows[2].querySelector('.pick input')).not.to.exist;
      for (const row of Array.from(rows).slice(3))
        expect(row.querySelector('.pick input')).not.to.exist;
    });

    it('discards an open bulk confirmation on scope loss', async () => {
      const cache = new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      });
      setConsoleSession({ enabled: true, permissions: null, cache });
      try {
        const view = await mount();
        await ready(view);
        await several(view);
        checkboxes(view)[0].click();
        await view.updateComplete;
        root(view)
          .querySelector<HTMLElement>('.bulk sl-button[variant="success"]')!
          .click();
        await waitUntil(() => document.querySelector('confirm-dialog'));
        cache.dispose();
        await nextFrame();
        expect(
          document
            .querySelector('confirm-dialog')!
            .shadowRoot!.querySelector('inbox-decision')
        ).not.to.exist;
        expect(requests.some((url) => url.pathname.endsWith('/decide-batch')))
          .to.be.false;
      } finally {
        setConsoleSession(null);
      }
    });

    it('approves a selection in one batch and keeps failed rows selected', async () => {
      let batch: unknown;
      fetchStub.callsFake(async (input, init) => {
        const url = new URL(String(input), location.origin);
        requests.push(url);
        if (url.pathname.endsWith('/approval-requests/decide-batch')) {
          batch = JSON.parse(String(init?.body));
          return json({
            results: [
              { id: 'req-1', ok: true, status: 'approved' },
              { id: 'req-2', ok: false, status: 'pending', error: 'Not saved' },
            ],
            succeeded: 1,
            failed: 1,
          });
        }
        if (url.pathname.endsWith('/console/inbox/count')) return json(counts);
        if (url.pathname.endsWith('/console/inbox/dismissed'))
          return json({ items: [] });
        if (url.pathname.endsWith('/console/inbox')) return pages(url);
        return json({});
      });
      const view = await mount();
      await ready(view);
      await several(view);
      const all =
        root(view).querySelector<HTMLInputElement>('.pick-all input')!;
      all.click();
      await view.updateComplete;
      expect(checkboxes(view).every((box) => box.checked)).to.equal(true);
      expect(root(view).querySelector('.bulk')!.textContent).to.contain(
        '2 selected'
      );
      const approve = Array.from(
        root(view).querySelectorAll<HTMLElement>('.bulk sl-button')
      ).find((b) => b.textContent!.replace(/\s+/g, ' ').includes('Approve 2'))!;
      approve.click();
      await waitUntil(() =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('inbox-decision')
      );
      const previews = document
        .querySelector('confirm-dialog')!
        .shadowRoot!.querySelectorAll('inbox-decision');
      expect(previews).to.have.length(2);
      for (const preview of previews) {
        await preview.updateComplete;
        expect(preview.shadowRoot!.textContent).to.contain('amount: 24000');
        expect(preview.shadowRoot!.querySelector('sl-button')).not.to.exist;
      }
      await confirmYes();
      await waitUntil(() => root(view).querySelector('.bulk-result'));
      expect(batch).to.deep.equal({
        ids: ['req-1', 'req-2'],
        approved: true,
        comment: null,
      });
      const result = root(view).querySelector('.bulk-result')!;
      expect(result.getAttribute('role')).to.equal('alert');
      expect(result.textContent).to.contain('Approved 1.');
      expect(result.textContent).to.contain('Could not approve 1');
      expect(result.textContent).to.contain('Not saved');
      expect(root(view).querySelector('.bulk')!.textContent).to.contain(
        '1 selected'
      );
    });

    it('keeps a call that somebody else denied in view, and out of the selection', async () => {
      let batch: unknown;
      fetchStub.callsFake(async (input, init) => {
        const url = new URL(String(input), location.origin);
        requests.push(url);
        if (url.pathname.endsWith('/approval-requests/decide-batch')) {
          batch = JSON.parse(String(init?.body));
          return json({
            results: [
              { id: 'req-1', ok: true, status: 'approved' },
              {
                id: 'req-2',
                ok: false,
                status: 'declined',
                error: 'Request already declined',
              },
            ],
            succeeded: 1,
            failed: 1,
          });
        }
        if (url.pathname.endsWith('/console/inbox/count')) return json(counts);
        if (url.pathname.endsWith('/console/inbox/dismissed'))
          return json({ items: [] });
        if (url.pathname.endsWith('/console/inbox')) return pages(url);
        return json({});
      });
      const view = await mount();
      await ready(view);
      await several(view);
      const all =
        root(view).querySelector<HTMLInputElement>('.pick-all input')!;
      all.click();
      await view.updateComplete;
      expect(checkboxes(view).every((box) => box.checked)).to.equal(true);
      expect(root(view).querySelector('.bulk')!.textContent).to.contain(
        '2 selected'
      );
      const approve = Array.from(
        root(view).querySelectorAll<HTMLElement>('.bulk sl-button')
      ).find((b) => b.textContent!.replace(/\s+/g, ' ').includes('Approve 2'))!;
      approve.click();
      await waitUntil(() =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('inbox-decision')
      );
      const previews = document
        .querySelector('confirm-dialog')!
        .shadowRoot!.querySelectorAll('inbox-decision');
      expect(previews).to.have.length(2);
      for (const preview of previews) {
        await preview.updateComplete;
        expect(preview.shadowRoot!.textContent).to.contain('amount: 24000');
        expect(preview.shadowRoot!.querySelector('sl-button')).not.to.exist;
      }
      await confirmYes();
      await waitUntil(() => root(view).querySelector('.bulk-result'));
      expect(batch).to.deep.equal({
        ids: ['req-1', 'req-2'],
        approved: true,
        comment: null,
      });
      const result = root(view).querySelector('.bulk-result')!;
      expect(result.getAttribute('role')).to.equal('alert');
      expect(result.textContent).to.contain('Approved 1.');
      expect(result.textContent).to.contain('1 did not count');
      const [refused] = refusedDecisions();
      expect(refused.text).to.contain('Your Approve did not count.');
      putAwayRefusal(refused.id);
      expect(root(view).textContent).not.to.contain('1 selected');
    });

    it('selects with X, clears with Escape and never decides without confirm', async () => {
      const view = await mount();
      await ready(view);
      const row = root(view).querySelector<HTMLElement>('.row')!;
      row.focus();
      row.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'x',
          bubbles: true,
          composed: true,
        })
      );
      await view.updateComplete;
      expect(checkboxes(view)[0].checked).to.equal(true);
      row.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Escape',
          bubbles: true,
          composed: true,
        })
      );
      await view.updateComplete;
      expect(checkboxes(view).some((box) => box.checked)).to.equal(false);
      expect(
        requests.some((u) => u.pathname.endsWith('/decide-batch'))
      ).to.equal(false);
    });

    it('dismisses different kinds together after saying what it affects', async () => {
      let sent: { id: string }[] = [];
      fetchStub
        .withArgs(sinon.match(/console\/inbox\/dismiss$/))
        .callsFake(async (_url, init) => {
          sent = JSON.parse(init.body).items;
          return json({
            results: sent.map(({ id }, n) => ({
              id,
              result: n ? 'dismissed' : 'already_decided',
              by: null,
              can_restore: false,
            })),
          });
        });
      pages = () =>
        json({
          items: [
            approval(1, {
              can_dismiss: true,
              asker: { state: 'waiting', session_id: null, since: null },
            }),
            workerRow({}, { can_dismiss: true }),
          ],
          next_cursor: null,
        });
      const view = await mount();
      await ready(view);
      await several(view);
      root(view).querySelector<HTMLInputElement>('.pick-all input')!.click();
      await view.updateComplete;
      const buttons = [
        ...root(view).querySelectorAll<HTMLElement>('.bulk sl-button'),
      ];
      const dismiss = buttons.find((b) =>
        b.textContent!.trim().startsWith('Dismiss')
      )!;
      expect(buttons.some((b) => /Approve|Deny/.test(b.textContent!))).to.equal(
        false
      );
      dismiss.click();
      await waitUntil(() =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.textContent!.includes('Dismiss 2 items?')
      );
      const text =
        document.querySelector('confirm-dialog')!.shadowRoot!.textContent!;
      expect(text).to.contain('1 caller still waits');
      expect(text).to.contain('1 worker item leaves');
      expect(sent).to.deep.equal([]);
      await confirmYes();
      await waitUntil(() => sent.length === 2);
      await waitUntil(() =>
        root(view).textContent!.includes('1 had already been closed.')
      );
    });

    it('keeps settled rows in a closed group of their own', async () => {
      counts = { ...counts, earlier: 4 };
      const view = await mount();
      await ready(view);
      await waitUntil(() =>
        root(view)
          .querySelector('inbox-earlier')
          ?.shadowRoot?.textContent!.includes('Earlier (4)')
      );
      expect(
        requests.some((url) => url.searchParams.get('group') === 'earlier'),
        'nothing is read before it is opened'
      ).to.equal(false);
    });

    it('keeps bulk targets touch sized at 390 px', async () => {
      await setViewport({ width: 390, height: 844 });
      try {
        const view = await mount();
        await ready(view);
        await several(view);
        const pick = root(view).querySelector<HTMLElement>('.pick')!;
        expect(pick.getBoundingClientRect().height).to.be.at.least(43.5);
        const all = root(view).querySelector<HTMLElement>('.pick-all')!;
        expect(all.getBoundingClientRect().height).to.be.at.least(43.5);
        expect(document.documentElement.scrollWidth).to.be.at.most(390);
      } finally {
        await setViewport({ width: 1280, height: 800 });
      }
    });

    it('marks rows new since the last visit once', async () => {
      localStorage.setItem('preloop.approvals.seen', JSON.stringify(['req-1']));
      const view = await mount();
      await ready(view);
      const dots = () =>
        Array.from(root(view).querySelectorAll('article')).map((a) =>
          Boolean(a.querySelector('.dot'))
        );
      expect(dots()).to.deep.equal([false, true, true]);
      const seen = JSON.parse(localStorage.getItem('preloop.approvals.seen')!);
      expect(seen).to.include.members(['req-1', 'req-2', failure.id]);
      const again = await mount();
      await ready(again);
      expect(again.shadowRoot!.querySelector('.dot')).not.to.exist;
    });

    it('shows no dot on the very first visit', async () => {
      const view = await mount();
      await ready(view);
      expect(root(view).querySelector('.dot')).not.to.exist;
    });

    it('opens the spend alerts settings from the Spend fragment for budget managers', async () => {
      setConsoleSession({
        enabled: true,
        permissions: ['manage_budgets', 'view_cost'],
        cache: new ConsoleReadCache({
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          scope: 's',
          accessRevision: 'r',
        }),
      });
      history.replaceState(null, '', '/console/attention#spend-outliers');
      try {
        const view = await mount('/console/attention');
        await ready(view);
        expect(view['filters'].kind).to.equal('limits');
        const dialog = root(view).querySelector(
          'spend-outlier-settings-dialog'
        )!;
        expect(dialog.hasAttribute('open')).to.equal(true);
        expect(
          Array.from(root(view).querySelectorAll('.filters sl-button')).some(
            (b) => b.textContent!.includes('Spend alerts')
          )
        ).to.equal(true);
      } finally {
        history.replaceState(null, '', '/');
        setConsoleSession(null);
      }
    });

    it('keeps the spend alerts settings closed for readers', async () => {
      setConsoleSession({
        enabled: true,
        permissions: ['view_cost'],
        cache: new ConsoleReadCache({
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          scope: 's',
          accessRevision: 'r',
        }),
      });
      history.replaceState(null, '', '/console/attention#spend-outliers');
      try {
        const view = await mount('/console/attention');
        await ready(view);
        const dialog = root(view).querySelector(
          'spend-outlier-settings-dialog'
        )!;
        expect(dialog.hasAttribute('open')).to.equal(false);
        expect(
          Array.from(root(view).querySelectorAll('.filters sl-button')).some(
            (b) => b.textContent!.includes('Spend alerts')
          )
        ).to.equal(false);
      } finally {
        history.replaceState(null, '', '/');
        setConsoleSession(null);
      }
    });

    it('has no link to a classic list and mounts the summary on both tabs', async () => {
      const view = await mount();
      await ready(view);
      expect(root(view).textContent).not.to.contain('full list');
      expect(root(view).querySelector('a[href*="classic=1"]')).not.to.exist;
      expect(
        root(view).querySelector('inbox-summary')!.getAttribute('mode')
      ).to.equal('waiting');
      const decided = await mount('/console/inbox', '?state=decided');
      await ready(decided);
      expect(
        decided.shadowRoot!.querySelector('inbox-summary')!.getAttribute('mode')
      ).to.equal('decided');
      expect(decided.shadowRoot!.querySelector('.pick')).not.to.exist;
    });
  });
});
