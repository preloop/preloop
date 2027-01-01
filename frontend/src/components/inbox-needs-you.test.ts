import { setUndoWindowForTest } from '../approval-hold';
import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../test-helpers/live-gap';
import {
  aTimeout,
  expect,
  fixture,
  fixtureSync,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import { resetMouse, sendMouse, setViewport } from '@web/test-runner-commands';
import {
  INBOX_COUNT_EVENT,
  homeInboxReader,
  pendingDecision,
  readInboxCounts,
  resetInboxCountForTest,
  setHomeInboxForTest,
  beginHomeInbox,
  renewInboxCounts,
  type InboxRow,
} from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession, setConsoleSession } from '../console-session';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { workerRow } from '../test-helpers/worker-row';
import { unifiedWebSocketManager } from '../services/unified-websocket-manager';
import './inbox-needs-you';
import type { InboxNeedsYou } from './inbox-needs-you';

function row(i: number): InboxRow {
  return {
    id: `failure:flow-${i}:tool_error`,
    kind: 'failures',
    priority: 4,
    deadline: null,
    requested_at: new Date().toISOString(),
    decided_at: null,
    revision: '1',
    eligible: true,
    title: `Example flow ${i} failed`,
    detail: 'Tool error',
    evidence: {},
    case_id: null,
    fingerprint: null,
    state: 'waiting',
  } as InboxRow;
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    headers: { 'Content-Type': 'application/json' },
  });
}

// The suites below hold the rows and the count apart, as an older server
// answers them. "Home in one request" at the end covers the shared answer.
beforeEach(() => setHomeInboxForTest(false));

describe('Needs you and the Inbox badge', () => {
  const initialViewport = {
    width: window.innerWidth,
    height: window.innerHeight,
  };
  const bodyMargin = document.body.style.margin;
  let badge: number | undefined;
  const onBadge = (event: Event) => {
    badge = (event as CustomEvent<number>).detail;
  };

  beforeEach(() => {
    setUndoWindowForTest(0);
    badge = undefined;
    localStorage.setItem('accessToken', 'test-only');
    resetInboxCountForTest();
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    window.addEventListener(INBOX_COUNT_EVENT, onBadge);
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/count'))
        return json({ waiting: 5, decided: 0, mine: 0, by_kind: {} });
      return json({
        items: [1, 2, 3, 4, 5].map(row),
        next_cursor: null,
      });
    });
  });

  afterEach(async () => {
    window.removeEventListener(INBOX_COUNT_EVENT, onBadge);
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
    document.body.style.margin = bodyMargin;
    if (
      window.innerWidth !== initialViewport.width ||
      window.innerHeight !== initialViewport.height
    )
      await setViewport(initialViewport);
  });

  const label = (el: InboxNeedsYou) =>
    el.shadowRoot!.querySelector('.count')?.textContent ?? '';

  describe('rule reviews beside the first rows', () => {
    const review = {
      id: 'example',
      kind: 'policy_change',
      status: 'pending',
      summary: { added: 1, removed: 0, changed: 0, loosens: false },
      expires_at: new Date(Date.now() + 3600000).toISOString(),
    };
    let answers: ((proposals: unknown[]) => void)[];
    let showRows: () => void;

    beforeEach(() => {
      answers = [];
      const rows = new Promise<void>((resolve) => (showRows = resolve));
      setConsoleSession({
        enabled: true,
        permissions: ['manage_policies', 'view_policies'],
        cache: currentConsoleSession()!.cache,
      });
      (window.fetch as sinon.SinonStub)
        .withArgs(sinon.match(/policies\/proposals/))
        .callsFake(
          () =>
            new Promise<Response>((resolve) =>
              answers.push((proposals) => resolve(json(proposals)))
            )
        );
      (window.fetch as sinon.SinonStub)
        .withArgs(sinon.match(/console\/inbox(?!\/count)/))
        .callsFake(async () => {
          await rows;
          return json({ items: [1, 2, 3].map(row), next_cursor: null });
        });
    });

    const shadow = (el: InboxNeedsYou) => el.shadowRoot!;
    const cards = (el: InboxNeedsYou) =>
      shadow(el).querySelectorAll('article[data-id]');
    const place = (el: InboxNeedsYou) =>
      shadow(el).querySelector<HTMLElement>('.policy-place')!;
    const open = async () => {
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => answers.length);
      return el;
    };
    const settle = async (el: InboxNeedsYou) => {
      await new Promise((resolve) => setTimeout(resolve, 60));
      await el.updateComplete;
    };

    for (const last of ['rows', 'reviews'])
      it(`leaves no line when there is no review and the ${last} answer last`, async () => {
        const el = await open();
        if (last === 'rows') {
          answers[0]([]);
          await waitUntil(
            () => !shadow(el).textContent!.includes('Checking rule reviews')
          );
        }
        showRows();
        await waitUntil(() => cards(el).length);
        const top = cards(el)[0].getBoundingClientRect().top;
        if (last === 'reviews') answers[0]([]);
        await settle(el);
        expect(shadow(el).textContent).not.to.match(/rule review/i);
        expect(place(el).getBoundingClientRect().height).to.equal(0);
        expect(shadow(el).querySelector('button.latest')).not.to.exist;
        expect(cards(el)[0].getBoundingClientRect().top).to.equal(top);
      });

    it('offers a review that comes after the rows, and moves nothing', async () => {
      const el = await open();
      showRows();
      await waitUntil(() => cards(el).length);
      const top = cards(el)[0].getBoundingClientRect().top;
      answers[0]([review]);
      await waitUntil(() => shadow(el).querySelector('button.latest'));
      expect(shadow(el).textContent).to.include('1 rule review');
      expect(cards(el)[0].getBoundingClientRect().top).to.equal(top);
      shadow(el).querySelector<HTMLButtonElement>('button.latest')!.click();
      await waitUntil(() => shadow(el).querySelector('[data-policy-review]'));
      expect(shadow(el).querySelector('button.latest')).not.to.exist;
    });

    it('keeps the place of a review the person has seen', async () => {
      const el = await open();
      answers[0]([review]);
      await waitUntil(() => shadow(el).querySelector('[data-policy-review]'));
      showRows();
      await waitUntil(() => cards(el).length);
      expect(shadow(el).querySelector('[data-policy-review]')).to.exist;
      await settle(el);
      const top = cards(el)[0].getBoundingClientRect().top;
      currentConsoleSession()!.cache.invalidate('/api/v1/policies/proposals');
      window.dispatchEvent(new Event('focus'));
      await waitUntil(() => answers.length === 2);
      answers[1]([]);
      await waitUntil(() =>
        place(el).textContent!.includes('Rule reviews updated.')
      );
      expect(cards(el)[0].getBoundingClientRect().top).to.equal(top);
    });
  });

  it('follows a call that runs when its agent asks again', async () => {
    let live: (message: unknown) => void = () => undefined;
    sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake((topic, callback) => {
        if (topic === 'approvals') live = callback;
        return () => undefined;
      });
    const held = {
      ...row(1),
      kind: 'approvals',
      id: 'approval:req-1',
      title: 'Example agent asks to run example_tool',
      evidence: {
        request_id: 'req-1',
        agent: 'Example agent',
        tool: 'example_tool',
        arguments: {},
        arguments_complete: true,
        status: 'pending',
        can_approve: true,
        high_risk: false,
      },
    } as unknown as InboxRow;
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      String(input).includes('/inbox/count')
        ? json({ waiting: 1, decided: 0, mine: 0, by_kind: { approvals: 1 } })
        : json({ items: [held], next_cursor: null })
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('inbox-decision'));
    const card = () => el.shadowRoot!.querySelector('inbox-decision')!;
    const said = () =>
      card().shadowRoot!.querySelector('.said')?.textContent ?? '';
    expect(said()).not.to.contain('asks again');
    const message = {
      type: 'approval_updated',
      approval_request_id: 'req-1',
      status: 'pending',
      awaiting_poll: true,
    };
    live(message);
    await waitUntil(() => said().includes('Runs when the agent asks again'));

    card().dispatchEvent(
      new CustomEvent('inbox-decided', {
        detail: {
          id: 'approval:req-1',
          approved: true,
          text: 'Approved example_tool. The call has not run yet: it runs when the agent asks again.',
          href: '/console/approvals/req-1',
        },
        bubbles: true,
        composed: true,
      })
    );
    const line = () =>
      el.shadowRoot!.querySelector('.settled')?.textContent ?? '';
    await waitUntil(() => line().includes('has not run yet'));
    live({
      ...message,
      status: 'approved',
      awaiting_poll: false,
      call_state: 'running',
    });
    await el.updateComplete;
    expect(line()).to.contain('has not run yet');
    live({
      ...message,
      status: 'approved',
      awaiting_poll: false,
      call_state: 'executed',
    });
    await waitUntil(() => line().includes('The call ran.'));
    expect(line()).not.to.contain('has not run');
  });

  it('says on an open card at once that its agent stopped waiting', async () => {
    let live: (message: unknown) => void = () => undefined;
    sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake((topic, callback) => {
        if (topic === 'approvals') live = callback;
        return () => undefined;
      });
    const held = (i: number) =>
      ({
        ...row(i),
        kind: 'approvals',
        id: `approval:req-${i}`,
        title: `Example agent asks to run example_tool ${i}`,
        deadline: new Date(Date.now() + 5 * 60_000).toISOString(),
        evidence: {
          request_id: `req-${i}`,
          agent: 'Example agent',
          tool: 'example_tool',
          arguments: {},
          arguments_complete: true,
          status: 'pending',
          can_approve: true,
          caller_stopped: false,
          high_risk: false,
        },
      }) as unknown as InboxRow;
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      String(input).includes('/inbox/count')
        ? json({ waiting: 2, decided: 0, mine: 0, by_kind: { approvals: 2 } })
        : json({ items: [held(1), held(2)], next_cursor: null })
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    const cards = () => [
      ...el.shadowRoot!.querySelectorAll<HTMLElement>('inbox-decision'),
    ];
    await waitUntil(() => cards().length === 2);
    const [first, second] = cards();
    const said = (card: Element) => card.shadowRoot!.textContent!;
    await waitUntil(() => said(first).includes('left'));
    const reads = (window.fetch as sinon.SinonStub).callCount;
    const stopped = {
      type: 'approval_updated',
      approval_request_id: 'req-1',
      tool_name: 'example_tool',
      status: 'pending',
      awaiting_poll: false,
      rule_context: { caller_stopped_at: '2026-01-01T10:00:00Z' },
    };
    // A large request's news: the broker refused it with the call's details.
    live({
      ...stopped,
      rule_context: undefined,
      details_omitted: true,
      caller_state: {
        caller_left_at: null,
        caller_stopped_at: '2026-01-01T10:00:00Z',
      },
    });
    await waitUntil(() =>
      said(first).includes(
        'The agent stopped waiting, so this call will not run'
      )
    );
    expect(said(first)).not.to.contain('left');
    expect(said(first)).not.to.contain('lets this call run once');
    expect(said(second)).to.contain('left');
    // The same cards in the same places, without a new list.
    expect(cards()).to.deep.equal([first, second]);
    expect((window.fetch as sinon.SinonStub).callCount).to.equal(reads);

    // It can also stop just after the approval: the kept line says so.
    first.dispatchEvent(
      new CustomEvent('inbox-decided', {
        detail: {
          id: 'approval:req-1',
          approved: true,
          text: 'Approved example_tool.',
          href: '/console/approvals/req-1',
        },
        bubbles: true,
        composed: true,
      })
    );
    const line = () =>
      el.shadowRoot!.querySelector('.settled')?.textContent ?? '';
    await waitUntil(() => line().includes('Approved example_tool.'));
    live({ ...stopped, status: 'approved' });
    await waitUntil(() =>
      line().includes(
        'Approved example_tool, did not run. The agent had stopped waiting.'
      )
    );
  });

  it('names failing flows and budgets that wait behind requests', async () => {
    const request = (i: number) =>
      ({
        ...row(i),
        kind: 'approvals',
        id: `approval:${i}`,
        title: `Review call ${i}`,
        evidence: {
          request_id: String(i),
          tool: 'example_tool',
          can_approve: true,
          high_risk: false,
          arguments_complete: true,
          arguments: {},
          status: 'pending',
          votes: [],
        },
      }) as InboxRow;
    const failing = (i: number) => ({
      ...row(i),
      evidence: {
        flow_id: `flow-${i}`,
        flow: `Nightly sync ${i}`,
        cause: 'tool_error',
        count: 5,
        ...(i === 3 ? { builtin: true, execution_id: 'run-3' } : {}),
      },
    });
    const budget = {
      ...row(9),
      id: 'limit:p1',
      kind: 'limits',
      evidence: {
        policy_id: 'p1',
        scope: 'Orders bot',
        period: 'weekly',
        spent_usd: 9,
        soft_limit_usd: 8,
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/count'))
        return json({
          waiting: 15,
          decisions: 10,
          by_kind: { approvals: 10, failures: 4, limits: 1 },
        });
      const kind = url.searchParams.get('kind');
      if (kind === 'limits')
        return json({ items: [budget], next_cursor: null });
      if (kind === 'failures')
        return json({
          items: [1, 2, 3, 4].map(failing),
          next_cursor: null,
        });
      return json({
        items: Array.from({ length: 10 }, (_, i) => request(i)),
        next_cursor: 'more',
      });
    });
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('.trouble'));
    const text = (name: string) =>
      el
        .shadowRoot!.querySelector(`[data-trouble="${name}"]`)!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
    expect(text('flows')).to.equal(
      'Failing: Nightly sync 1 (tool error), Nightly sync 2 (tool error), Nightly sync 3 (tool error) and 1 more. Runs by cause'
    );
    // Each name opens the runs it counts; built-in agents are not in Runs.
    const links = [
      ...el.shadowRoot!.querySelectorAll('[data-trouble="flows"] a'),
    ].map((a) => a.getAttribute('href'));
    expect(links[0]).to.equal(
      '/console/runs?group=cause&status=failed&range=7d&flow_id=flow-1&cause=tool_error'
    );
    expect(links[2]).to.equal('/console/runs/run-3');
    expect(text('budgets')).to.equal(
      'Budgets: Orders bot, weekly (past its warning).'
    );
    expect(
      el
        .shadowRoot!.querySelector('[data-trouble="budgets"] a')!
        .getAttribute('href')
    ).to.equal('/console/spend/budgets?policy=p1');
  });

  it('shows worker questions and failures, answered and put away in place', async () => {
    setConsoleSession({ ...currentConsoleSession()!, permissions: null });
    const items = [
      workerRow(),
      workerRow(
        { worker_state: 'failed', question: null },
        {
          id: 'worker:spawn-2',
          kind: 'failures',
          title: 'Worker docs-2 failed',
          detail: 'No disk space.',
          fingerprint: 'failed:outcome-2',
        }
      ),
    ];
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/count'))
        return json({
          waiting: 2,
          decisions: 1,
          by_kind: { questions: 1, failures: 1 },
        });
      if (url.pathname.endsWith('/answer'))
        return json({
          item_id: 'worker:spawn-1',
          delivered_to: {
            kind: 'parent',
            session_id: 'parent-session',
            name: 'Release conductor',
          },
          delivery: 'prompt',
          queued: false,
          reason: null,
          state: 'pending',
        });
      return json({ items, next_cursor: null });
    });
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelectorAll('inbox-worker').length === 2);
    const [question, failure] = root.querySelectorAll('article');
    expect(question.textContent).to.contain('Worker docs-1 has a question');
    expect(
      [...failure.querySelectorAll('sl-menu-item')].map((i) =>
        i.textContent!.trim()
      )
    ).to.deep.equal(['Hide from Home', 'Mark as handled for everyone']);
    const worker = question.querySelector('inbox-worker')!.shadowRoot!;
    worker.querySelector<HTMLElement>('[data-open]')!.click();
    await waitUntil(() => worker.querySelector('sl-textarea'));
    const field = worker.querySelector('sl-textarea')!;
    field.value = 'main';
    field.dispatchEvent(new CustomEvent('sl-input'));
    await waitUntil(
      () =>
        !worker.querySelector<HTMLElement & { disabled: boolean }>(
          '[data-send]'
        )!.disabled
    );
    worker.querySelector<HTMLElement>('[data-send]')!.click();
    await waitUntil(() => root.querySelector('.settled'));
    const settled = root.querySelector('.settled')!;
    expect(settled.textContent).to.contain(
      'Answer sent to the session that started this work.'
    );
    expect(settled.querySelector('a')!.textContent).to.equal('Open session');
  });

  it('names what a decision does next on the card and in the line it leaves (#3597)', async () => {
    let live: (message: unknown) => void = () => undefined;
    sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake((topic, callback) => {
        if (topic === 'approvals') live = callback;
        return () => undefined;
      });
    const held = {
      ...row(1),
      kind: 'approvals',
      id: 'approval:req-1',
      title: 'Example agent asks to run example_tool',
      asker: { state: 'ended', session_id: 'session-1', since: null },
      if_decided: {
        action: 'resume',
        session_id: 'session-1',
        name: 'docs',
        host: 'example-host',
        reason: 'The session that asked has ended and is resumed.',
        until: null,
        alternatives: [
          { action: 'hold', session_id: null, name: 'Record only' },
        ],
      },
      evidence: {
        request_id: 'req-1',
        agent: 'Example agent',
        tool: 'example_tool',
        arguments: {},
        arguments_complete: true,
        status: 'pending',
        can_approve: true,
        high_risk: false,
      },
    } as unknown as InboxRow;
    const posts: Array<Record<string, unknown>> = [];
    (window.fetch as sinon.SinonStub).callsFake(async (input, init) => {
      const url = String(input);
      if (url.includes('/inbox/count'))
        return json({
          waiting: 1,
          decided: 0,
          mine: 0,
          by_kind: { approvals: 1 },
        });
      if (init?.method === 'POST') {
        posts.push(JSON.parse(String(init.body)));
        return json({
          status: 'approved',
          rule_context: { caller_stopped_at: '2026-12-01T10:00:00Z' },
          continuation: {
            action: 'resume',
            session_id: 'session-1',
            name: 'docs',
            host: 'example-host',
            state: 'started',
            reason: null,
            fallback_from: [],
            until: null,
            command_id: 'command-1',
          },
        });
      }
      return json({ items: [held], next_cursor: null });
    });
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('inbox-decision'));
    const card = el.shadowRoot!.querySelector('inbox-decision')!.shadowRoot!;
    const labels = [...card.querySelectorAll('sl-button')]
      .map((b) => b.textContent!.trim())
      .filter(Boolean);
    expect(labels).to.deep.equal([
      'Reason…',
      'Deny and resume',
      'Approve and resume',
    ]);
    expect(card.querySelector('.said')!.textContent).to.contain(
      'Your decision resumes docs on example-host'
    );
    expect(card.querySelector('.said')!.textContent).not.to.contain(
      'will not run'
    );
    expect(
      card
        .querySelector('[data-next]')!
        .textContent!.replace(/\s+/g, ' ')
        .trim()
    ).to.equal(
      'docs on example-host · The session that asked has ended and is resumed.'
    );
    expect(card.querySelector('[data-ways]')).to.exist;
    [...card.querySelectorAll<HTMLElement>('sl-button')]
      .find((b) => b.textContent!.trim() === 'Approve and resume')!
      .click();
    const line = () =>
      el.shadowRoot!.querySelector('.settled')?.textContent ?? '';
    await waitUntil(() => line().includes('Resumed docs on example-host.'));
    expect(posts).to.deep.equal([{ approved: true, comment: null }]);
    expect(line()).to.contain(
      'Approved example_tool. Resumed docs on example-host.'
    );
    // Later news that the first call never ran does not rewrite what happened.
    live({
      type: 'approval_updated',
      approval_request_id: 'req-1',
      status: 'approved',
      tool_name: 'example_tool',
      rule_context: { caller_stopped_at: '2026-12-01T10:00:00Z' },
    });
    await el.updateComplete;
    expect(line()).not.to.contain('did not run');
  });

  it('names the flow that fails most, wherever the page ended', async () => {
    const failing = (i: number, count: number) => ({
      ...row(i),
      detail: 'Tool error. Check the run.',
      evidence: { flow_id: `flow-${i}`, flow: `Nightly sync ${i}`, count },
    });
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/count'))
        return json({ waiting: 12, decisions: 0, by_kind: { failures: 12 } });
      if (url.searchParams.get('kind') === 'failures')
        return json({
          items: [failing(1, 1), failing(2, 7)],
          next_cursor: null,
        });
      return json({
        items: [
          ...Array.from({ length: 9 }, (_, i) => row(i + 20)),
          failing(1, 1),
        ],
        next_cursor: 'more',
      });
    });
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('.trouble'));
    expect(
      el
        .shadowRoot!.querySelector('[data-trouble="flows"]')!
        .textContent!.replace(/\s+/g, ' ')
        .trim()
    ).to.equal(
      'Failing: Nightly sync 2 (tool error), Nightly sync 1 (tool error). Runs by cause'
    );
  });

  it('names notices separately from Home decisions', async () => {
    const request: InboxRow = {
      ...row(1),
      kind: 'approvals',
      id: 'approval:one',
      title: 'Review a refund',
      detail: 'Amount exceeds the limit',
      evidence: {
        request_id: 'one',
        agent: 'Example agent',
        tool: 'create_refund',
        can_approve: true,
        high_risk: false,
        arguments_complete: true,
        arguments: { amount: 240 },
        status: 'pending',
        votes: [],
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).endsWith('/inbox/count')
          ? { waiting: 4, decisions: 1, by_kind: { approvals: 1, failures: 3 } }
          : { items: [request, row(2), row(3), row(4)], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el).length > 0);
    expect(label(el)).to.equal('1 request needs your decision. 3 problems.');
    const settle = pendingDecision();
    await el.updateComplete;
    expect(label(el)).to.equal('No requests need your decision. 3 problems.');
    settle(true);
    await el.updateComplete;
    expect(label(el)).to.equal('1 request needs your decision. 3 problems.');
  });

  it('names handed steps and discoveries instead of claiming nothing waits', async () => {
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).endsWith('/inbox/count')
          ? {
              waiting: 4,
              decisions: 0,
              by_kind: { steps: 1, discoveries: 1, failures: 2 },
            }
          : {
              items: [
                row(1),
                {
                  ...row(2),
                  id: 'assignment:agents',
                  kind: 'steps',
                  title: 'Jane Doe handed you Onboard agents',
                  evidence: { step: 'agents', href: '/console/plan#agents' },
                },
              ],
              next_cursor: null,
            }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el).length > 0);
    expect(label(el)).to.equal(
      '1 plan step was handed to you. 1 new or changed extension to review. 2 problems.'
    );
    // A person waits for the step, so it stands before the notice.
    expect(
      el.shadowRoot!.querySelector('article[data-id]')!.getAttribute('data-id')
    ).to.equal('assignment:agents');
  });

  it('shows both counts and keeps Open Inbox in reach at 390px', async () => {
    await setViewport({ width: 390, height: 844 });
    await loadShoelaceTokens();
    document.body.style.margin = '0';
    const requests: InboxRow[] = [1, 2].map((id) => ({
      ...row(id),
      id: `question:${id}`,
      kind: 'questions',
      requested_at: '2026-01-01T10:00:00Z',
    }));
    const notices = [3, 4, 5].map((id) => ({
      ...row(id),
      requested_at: '2026-01-01T11:00:00Z',
    }));
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).endsWith('/inbox/count')
          ? { waiting: 5, decisions: 2, by_kind: { questions: 2, failures: 3 } }
          : {
              items: [notices[0], ...requests, ...notices.slice(1)],
              next_cursor: null,
            }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you
        style="width:calc(100vw - 2rem); margin-inline:auto; font:14px system-ui"
      ></inbox-needs-you>`
    );
    await waitUntil(
      () => label(el) === '2 requests need your decision. 3 problems.'
    );
    const root = el.shadowRoot!;
    const count = root.querySelector<HTMLElement>('.count')!;
    expect(count.scrollWidth).to.be.at.most(count.clientWidth);
    expect(document.documentElement.scrollWidth).to.equal(390);
    const link = root.querySelector<HTMLAnchorElement>('header a')!;
    expect(link.getBoundingClientRect().right).to.be.at.most(390);
    expect(link.getAttribute('href')).to.equal('/console/inbox');
    expect(
      [...root.querySelectorAll<HTMLElement>('.rows article')].map(
        (row) => row.dataset.id
      )
    ).to.deep.equal([requests[0].id, requests[1].id, notices[0].id]);
  });

  it('shows the same scoped count as the badge, through a pending decision', async () => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '3 of 5 waiting');
    expect(badge).to.equal(5);
    expect(el.shadowRoot!.querySelectorAll('article')).to.have.length(3);

    const settle = pendingDecision();
    await el.updateComplete;
    expect(badge).to.equal(4);
    expect(label(el)).to.equal('3 of 4 waiting');

    settle(true);
    await el.updateComplete;
    expect(badge).to.equal(5);
    expect(label(el)).to.equal('3 of 5 waiting');
  });

  it('shows the setup command on Home with the button that copies it', async () => {
    const agent = {
      ...row(1),
      title: 'Monitor',
      detail: 'Setup incomplete',
      id: 'agent:one',
      fingerprint: 'incomplete',
      evidence: {
        source: 'agent',
        agent_id: 'one',
        agent_kind: 'codex',
        onboarding_state: 'incomplete',
        can_manage: true,
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).endsWith('/inbox/count')
          ? {
              scope: 'one',
              waiting: 1,
              count: 0,
              decided: 0,
              mine: 0,
              by_kind: { failures: 1 },
            }
          : { scope: 'one', items: [agent], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('inbox-notice'));
    const body = el.shadowRoot!.querySelector('inbox-notice')!.shadowRoot!;
    // The command is on show beside its button, so nothing is copied unseen.
    expect(body.querySelector('.actions code')!.textContent).to.equal(
      "preloop agents onboard 'Monitor'"
    );
    expect(body.querySelector('sl-button')!.textContent!.trim()).to.equal(
      'Copy command'
    );
    expect(body.textContent).not.to.contain('Snooze');
    const links = [...body.querySelectorAll('a')];
    expect(links[0].getAttribute('href')).to.equal('/console/agents/one');
    // The title shares the line with the links: it is slotted into the head.
    const slot = body.querySelector(
      '.head slot[name="title"]'
    ) as HTMLSlotElement;
    expect(slot.assignedElements()[0].textContent).to.contain('Monitor');
    expect(badge).to.equal(1);
  });

  it('retains the partial count and pending adjustment on refresh', async () => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '3 of 5 waiting');
    const settle = pendingDecision();
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 7, partial: true, decided: 0, mine: 0, by_kind: {} }
          : { items: [row(1)], next_cursor: null }
      )
    );
    await el.load();
    await el.updateComplete;
    expect(badge).to.equal(6);
    expect(label(el)).to.equal('At least 6 waiting');
    settle(true);
    await el.updateComplete;
    expect(label(el)).to.equal('At least 7 waiting');
    setConsoleSession(null);
    await el.updateComplete;
    expect(label(el)).to.equal('');
    expect(badge).to.equal(0);
  });

  it('heads Open Inbox at the unfiltered Waiting tab', async () => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el));
    expect(
      el.shadowRoot!.querySelector('header a')!.getAttribute('href')
    ).to.equal('/console/inbox');
  });
  it('routes unfinished setup to the compact agent notice alongside other work', async () => {
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      if (String(input).includes('/inbox/count'))
        return json({
          waiting: 1,
          decided: 0,
          mine: 0,
          by_kind: { failures: 1 },
        });
      return json({
        items: [
          {
            ...row(1),
            title: 'Resume setup',
            evidence: { source: 'agent', agent_id: 'a1' },
          },
        ],
        next_cursor: null,
      });
    });
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '1 waiting');
    expect(
      el.shadowRoot!.querySelectorAll('inbox-notice[compact]')
    ).to.have.length(1);
    expect(el.shadowRoot!.querySelectorAll('article')).to.have.length(1);
  });

  it('gives a grouped failure one age, the one its sentence names', async () => {
    const newest = new Date(Date.now() - 45 * 60000).toISOString();
    const failing = {
      ...row(1),
      id: 'failure:f1:timeout',
      kind: 'failures' as const,
      title: 'Review flow failed 4 times',
      detail: 'Timed out',
      requested_at: new Date(Date.now() - 6 * 86400000).toISOString(),
      latest_at: newest,
      evidence: {
        flow_id: 'f1',
        flow: 'Review flow',
        cause: 'tool_error',
        count: 4,
        newest_at: newest,
        execution_id: 'run-1',
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 1, decided: 0, mine: 0, by_kind: { failures: 1 } }
          : { items: [failing], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('inbox-notice'));
    const notice = el.shadowRoot!.querySelector('inbox-notice')!;
    await notice.updateComplete;
    const ages = [
      el.shadowRoot!.querySelector('.title time')!,
      notice.shadowRoot!.querySelector('p.short time')!,
    ].map((time) => [time.getAttribute('datetime'), time.textContent!.trim()]);
    expect(ages[0]).to.deep.equal(ages[1]);
    expect(ages[0][0]).to.equal(newest);
  });

  it('says how many scheduled reports in a row failed and opens the last', async () => {
    const newest = new Date(Date.now() - 26 * 3600000).toISOString();
    const reason =
      'This Delivery Report could not finish because the runner could not ' +
      'store the setup file for 4 repositories (HTTP 403).';
    const failing = {
      ...row(1),
      id: 'failure:f1:scheduled_report',
      kind: 'failures' as const,
      title: 'Weekly Delivery Report failed 8 scheduled runs in a row',
      detail: reason,
      requested_at: new Date(Date.now() - 50 * 86400000).toISOString(),
      latest_at: newest,
      evidence: {
        flow_id: 'f1',
        flow: 'Weekly Delivery Report',
        cause: 'runner_error',
        count: 8,
        scheduled_streak: 8,
        newest_at: newest,
        execution_id: 'run-8',
        builtin: false,
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 1, decided: 0, mine: 0, by_kind: { failures: 1 } }
          : { items: [failing], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('inbox-notice'));
    const notice = el.shadowRoot!.querySelector('inbox-notice')!;
    await notice.updateComplete;
    const text = notice.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain(
      'Weekly Delivery Report failed on its last 8 scheduled runs in a row'
    );
    expect(text).to.contain(reason);
    expect(text).not.to.contain('last 7 days');
    // The failed runs list only reaches back seven days.
    expect(notice.shadowRoot!.querySelector('a[href*="/console/runs/run-8"]'))
      .to.exist;
  });

  it('dates the last failure from the failed request, independently of later activity', async () => {
    const old = new Date(Date.now() - 200 * 24 * 3600 * 1000).toISOString();
    const agent = {
      ...row(1),
      id: 'agent:two',
      title: 'Builder',
      requested_at: new Date().toISOString(),
      evidence: {
        source: 'agent',
        agent_id: 'two',
        agent_kind: 'codex',
        failed: 2,
        total: 9,
        started_at: new Date(Date.parse(old) - 3600000).toISOString(),
        last_failed_at: old,
        session_id: 's1',
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 1, decided: 0, mine: 0, by_kind: { failures: 1 } }
          : { items: [agent], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('inbox-notice'));
    const time = el.shadowRoot!.querySelector('.title time')!;
    expect(time.textContent).to.match(/^last failed /);
    expect(time.getAttribute('datetime')).to.equal(old);
    const notice = el.shadowRoot!.querySelector('inbox-notice')!;
    await notice.updateComplete;
    expect(
      notice
        .shadowRoot!.querySelector('p.short')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.contain('2 of 9 requests failed. Its last session started');
    expect(
      notice.shadowRoot!.querySelector('p.short time')?.getAttribute('datetime')
    ).to.equal(agent.evidence.started_at);
  });

  it('never dates a failure from the session or the queue timestamp', async () => {
    const old = '2020-01-01T00:00:00Z';
    const item = {
      ...row(1),
      requested_at: old,
      evidence: {
        source: 'agent',
        agent_id: 'monitor',
        failed: 1,
        total: 2,
        started_at: old,
      },
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 1, by_kind: { failures: 1 } }
          : { items: [item], next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '1 waiting');
    expect(el.shadowRoot!.querySelectorAll('.title time')).to.have.length(0);
  });

  it('reserves compact failure rows on first arrival before the page resolves', async () => {
    const counts = { waiting: 11, by_kind: { failures: 11 } };
    (window.fetch as sinon.SinonStub).callsFake(async () => json(counts));
    await readInboxCounts({});
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub).callsFake((input) =>
      String(input).includes('/inbox/count')
        ? Promise.resolve(json(counts))
        : page.promise
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await el.updateComplete;
    const reserved = el.shadowRoot!.querySelectorAll('article.agent').length;
    page.resolve(json({ items: [row(1)], next_cursor: null }));
    await waitUntil(() => label(el) === '1 of 11 waiting');
    expect(reserved).to.equal(3);
    expect(el.shadowRoot!.querySelectorAll('article.agent')).to.have.length(1);
  });

  // Wider letters stand in for the wider fonts of other systems.
  for (const [width, spacing] of [
    [320, 0],
    [320, 0.5],
    [390, 0],
    [390, 1],
  ])
    it(`keeps the late queue count clear and shows whole cards at ${width}, letters ${spacing}px apart`, async () => {
      await setViewport({ width, height: 844 });
      await loadShoelaceTokens();
      const counts = {
        waiting: 3,
        by_kind: { limits: 1, approvals: 1, failures: 1 },
      };
      const page = Promise.withResolvers<Response>();
      (window.fetch as sinon.SinonStub).callsFake((input) =>
        String(input).includes('/inbox/count')
          ? Promise.resolve(json(counts))
          : page.promise
      );
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you
          style="width:calc(100vw - 2rem);font:14px system-ui;letter-spacing:${spacing}px"
        ></inbox-needs-you>`
      );
      await waitUntil(() => badge === 3);
      await el.updateComplete;
      const root = el.shadowRoot!;
      const height = el.getBoundingClientRect().height;
      const header = root
        .querySelector('header')!
        .getBoundingClientRect().height;
      el.holdPlace();
      page.resolve(
        json({
          items: [
            {
              ...row(1),
              id: 'limit:price:example-model',
              kind: 'limits',
              title: 'Small model needs a price',
              evidence: { price_gap: true, requests: 34 },
            },
            {
              ...row(2),
              id: 'approval:r1',
              kind: 'approvals',
              title: 'Review worker asks to publish a change',
              deadline: new Date(Date.now() + 360000).toISOString(),
              evidence: {
                request_id: 'r1',
                status: 'pending',
                agent: 'Review worker',
                tool: 'publish_change',
                server: 'Example tools',
                rule: 'Review before publication',
                can_approve: true,
                high_risk: false,
                arguments_complete: true,
                arguments: {
                  project: 'Example project '.repeat(10),
                  revision: 42,
                },
              },
            },
            row(3),
          ],
          next_cursor: null,
        })
      );
      await waitUntil(() => root.querySelector('button.full'));
      const count = root.querySelector<HTMLElement>('.count')!;
      const all = root.querySelector<HTMLAnchorElement>('header a')!;
      const explanation = root
        .querySelector('inbox-decision')!
        .shadowRoot!.querySelector('.said')!;
      // Home shortens a long value; Review shows all of it (#3355).
      expect(explanation.textContent).to.include('…');
      expect(label(el)).to.equal('3 waiting');
      expect(count.scrollWidth).to.equal(count.clientWidth);
      expect(all.getAttribute('href')).to.equal('/console/inbox');
      expect(all.getBoundingClientRect().right).to.be.at.most(
        el.getBoundingClientRect().right
      );
      expect(
        root.querySelector('header')!.getBoundingClientRect().height
      ).to.equal(header);
      expect(el.getBoundingClientRect().height).to.equal(height);
      expectWholeCards(root);
      root.querySelector<HTMLButtonElement>('button.full')!.click();
      await waitUntil(
        () => root.activeElement === root.querySelector('article')
      );
      expect(root.querySelector('button.full')).to.equal(null);
      expect(root.querySelector('[data-beyond]')).to.equal(null);
      expect(root.querySelectorAll('article[data-id]')).to.have.length(3);
    });

  /** Every card on show is complete, and the line below counts the others. */
  function expectWholeCards(root: ShadowRoot): void {
    const more = root.querySelector<HTMLButtonElement>('button.full')!;
    const kept = root.querySelector('.kept-body')!.getBoundingClientRect();
    const cards = [...root.querySelectorAll<HTMLElement>('article[data-id]')];
    const shown = cards.filter(
      (card) => getComputedStyle(card).visibility === 'visible'
    );
    expect(shown.length).to.be.within(1, cards.length - 1);
    expect(
      shown[shown.length - 1].getBoundingClientRect().bottom
    ).to.be.at.most(kept.bottom + 1);
    const others = `${cards.length - shown.length} more`;
    expect(more.textContent!.trim()).to.equal(
      more.closest('header') ? others : `Show ${others}`
    );
    expect(more.ariaLabel ?? `Show ${others}`).to.equal(`Show ${others}`);
    const line = more.getBoundingClientRect();
    const end = root.querySelector('section')!.getBoundingClientRect().bottom;
    expect(kept.bottom).to.be.at.most(end + 1);
    if (more.closest('header')) {
      // One tall card leaves no height for a line under it.
      expect(shown).to.have.length(1);
      expect(end - kept.bottom).to.be.below(28);
      return;
    }
    expect(line.top).to.be.at.least(kept.bottom - 1);
    expect(line.bottom).to.be.at.most(end + 1);
    expect(line.height).to.be.at.least(24);
  }

  /** Three requests of one height, late in a place that is `height` tall. */
  async function lateRequests(height: number): Promise<InboxNeedsYou> {
    await setViewport({ width: 1440, height: 900 });
    await loadShoelaceTokens();
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub).callsFake((input) =>
      String(input).includes('/inbox/count')
        ? Promise.resolve(json({ waiting: 3, by_kind: { failures: 3 } }))
        : page.promise
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you style="width:1100px"></inbox-needs-you>`
    );
    await waitUntil(() => badge === 3);
    el.holdPlace();
    (el as unknown as { place: number }).place = height;
    page.resolve(json({ items: [row(1), row(2), row(3)], next_cursor: null }));
    await waitUntil(() => el.shadowRoot!.querySelector('button.full'));
    return el;
  }

  it('calls notices Problems, without amber, when nothing asks for an answer', async () => {
    const head = async (decisions: number) => {
      const failures = 3 - decisions;
      (window.fetch as sinon.SinonStub).callsFake(async (input) =>
        json(
          String(input).includes('/inbox/count')
            ? {
                waiting: 3,
                decisions,
                by_kind: { failures, approvals: decisions },
              }
            : { items: [row(1), row(2), row(3)], next_cursor: null }
        )
      );
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => el.shadowRoot!.querySelector('#needs-you'));
      await waitUntil(() => el['decisions'] === decisions);
      await el.updateComplete;
      const header = el.shadowRoot!.querySelector('header')!;
      const found = [
        header.querySelector('h2')!.textContent!.trim(),
        header.classList.contains('notices'),
        el.shadowRoot!.querySelectorAll('article[data-id]').length,
      ];
      el.remove();
      return found;
    };
    expect(await head(0)).to.deep.equal(['Problems', true, 3]);
    expect(await head(1)).to.deep.equal(['Needs you', false, 3]);
  });

  it('leaves out the card that would be cut and counts it', async () => {
    const probe = await lateRequests(90);
    const one = probe
      .shadowRoot!.querySelector('article')!
      .getBoundingClientRect().height;
    const head = probe
      .shadowRoot!.querySelector('header')!
      .getBoundingClientRect().height;
    probe.remove();
    // Room for two cards and a half.
    const el = await lateRequests(Math.round(head + one * 2.5 + 28));
    await waitUntil(
      () =>
        el.shadowRoot!.querySelector('.more')?.textContent?.trim() ===
        'Show 1 more'
    );
    expectWholeCards(el.shadowRoot!);
  });

  it('scrolls when not even the first card fits', async () => {
    const el = await lateRequests(60);
    const root = el.shadowRoot!;
    expect(root.querySelector('.more')).to.equal(null);
    expect(root.querySelector('[data-beyond]')).to.equal(null);
    const body = root.querySelector<HTMLElement>('.kept-body')!;
    const cue = root.querySelector<HTMLElement>('.scroll-cue')!;
    expect(body.tabIndex).to.equal(0);
    expect(getComputedStyle(cue).visibility).to.equal('visible');
    body.scrollTop = body.scrollHeight;
    await waitUntil(() => getComputedStyle(cue).visibility === 'hidden');
  });

  const reserveDiscoveries = async (width: number, waiting: number) => {
    // The viewport sizes the targets and the container positions them.
    // A wide host in the previous phone viewport still gets 44px targets.
    await setViewport({ width, height: 844 });
    await loadShoelaceTokens();
    document.body.style.margin = '0';
    const counts = { waiting, by_kind: { discoveries: waiting } };
    (window.fetch as sinon.SinonStub).callsFake(async () => json(counts));
    await readInboxCounts({});
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub).callsFake((input) =>
      String(input).includes('/inbox/count')
        ? Promise.resolve(json(counts))
        : page.promise
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await el.updateComplete;
    expect(window.innerWidth).to.equal(width);
    expect(el.getBoundingClientRect().width).to.equal(width);
    return { el, page };
  };

  for (const width of [358, 680, 1100])
    it(`reserves three discovery rows at their arrived height at ${width} px`, async () => {
      const discovery = (i: number): InboxRow =>
        ({
          ...row(i),
          id: `discovery:claude_code:skill:example-${i}`,
          kind: 'discoveries',
          title: `Example skill ${i} loaded on 3 devices`,
          evidence: {
            agent_kind: 'claude_code',
            extension_kind: 'skill',
            extension_id: `example-${i}`,
            name: `Example skill ${i}`,
            versions: ['1.0.3'],
            sources: ['Project settings'],
            devices: 3,
            people: 2,
            device_refs: ['Laptop A', 'Laptop B', 'Builder'],
            approval_state: 'unknown',
            effective_state: 'unknown',
            review_id: `r${i}`,
            last_seen_at: new Date().toISOString(),
          },
        }) as InboxRow;
      const { el, page } = await reserveDiscoveries(width, 3);
      const rows = () => [...el.shadowRoot!.querySelectorAll('article')];
      const reserved = rows().map((a) => a.getBoundingClientRect().height);
      expect(reserved).to.have.length(3);
      expect(rows().every((a) => a.classList.contains('discovery'))).to.equal(
        true
      );
      page.resolve(
        json({ items: [1, 2, 3].map(discovery), next_cursor: null })
      );
      await waitUntil(() => label(el) === '3 waiting');
      await new Promise(requestAnimationFrame);
      expect(el.getBoundingClientRect().width).to.equal(width);
      const arrived = rows().map((a) => a.getBoundingClientRect().height);
      expect(arrived).to.have.length(3);
      arrived.forEach((h, i) => {
        // The placeholder follows the row's own shape: no fixed tall block.
        expect(Math.abs(h - reserved[i]), `row ${i}`).to.be.below(24);
        expect(h).to.be.below(width < 640 ? 150 : 110);
      });
    });

  for (const width of [358, 680, 1100])
    it(`stacks a discovery placeholder's fact lines like one paragraph at ${width} px`, async () => {
      const { el, page } = await reserveDiscoveries(width, 1);
      // The facts arrive as one wrapping line of text, with no space
      // between its lines: the bars that stand for them leave none either.
      const lines = [
        ...el.shadowRoot!.querySelectorAll('article.discovery span.line'),
      ]
        .map((line) => line.getBoundingClientRect())
        .filter((box) => box.height > 0);
      expect(lines.length).to.be.at.least(2);
      for (let i = 1; i < lines.length; i++)
        expect(lines[i].top - lines[i - 1].bottom).to.be.closeTo(0, 0.01);
      page.resolve(json({ items: [], next_cursor: null }));
    });

  it('reserves three compact rows that a later count leaves alone', async () => {
    const count = Promise.withResolvers<Response>();
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub).callsFake((input) =>
      String(input).includes('/inbox/count') ? count.promise : page.promise
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you
        style="display:block;width:780px"
      ></inbox-needs-you>`
    );
    await el.updateComplete;
    // No count yet: a compact three-row shape, not one row that the
    // count then triples.
    const rows = el.shadowRoot!.querySelectorAll('[data-skeleton-row]');
    expect(rows.length).to.equal(3);
    const unknown = el.getBoundingClientRect().height;
    count.resolve(json({ waiting: 3, by_kind: { discoveries: 3 } }));
    await new Promise((r) => setTimeout(r, 50));
    await el.updateComplete;
    // The count says how many, not how tall: no middle stop before the rows.
    expect(el.getBoundingClientRect().height).to.equal(unknown);
    expect(el.shadowRoot!.querySelectorAll('article.discovery')).to.have.length(
      0
    );
    page.resolve(json({ items: [], next_cursor: null }));
  });

  it('leaves no gap when the first count is zero and the page is pending', async () => {
    const count = Promise.withResolvers<Response>();
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub).callsFake((input) =>
      String(input).includes('/inbox/count') ? count.promise : page.promise
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await el.updateComplete;
    const estimating = el.hasAttribute('data-estimating');
    count.resolve(json({ waiting: 0, by_kind: {} }));
    await waitUntil(() => el.hidden);
    page.resolve(json({ items: [], next_cursor: null }));
    expect(estimating).to.equal(true);
    expect(el.hasAttribute('data-estimating')).to.equal(false);
    expect(el.getBoundingClientRect().height).to.equal(0);
  });

  it('remembers held calls by their own shape', async () => {
    const items = [1, 2].map((i) => ({
      ...row(i),
      id: 'approval:' + i,
      kind: 'approvals',
      evidence: {
        request_id: 'req-' + i,
        tool: 'example_write',
        status: 'pending',
        rule: i === 1 ? 'Review changes' : undefined,
      },
    }));
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      json(
        String(input).includes('/inbox/count')
          ? { waiting: 2, by_kind: { approvals: 2 } }
          : { items, next_cursor: null }
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(el) === '2 waiting');
    const stored = localStorage.getItem(
      'preloop.console.home.needs-you:p:a:one'
    );
    expect(JSON.parse(stored!)).to.deep.equal(['held', 'held']);
  });

  it('sizes the placeholder from the shapes of the last visit, without content', async () => {
    const first = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => label(first) === '3 of 5 waiting');
    const stored = Object.keys(localStorage).find((k) =>
      k.startsWith('preloop.console.home.needs-you:')
    )!;
    expect(JSON.parse(localStorage.getItem(stored)!)).to.deep.equal([
      'agent',
      'agent',
      'agent',
    ]);
    expect(localStorage.getItem(stored)).not.to.contain('Example');
    first.remove();
    // A cold arrival: a new read cache for the same person, account, scope.
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    // Reads stay in flight until the test ends and aborts them.
    (window.fetch as sinon.SinonStub).callsFake(
      (_input, init) =>
        new Promise((_, reject) =>
          (init as RequestInit | undefined)?.signal?.addEventListener(
            'abort',
            () => reject(new DOMException('Aborted', 'AbortError'))
          )
        )
    );
    const second = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    const rows = second.shadowRoot!.querySelectorAll('[data-skeleton-row]');
    expect([...rows].map((r) => r.className)).to.deep.equal([
      'agent',
      'agent',
      'agent',
    ]);
  });

  it('reserves the measured rows of the last visit at the same width only', async () => {
    const long = (i: number): InboxRow => ({
      ...row(i),
      title: `Example flow ${i} failed `.repeat(12),
    });
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      String(input).includes('/inbox/count')
        ? json({ waiting: 3, decided: 0, mine: 0, by_kind: {} })
        : json({ items: [1, 2, 3].map(long), next_cursor: null })
    );
    const first = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you
        style="display:block;width:680px"
      ></inbox-needs-you>`
    );
    await waitUntil(() => label(first) === '3 waiting');
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
    const rows = (el: InboxNeedsYou) =>
      [...el.shadowRoot!.querySelectorAll('.rows > article')].map((a) =>
        Math.round(a.getBoundingClientRect().height)
      );
    const arrived = rows(first);
    const stored = Object.keys(localStorage)
      .filter((k) => k.startsWith('preloop.console.home.needs-you'))
      .map((k) => localStorage.getItem(k))
      .join();
    expect(stored).not.to.contain('Example');
    first.remove();
    const pending = () =>
      (window.fetch as sinon.SinonStub).callsFake(
        (_input, init) =>
          new Promise((_, reject) =>
            (init as RequestInit | undefined)?.signal?.addEventListener(
              'abort',
              () => reject(new DOMException('Aborted', 'AbortError'))
            )
          )
      );
    const cold = () =>
      setConsoleSession({
        enabled: true,
        permissions: [],
        cache: new ConsoleReadCache({
          scope: 'one',
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          accessRevision: '1',
        }),
      });
    cold();
    pending();
    const same = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you
        style="display:block;width:680px"
      ></inbox-needs-you>`
    );
    await same.updateComplete;
    expect(rows(same)).to.deep.equal(arrived);
    // Measured at this width: the placeholder is the real height already,
    // so what sits below it is safe to use before the rows arrive.
    expect(same.sized).to.equal(true);
    same.remove();
    cold();
    const other = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you
        style="display:block;width:1100px"
      ></inbox-needs-you>`
    );
    await other.updateComplete;
    // Another width wraps differently: fall back to the shapes.
    expect(rows(other)).not.to.deep.equal(arrived);
    expect(other.sized).to.equal(false);
  });
});

describe('Needs you arrival', () => {
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    resetInboxCountForTest();
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
  });

  it('shows the rows with the shell count while its own count read is slow', async () => {
    const counts = {
      scope: 'one',
      waiting: 4,
      decided: 0,
      mine: 0,
      by_kind: {},
    };
    // The shell's count read has published the badge.
    sinon.stub(window, 'fetch').callsFake(async () => json(counts));
    await readInboxCounts({});
    currentConsoleSession()!.cache.invalidate('console.inbox.count');
    (window.fetch as sinon.SinonStub).callsFake((input, init) =>
      String(input).includes('/inbox/count')
        ? new Promise((_, reject) =>
            (init as RequestInit | undefined)?.signal?.addEventListener(
              'abort',
              () => reject(new DOMException('Aborted', 'AbortError'))
            )
          )
        : Promise.resolve(
            json({
              scope: 'one',
              items: [1, 2, 3, 4].map(row),
              next_cursor: null,
            })
          )
    );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(
      () =>
        el.shadowRoot!.querySelector('.count')?.textContent === '3 of 4 waiting'
    );
    expect(el.shadowRoot!.querySelectorAll('article[data-id]')).to.have.length(
      3
    );
  });
});

describe('Needs you after refused access', () => {
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    resetInboxCountForTest();
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
  });

  it('forgets the saved shapes so no placeholder follows', async () => {
    localStorage.setItem(
      'preloop.console.home.needs-you:p:a:one',
      JSON.stringify(['agent'])
    );
    localStorage.setItem(
      'preloop.console.home.needs-you:p:a:one:size',
      JSON.stringify({ w: 800, rows: [['agent', 72]] })
    );
    // The account changed under the read: the reader refuses it as a 403.
    sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        json({ scope: 'other', waiting: 1, items: [], next_cursor: null })
      );
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(
      () =>
        localStorage.getItem('preloop.console.home.needs-you:p:a:one') === '[]'
    );
    await el.updateComplete;
    expect(!!el.shadowRoot!.querySelector('[data-skeleton-row]')).to.equal(
      false
    );
    expect(el.hidden).to.equal(true);
    expect(
      localStorage.getItem('preloop.console.home.needs-you:p:a:one:size')
    ).to.equal(null);
  });
});

describe('Needs you: hide and dismiss on Home', () => {
  let writes: { method: string; url: string; body: unknown }[];
  let failWrites: boolean;
  let failStatus: number;
  let dismissals: { item_id: string; fingerprint: string }[];
  let items: InboxRow[];
  let waiting: number;

  function session(permissions: string[], person = 'p'): void {
    setConsoleSession({
      enabled: true,
      permissions,
      cache: new ConsoleReadCache({
        scope: 'one',
        person,
        effectivePerson: person,
        account: 'a',
        accessRevision: '1',
      }),
    });
  }

  beforeEach(() => {
    writes = [];
    failWrites = false;
    failStatus = 500;
    dismissals = [];
    waiting = 5;
    items = [1, 2, 3, 4, 5].map(row);
    localStorage.setItem('accessToken', 'test-only');
    resetInboxCountForTest();
    session([]);
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const method = (init as RequestInit | undefined)?.method ?? 'GET';
      if (method !== 'GET') {
        writes.push({
          method,
          url: url.pathname,
          body: JSON.parse(String((init as RequestInit).body ?? 'null')),
        });
        if (failWrites) return new Response('{}', { status: failStatus });
        return json({});
      }
      if (url.pathname.endsWith('/attention/dismissals'))
        return json({ items: dismissals, total: dismissals.length });
      if (url.pathname.endsWith('/console/inbox/count'))
        return json({
          scope: 'one',
          waiting,
          decided: 0,
          mine: 0,
          by_kind: {},
        });
      return json({ scope: 'one', items, next_cursor: null });
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
  });

  const root = (el: InboxNeedsYou) => el.shadowRoot!;
  const ids = (el: InboxNeedsYou) =>
    [...root(el).querySelectorAll<HTMLElement>('article[data-id]')].map(
      (a) => a.dataset.id
    );
  const label = (el: InboxNeedsYou) =>
    root(el).querySelector('.count')?.textContent?.trim() ?? '';
  const hideButton = (el: InboxNeedsYou, id: string) =>
    root(el).querySelector<HTMLButtonElement>(
      `article[data-id="${id}"] button.hide`
    )!;
  const ready = async () => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => ids(el).length === 3);
    return el;
  };

  it('aligns More with Dismiss on the title line and preserves every Undo', async () => {
    session(['manage_agents']);
    await loadShoelaceTokens();
    items = items.map((item, i) => ({
      ...item,
      fingerprint: 'test-' + i,
      can_dismiss: true,
    }));
    const el = await ready();
    const dismiss = root(el).querySelector('inbox-dismiss')!;
    await dismiss.updateComplete;
    const center = (node: Element) => {
      const box = node.getBoundingClientRect();
      return box.top + box.height / 2;
    };
    expect(center(root(el).querySelector('.own')!)).to.be.closeTo(
      center(dismiss.shadowRoot!.querySelector('sl-button')!),
      1
    );
    for (const item of items.slice(0, 4)) {
      const article = root(el).querySelector(`article[data-id="${item.id}"]`)!;
      article.dispatchEvent(
        new CustomEvent('inbox-decided', {
          bubbles: true,
          detail: {
            id: item.id,
            text: 'Dismissed: ' + item.title,
            undo: async () => {},
          },
        })
      );
      await el.updateComplete;
    }
    expect(root(el).querySelectorAll('[data-settled] button')).to.have.length(
      4
    );
  });
  it('hides a routed item for this person only, keeps the count and backfills', async () => {
    const el = await ready();
    const first = items[0].id;
    expect(hideButton(el, first).textContent?.trim()).to.equal(
      'Hide from Home'
    );
    hideButton(el, first).click();
    await el.updateComplete;
    expect(ids(el)).to.deep.equal([items[1].id, items[2].id, items[3].id]);
    // Nothing was decided or cleared: the genuine count stays.
    expect(label(el)).to.equal('3 of 5 waiting · 1 hidden from Home');
    expect(writes).to.deep.equal([]);
    const status = root(el).querySelector('[role="status"].receipt');
    expect(status?.textContent).to.contain('still waiting in Inbox');
    // Focus moves to the row that took its place.
    expect(root(el).activeElement?.getAttribute('data-id')).to.equal(
      items[1].id
    );

    root(el).querySelector<HTMLButtonElement>('.receipt button')!.click();
    await el.updateComplete;
    expect(ids(el)).to.deep.equal([items[0].id, items[1].id, items[2].id]);
    expect(label(el)).to.equal('3 of 5 waiting');
  });

  it('keeps the strip and the count when every waiting item is hidden', async () => {
    const el = await ready();
    for (let i = 0; i < 5; i++) {
      const next = ids(el)[0]!;
      hideButton(el, next).click();
      await el.updateComplete;
      if (i < 2) expect(ids(el)).to.have.length(3);
    }
    expect(ids(el)).to.deep.equal([]);
    expect(el.hidden).to.equal(false);
    expect(label(el)).to.equal('5 waiting · all hidden from Home');
    const show = root(el).querySelector<HTMLButtonElement>('button.show')!;
    expect(root(el).activeElement).to.equal(show);
    show.click();
    await el.updateComplete;
    expect(ids(el)).to.have.length(3);
    expect(label(el)).to.equal('3 of 5 waiting');
  });

  it('hides a held call from its More menu, with no second control', async () => {
    items[0] = {
      ...items[0],
      id: 'approval:r1',
      kind: 'approvals',
      eligible: true,
      state: 'waiting',
      evidence: {
        request_id: 'r1',
        status: 'pending',
        tool: 'publish_change',
        agent: 'Review worker',
        can_approve: true,
        high_risk: false,
        arguments_complete: true,
        arguments: {},
      },
    };
    const el = await ready();
    expect(hideButton(el, 'approval:r1')).to.equal(null);
    const body = root(el).querySelector(
      'article[data-id="approval:r1"] inbox-decision'
    )!;
    body.shadowRoot!.querySelector<HTMLElement>('[value="hide"]')!.click();
    await el.updateComplete;
    expect(ids(el)).not.to.contain('approval:r1');
    expect(writes).to.deep.equal([]);
  });

  it('keeps a hide per person and brings the item back when it changes', async () => {
    let el = await ready();
    hideButton(el, items[0].id).click();
    await el.updateComplete;
    el.remove();

    // The same person, same revision: still hidden after a reload.
    el = await ready();
    expect(ids(el)).not.to.include(items[0].id);
    el.remove();

    // Another person in the same account sees it.
    session([], 'q');
    el = await ready();
    expect(ids(el)[0]).to.equal(items[0].id);
    el.remove();

    // A material change (new revision) shows it again to the first person.
    session([], 'p');
    items = [{ ...items[0], revision: '2' }, ...items.slice(1)];
    el = await ready();
    expect(ids(el)[0]).to.equal(items[0].id);
  });

  it('never offers Dismiss on a decision, and hiding one writes nothing', async () => {
    session(['manage_agents']);
    items = [
      {
        ...row(1),
        id: 'approval:r1',
        kind: 'approvals',
        title: 'Example worker asks to publish',
        fingerprint: null,
      },
      ...[2, 3].map(row),
    ];
    waiting = 3;
    const el = await ready();
    const article = root(el).querySelector('article[data-id="approval:r1"]')!;
    expect(article.querySelector('.dismiss')).to.equal(null);
    expect(hideButton(el, 'approval:r1').title).to.contain('stays in Inbox');
    hideButton(el, 'approval:r1').click();
    await el.updateComplete;
    expect(writes).to.deep.equal([]);
    expect(label(el)).to.equal('2 of 3 waiting · 1 hidden from Home');
  });

  it('dismisses a notice with the Inbox reasons, then rolls back if the write fails', async () => {
    session(['manage_agents']);
    items = [
      { ...row(1), fingerprint: 'fp-1' },
      { ...row(2), fingerprint: 'fp-2' },
      row(3),
      row(4),
    ];
    waiting = 4;
    const el = await ready();
    const dismiss = (id: string, reason: string) =>
      root(el)
        .querySelector(`article[data-id="${id}"] .dismiss sl-menu`)!
        .dispatchEvent(
          new CustomEvent('sl-select', {
            detail: { item: { value: reason } },
          })
        );
    expect(hideButton(el, items[0].id)).to.equal(null);

    dismiss(items[0].id, 'snoozed');
    await el.updateComplete;
    expect(ids(el)).to.deep.equal([items[1].id, items[2].id, items[3].id]);
    await waitUntil(() => writes.length === 1);
    expect(writes[0].method).to.equal('PUT');
    expect(writes[0].url).to.contain(
      '/attention/dismissals/' + encodeURIComponent(items[0].id)
    );
    expect(writes[0].body).to.deep.equal({
      fingerprint: '*',
      reason: 'snoozed',
      snooze_days: 7,
    });
    expect(root(el).querySelector('.receipt')?.textContent).to.contain(
      'hidden for everyone for 7 days'
    );

    failWrites = true;
    failStatus = 403;
    dismiss(items[1].id, 'expected');
    await el.updateComplete;
    expect(ids(el)).not.to.include(items[1].id);
    await waitUntil(() => ids(el).includes(items[1].id));
    expect(root(el).querySelector('[role="alert"]')?.textContent).to.contain(
      'Could not dismiss this notice. Nothing was changed.'
    );
    expect(root(el).activeElement?.getAttribute('data-id')).to.equal(
      items[1].id
    );
  });

  const notices = () => {
    session(['manage_agents']);
    items = [
      { ...row(1), fingerprint: 'fp-1' },
      { ...row(2), fingerprint: 'fp-2' },
      row(3),
      row(4),
    ];
    waiting = 4;
  };
  const pick = (el: InboxNeedsYou, id: string, value: string) =>
    root(el)
      .querySelector(`article[data-id="${id}"] .dismiss sl-menu`)!
      .dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: { value } } })
      );

  for (const width of [390, 1280]) {
    it(`says who an account dismissal affects before any choice at ${width} px`, async () => {
      await setViewport({ width, height: 900 });
      notices();
      const el = await fixture<InboxNeedsYou>(
        html`<div style=${`width:${width}px`}>
          <inbox-needs-you></inbox-needs-you>
        </div>`
      ).then((d) => d.querySelector<InboxNeedsYou>('inbox-needs-you')!);
      await waitUntil(() => ids(el).length === 3);
      const article = root(el).querySelector(
        `article[data-id="${items[0].id}"]`
      )!;
      const trigger = article.querySelector<HTMLButtonElement>(
        '.dismiss button[slot="trigger"]'
      )!;
      // No generic "Dismiss": the trigger names both scopes.
      expect(trigger.getAttribute('aria-label')).to.equal(
        `Hide or dismiss: ${items[0].title}`
      );
      const menu = article.querySelector('sl-menu')!;
      const labels = [...menu.querySelectorAll('sl-menu-label')].map((l) =>
        l.textContent?.trim()
      );
      expect(labels).to.deep.equal(['Only you', 'Everyone in this account']);
      const note = menu.querySelector<HTMLElement>('.scope-note')!;
      expect(note.textContent).to.contain('for every member');
      expect(
        [...menu.querySelectorAll('sl-menu-item')].map((i) =>
          i.textContent!.trim()
        )
      ).to.deep.equal([
        'Hide from Home',
        'This is expected, do not tell me again',
        'Remind me in 7 days',
        'I fixed it, tell me if it returns',
      ]);
      expect(getComputedStyle(note).display).not.to.equal('none');
      // The whole note is readable: it wraps instead of being clipped.
      trigger.click();
      await waitUntil(() => note.getBoundingClientRect().width > 0);
      expect(note.scrollWidth).to.be.at.most(note.clientWidth + 1);
      expect(menu.getBoundingClientRect().right).to.be.at.most(
        window.innerWidth
      );
      expect(note.getBoundingClientRect().right).to.be.at.most(
        menu.getBoundingClientRect().right + 0.5
      );
      // The personal choice comes first and is offered beside the account one.
      const values = [...menu.querySelectorAll('sl-menu-item')].map((i) =>
        i.getAttribute('value')
      );
      expect(values).to.deep.equal(['hide', 'expected', 'snoozed', 'fixed']);
      // The control stays inside the row on phones: one 44 px corner target.
      const t = trigger.getBoundingClientRect();
      const a = article.getBoundingClientRect();
      expect(t.right).to.be.at.most(a.right + 0.5);
      if (width === 390) expect(Math.round(t.height)).to.equal(44);
    });
  }

  it('sets every notice on the same two columns, with its links at the right edge', async () => {
    await setViewport({ width: 1440, height: 900 });
    notices();
    items[1] = {
      ...items[1],
      title: 'A much longer notice title about an example flow that failed',
      detail: 'A longer sentence about what happened and what to do. '.repeat(
        3
      ),
    };
    const el = await fixture<InboxNeedsYou>(
      html`<div style="width:1144px">
        <inbox-needs-you></inbox-needs-you>
      </div>`
    ).then((d) => d.querySelector<InboxNeedsYou>('inbox-needs-you')!);
    await waitUntil(() => ids(el).length === 3);
    await waitUntil(
      () =>
        root(el).querySelectorAll('inbox-notice').length === 3 &&
        [...root(el).querySelectorAll('inbox-notice')].every((n) =>
          n.shadowRoot?.querySelector('.head p.short')
        )
    );
    const box = (e: Element) => e.getBoundingClientRect();
    const rows = [...root(el).querySelectorAll('inbox-notice')].map((n) => ({
      title: box(n.querySelector('.title')!),
      text: box(n.shadowRoot!.querySelector('p.short')!),
      links: box(n.shadowRoot!.querySelector('.actions')!),
      hide: box(n.querySelector('.mine button')!),
    }));
    for (const r of rows) {
      expect(r.text.left).to.be.closeTo(r.title.left, 1);
      expect(r.text.top).to.be.at.least(r.title.bottom - 1);
      expect(r.links.left).to.be.greaterThan(r.title.right);
      expect(r.hide.right).to.be.closeTo(rows[0].hide.right, 1);
      expect(r.hide.left).to.be.at.least(r.links.left - 1);
    }
  });

  it('keeps the count readable on a phone beside Show hidden and Open Inbox', async () => {
    await setViewport({ width: 390, height: 844 });
    notices();
    const el = await fixture<InboxNeedsYou>(
      html`<div style="width:358px">
        <inbox-needs-you></inbox-needs-you>
      </div>`
    ).then((d) => d.querySelector<InboxNeedsYou>('inbox-needs-you')!);
    await waitUntil(() => ids(el).length === 3);
    el['hide'](items[0]);
    await waitUntil(() => root(el).querySelector('header .show'));
    const count = root(el).querySelector('header .count')!;
    expect(count.getBoundingClientRect().height).to.be.below(48);
    await setViewport({ width: 1440, height: 900 });
  });

  it('hides a dismissible notice for this person only, writing nothing', async () => {
    notices();
    const el = await ready();
    pick(el, items[0].id, 'hide');
    await el.updateComplete;
    expect(ids(el)).not.to.include(items[0].id);
    expect(label(el)).to.equal('3 of 4 waiting · 1 hidden from Home');
    await new Promise((r) => setTimeout(r, 50));
    expect(writes).to.deep.equal([]);
    expect(root(el).querySelector('.receipt')?.textContent).to.contain(
      'Hidden from Home for you'
    );
  });

  it('names the account in the dismissal receipt', async () => {
    notices();
    const el = await ready();
    pick(el, items[0].id, 'expected');
    await waitUntil(() => writes.length === 1);
    await el.updateComplete;
    expect(root(el).querySelector('.receipt')?.textContent).to.contain(
      'marked as expected for everyone'
    );
  });

  it('rechecks the account before writing and skips an already dismissed notice', async () => {
    notices();
    const el = await ready();
    dismissals = [{ item_id: items[0].id, fingerprint: 'fp-1' }];
    pick(el, items[0].id, 'fixed');
    await waitUntil(() =>
      root(el).querySelector('.receipt')?.textContent?.includes('Already')
    );
    expect(writes).to.deep.equal([]);
  });

  it('answers the $0 question on Home, keeps the result line and takes it back', async () => {
    session(['manage_agents', 'edit_ai_models']);
    items = [
      {
        ...row(1),
        id: 'pricing:zero-priced:tiny-model',
        kind: 'limits',
        title: 'tiny-model costs $0',
        fingerprint: 'zero:tiny-model',
        evidence: {
          source: 'zero_price',
          model: 'tiny-model',
          requests: 12,
          can_accept: true,
          can_set_price: true,
        },
      },
      row(2),
      row(3),
    ];
    waiting = 3;
    const el = await ready();
    const notice = root(el).querySelector(
      'article[data-id="pricing:zero-priced:tiny-model"] inbox-notice'
    )!;
    const buttons = [
      ...notice.shadowRoot!.querySelectorAll<HTMLElement>('sl-button'),
    ];
    expect(buttons.map((b) => b.textContent!.trim())).to.deep.equal([
      'Yes, it is free',
      'No, set a price',
    ]);
    buttons[0].click();
    await waitUntil(() => writes.length === 1);
    expect(writes[0].body).to.deep.equal({
      fingerprint: 'zero:tiny-model',
      reason: 'expected',
    });
    expect(root(el).querySelector('.receipt')!.textContent).to.contain(
      'tiny-model is free. You will not be asked about it again.'
    );
    await new Promise((r) => setTimeout(r, 0));
    root(el).querySelector<HTMLButtonElement>('.receipt button')!.click();
    await waitUntil(() => writes.length === 2);
    expect(writes[1].method).to.equal('DELETE');
  });

  it('says the outcome is unknown after a server error and never resends', async () => {
    notices();
    const el = await ready();
    failWrites = true;
    failStatus = 502;
    pick(el, items[0].id, 'expected');
    await waitUntil(() =>
      root(el)
        .querySelector('[role="alert"]')
        ?.textContent?.includes('Could not confirm the dismissal')
    );
    expect(
      root(el).querySelector('[role="alert"]')?.textContent
    ).not.to.contain('back in the list');
    // The read answers (the server still lists it), so it shows again.
    await waitUntil(() => ids(el).includes(items[0].id));
    await new Promise((r) => setTimeout(r, 100));
    expect(writes).to.have.length(1);
  });

  it('skips the count-only reshape when the rows follow close behind', async () => {
    let releaseCount!: () => void;
    let releasePage!: () => void;
    const countGate = new Promise<void>((r) => (releaseCount = r));
    const pageGate = new Promise<void>((r) => (releasePage = r));
    items = [1].map(row);
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/count')) {
        await countGate;
        return json({
          scope: 'one',
          waiting: 1,
          decided: 0,
          mine: 0,
          by_kind: { discoveries: 1 },
        });
      }
      await pageGate;
      return json({ scope: 'one', items, next_cursor: null });
    });
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    const skeleton = () =>
      [...root(el).querySelectorAll('[data-skeleton-row]')].map(
        (a) => a.className
      );
    await el.updateComplete;
    expect(skeleton()).to.deep.equal(['agent', 'agent', 'agent']);
    const seen: string[][] = [];
    const watch = new MutationObserver(() => seen.push(skeleton()));
    watch.observe(root(el), {
      subtree: true,
      childList: true,
      attributes: true,
    });
    releaseCount();
    await new Promise((r) => setTimeout(r, 30));
    releasePage();
    await waitUntil(() => ids(el).length === 1);
    watch.disconnect();
    // No placeholder shape other than the first and the rows themselves.
    expect(
      seen.filter((s) => s.length && s.join() !== 'agent,agent,agent')
    ).to.deep.equal([]);
  });

  // A count far ahead of the rows only says how many, not how tall: a
  // reshape from it is a middle stop the rows then correct. Hold the
  // placeholder and move once, to the rows.
  for (const order of ['count first', 'rows first'] as const)
    it(`moves once from the placeholder to the rows (${order}, slow)`, async () => {
      let releaseCount!: () => void;
      let releasePage!: () => void;
      const countGate = new Promise<void>((r) => (releaseCount = r));
      const pageGate = new Promise<void>((r) => (releasePage = r));
      items = [1, 2, 3].map(row);
      (window.fetch as sinon.SinonStub).callsFake(async (input) => {
        const url = new URL(String(input), location.origin);
        if (url.pathname.endsWith('/console/inbox/count')) {
          await countGate;
          return json({
            scope: 'one',
            waiting: 3,
            decided: 0,
            mine: 0,
            by_kind: { discoveries: 3 },
          });
        }
        await pageGate;
        return json({ scope: 'one', items, next_cursor: null });
      });
      const el = fixtureSync<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      const skeleton = () =>
        [...root(el).querySelectorAll('[data-skeleton-row]')]
          .map((a) => a.className)
          .join();
      await el.updateComplete;
      const seen = new Set<string>([skeleton()]);
      const watch = new MutationObserver(() => seen.add(skeleton()));
      watch.observe(root(el), {
        subtree: true,
        childList: true,
        attributes: true,
      });
      if (order === 'count first') releaseCount();
      else releasePage();
      await new Promise((r) => setTimeout(r, 450));
      expect(skeleton()).to.equal('agent,agent,agent');
      if (order === 'count first') releasePage();
      else releaseCount();
      await waitUntil(() => ids(el).length === 3);
      watch.disconnect();
      seen.delete('');
      expect([...seen]).to.deep.equal(['agent,agent,agent']);
    });

  it('still clears at once when the count is zero', async () => {
    let releasePage!: () => void;
    const pageGate = new Promise<void>((r) => (releasePage = r));
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/count'))
        return json({ scope: 'one', waiting: 0, decided: 0, mine: 0 });
      await pageGate;
      return json({ scope: 'one', items: [], next_cursor: null });
    });
    const el = fixtureSync<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.hidden, 'zero releases the placeholder');
    releasePage();
  });
});

describe('Needs you: many hidden items beyond the rows read', () => {
  let reads: string[];
  let all: InboxRow[];
  const key = 'preloop.console.home.needs-you:p:a:one:hidden';

  beforeEach(() => {
    reads = [];
    localStorage.setItem('accessToken', 'test-only');
    resetInboxCountForTest();
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    // 36 waiting: mixed failures and decisions, ten per page.
    all = Array.from({ length: 36 }, (_, i) =>
      i % 3
        ? row(i + 1)
        : ({
            ...row(i + 1),
            id: `approval:r${i + 1}`,
            kind: 'approvals',
          } as InboxRow)
    );
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if ((init as RequestInit | undefined)?.method)
        if ((init as RequestInit).method !== 'GET')
          throw new Error('no writes expected');
      if (url.pathname.endsWith('/console/inbox/count'))
        return json({
          scope: 'one',
          waiting: all.length,
          decided: 0,
          mine: 0,
          by_kind: {},
        });
      // The pool's own pages; the notices behind it are read apart.
      if (!url.searchParams.get('kind')) reads.push(url.search);
      const at = Number(url.searchParams.get('cursor') ?? 0);
      const next = at + 10 < all.length ? String(at + 10) : null;
      return json({
        scope: 'one',
        items: all.slice(at, at + 10),
        next_cursor: next,
      });
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    resetInboxCountForTest();
    sinon.restore();
    localStorage.clear();
  });

  it('makes no false all-hidden claim, reads at most three pages and restores every hide in one step', async () => {
    // The first 33 are hidden by this person; three are past the bounded read.
    localStorage.setItem(
      key,
      JSON.stringify(
        Object.fromEntries(all.slice(0, 33).map((r) => [r.id, '1']))
      )
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('.count'));
    expect(reads).to.have.length(3);
    const text = root.querySelector('.count')!.textContent!.trim();
    expect(text).to.equal('36 waiting · 30 hidden from Home');
    expect(text).not.to.contain('all');
    expect(root.querySelector('.rest')?.textContent).to.contain(
      'further down the Inbox'
    );
    expect(
      root.querySelector<HTMLAnchorElement>('.rest a')!.getAttribute('href')
    ).to.equal('/console/inbox');

    reads = [];
    root.querySelector<HTMLButtonElement>('button.show')!.click();
    await waitUntil(
      () => root.querySelectorAll('article[data-id]').length === 3
    );
    // Every hide is gone, including those never read here.
    expect(localStorage.getItem(key)).to.equal(null);
    expect(root.querySelector('.count')!.textContent!.trim()).to.equal(
      '3 of 36 waiting'
    );
    expect(reads.length).to.be.at.most(1);
    await waitUntil(
      () => root.activeElement?.getAttribute('data-id') === all[0].id
    );
  });

  it('claims all hidden only when the whole queue was read', async () => {
    all = all.slice(0, 8);
    localStorage.setItem(
      key,
      JSON.stringify(Object.fromEntries(all.map((r) => [r.id, '1'])))
    );
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.count'));
    expect(
      el.shadowRoot!.querySelector('.count')!.textContent!.trim()
    ).to.equal('8 waiting · all hidden from Home');
    expect(el.shadowRoot!.querySelector('.rest')).to.equal(null);
  });
});

describe('Needs you: a saved read that the refresh changes', () => {
  let items: InboxRow[];
  let waiting: number;
  let gate: Promise<void>;
  let open: () => void;
  let writes: string[];
  let countGate: Promise<void>;
  const approval: InboxRow = {
    ...row(1),
    id: 'approval:r1',
    kind: 'approvals',
    title: 'Review worker asks to publish a change',
    evidence: {
      request_id: 'r1',
      status: 'pending',
      tool: 'publish_change',
      agent: 'Review worker',
      can_approve: true,
      high_risk: false,
      arguments_complete: true,
      arguments: { project: 'Restricted project' },
    },
  };

  beforeEach(async () => {
    await loadShoelaceTokens();
    countGate = Promise.resolve();
    localStorage.setItem('accessToken', 'test-only');
    resetInboxCountForTest();
    setConsoleSession({
      enabled: true,
      permissions: ['view_approvals', 'decide_approvals'],
      cache: new ConsoleReadCache({
        scope: 'warm',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    items = [1, 2, 3].map(row);
    waiting = 3;
    writes = [];
    gate = Promise.resolve();
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const method = (init as RequestInit | undefined)?.method ?? 'GET';
      if (method !== 'GET') {
        writes.push(method);
        return new Response('{}', { status: 403 });
      }
      await gate;
      if (url.pathname.endsWith('/console/inbox/count')) {
        await countGate;
        return json({ waiting, decided: 0, mine: 0, by_kind: {} });
      }
      return json({ items, next_cursor: null });
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    resetInboxCountForTest();
    setUndoWindowForTest(0);
    sinon.restore();
    localStorage.clear();
  });

  const ids = (el: InboxNeedsYou) =>
    [...el.shadowRoot!.querySelectorAll('article[data-id]')].map((a) =>
      a.getAttribute('data-id')
    );

  /** First visit settles; the second paints the saved read at once. */
  const revisit = async (): Promise<InboxNeedsYou> => {
    const first = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => ids(first).length === items.length);
    first.remove();
    gate = new Promise((resolve) => (open = resolve));
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('article[data-id]'));
    // Somebody uses the page, so nothing may move under the pointer yet.
    window.dispatchEvent(new Event('pointermove'));
    return el;
  };

  for (const width of [390, 820, 1280, 1440])
    it(`blanks dropped rows and holds the new one for Show latest at ${width}`, async () => {
      await setViewport({ width, height: 900 });
      const el = await revisit();
      const tops = [...el.shadowRoot!.querySelectorAll('article')].map(
        (a) => a.getBoundingClientRect().top
      );
      const height = el.getBoundingClientRect().height;
      // Row 2 was decided elsewhere and row 3 was revised. The new approval
      // moves to the start when the person asks to see the latest rows.
      items = [
        items[0],
        {
          ...approval,
          id: 'approval:new',
          kind: 'approvals',
          title: 'Example worker asks to publish',
          evidence: { ...approval.evidence, request_id: 'new' },
        } as InboxRow,
        { ...row(3), revision: '2' },
      ];
      open();
      await waitUntil(() => el.shadowRoot!.querySelector('button.latest'));
      await el.updateComplete;
      const root = el.shadowRoot!;
      // The same notice with newer facts updates in place.
      expect(ids(el)).to.deep.equal([
        'failure:flow-1:tool_error',
        'failure:flow-3:tool_error',
      ]);
      const stale = [...root.querySelectorAll<HTMLElement>('article.stale')];
      expect(stale).to.have.length(1);
      for (const a of stale) {
        expect(a.inert).to.equal(true);
        expect(a.textContent).not.to.include('Example flow');
        expect(a.querySelector('button, a')).to.equal(null);
      }
      expect(root.querySelector('inbox-decision')).to.equal(null);
      // Nothing moved: the same rows' tops and the same strip height.
      expect(
        [...root.querySelectorAll('article')].map(
          (a) => a.getBoundingClientRect().top
        )
      ).to.deep.equal(tops);
      expect(el.getBoundingClientRect().height).to.equal(height);
      root.querySelector<HTMLButtonElement>('button.latest')!.click();
      await el.updateComplete;
      expect(ids(el)).to.deep.equal([
        'approval:new',
        'failure:flow-1:tool_error',
        'failure:flow-3:tool_error',
      ]);
      await waitUntil(() => root.activeElement?.getAttribute('data-id'));
      expect(root.activeElement!.getAttribute('data-id')).to.equal(
        'approval:new'
      );
      expect(writes).to.deep.equal([]);
    });

  it('closes the space of rows that went away once the page is left alone', async () => {
    const el = await revisit();
    const root = el.shadowRoot!;
    const height = el.getBoundingClientRect().height;
    // Every row was decided or dismissed elsewhere, and another one waits.
    items = [row(4)];
    open();
    await waitUntil(() => root.querySelectorAll('article.stale').length === 3);
    expect(el.getBoundingClientRect().height).to.equal(height);
    root.querySelector<HTMLElement>('button.latest')!.focus();
    await waitUntil(() => !root.querySelector('article.stale'), undefined, {
      timeout: 4000,
    });
    expect(ids(el)).to.deep.equal(['failure:flow-4:tool_error']);
    expect(root.querySelector('button.latest')).to.equal(null);
    expect(el.getBoundingClientRect().height).to.be.lessThan(height);
    // The focused control went away with the space: its row takes the focus.
    await waitUntil(() => root.activeElement?.hasAttribute('data-id'));
  });

  it('still closes the space after an approval was undone', async () => {
    setUndoWindowForTest(5000);
    items = [approval, row(2), row(3)];
    const el = await revisit();
    const root = el.shadowRoot!;
    const decision = root.querySelector('inbox-decision')!.shadowRoot!;
    await waitUntil(() => decision.querySelector('sl-button'));
    [...decision.querySelectorAll<HTMLElement>('sl-button')]
      .find((button) => button.textContent!.trim() === 'Approve')!
      .click();
    await waitUntil(() => decision.querySelector('[data-undo]'));
    decision.querySelector<HTMLElement>('[data-undo]')!.click();
    await waitUntil(() => !decision.querySelector('[data-undo]'));
    items = [approval, row(3)];
    waiting = 2;
    open();
    await waitUntil(() => root.querySelector('article.stale'));
    await waitUntil(
      () => !root.querySelector('article.stale'),
      'the space stayed',
      { timeout: 4000 }
    );
    expect(ids(el)).to.deep.equal(['approval:r1', 'failure:flow-3:tool_error']);
    expect(writes).to.deep.equal([]);
  });

  for (const use of ['a pointer on a button', 'a field in use'])
    it(`keeps the space for ${use}, and closes it afterwards`, async () => {
      const page = await fixture<HTMLElement>(
        html`<div style="position:fixed;top:300px;left:0;z-index:9">
          <button style="width:80px;height:40px">Other</button><input />
        </div>`
      );
      const field = page.querySelector('input')!;
      items = [row(1), row(2), row(3)];
      const el = await revisit();
      const root = el.shadowRoot!;
      try {
        if (use === 'a field in use') field.focus();
        else await sendMouse({ type: 'move', position: [40, 320] });
        items = [row(1), row(3)];
        waiting = 2;
        open();
        await waitUntil(() => root.querySelector('article.stale'));
        await aTimeout(2200);
        expect(!!root.querySelector('article.stale'), 'moved').to.equal(true);
        if (use === 'a field in use') field.blur();
        else await resetMouse();
        await waitUntil(
          () => !root.querySelector('article.stale'),
          'the space stayed',
          { timeout: 4000 }
        );
      } finally {
        await resetMouse();
      }
    }).timeout(12_000);

  it('closes only the space, and keeps a new request for Show latest beside one on show', async () => {
    items = [approval, row(2), row(3)];
    const el = await revisit();
    const root = el.shadowRoot!;
    items = [
      approval,
      {
        ...approval,
        id: 'approval:new',
        title: 'Example worker asks to publish',
        evidence: { ...approval.evidence, request_id: 'new' },
      } as InboxRow,
      row(3),
    ];
    open();
    await waitUntil(() => root.querySelector('button.latest'));
    await waitUntil(() => !root.querySelector('article.stale'), undefined, {
      timeout: 4000,
    });
    expect(ids(el)).to.deep.equal(['approval:r1', 'failure:flow-3:tool_error']);
    expect(root.querySelector('button.latest')).not.to.equal(null);
  });

  for (const width of [390, 1440])
    it(`says how many requests wait when another one comes at ${width}`, async () => {
      await setViewport({ width, height: 900 });
      items = [approval, row(2)];
      const el = await revisit();
      const root = el.shadowRoot!;
      const height = root.querySelector('header')!.offsetHeight;
      items = [
        approval,
        {
          ...approval,
          id: 'approval:new',
          title: 'Example worker asks to publish',
          evidence: { ...approval.evidence, request_id: 'new' },
        } as InboxRow,
        row(2),
      ];
      open();
      await waitUntil(() => root.querySelector('button.latest'));
      await el.updateComplete;
      const count = root.querySelector<HTMLElement>('.count')!;
      expect(count.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
        '2 requests waiting'
      );
      expect(count.innerText.trim()).to.equal(
        width < 768 ? '2 waiting' : '2 requests waiting'
      );
      expect(root.querySelector('header')!.offsetHeight).to.equal(height);
    });

  it('updates a moved deadline and another vote in place', async () => {
    items = [approval, row(2)];
    const el = await revisit();
    items = [
      {
        ...approval,
        deadline: new Date(Date.now() + 45 * 60_000 - 1000).toISOString(),
        revision: '2',
        evidence: {
          ...approval.evidence,
          votes: [{ username: 'Jane Doe', approved: true }],
        },
      },
      row(2),
    ];
    open();
    const root = el.shadowRoot!;
    await waitUntil(() =>
      root
        .querySelector('inbox-decision')
        ?.shadowRoot?.textContent?.includes('45 min left')
    );
    expect(root.querySelector('article.stale, button.latest')).to.equal(null);
    expect(
      root.querySelector('inbox-decision')!.shadowRoot!.textContent
    ).to.contain('Jane Doe approved');
  });

  describe('after a decision made here', () => {
    const other = (n: number): InboxRow => ({
      ...approval,
      id: `approval:r${n}`,
      title: `Request ${n}`,
      evidence: { ...approval.evidence, request_id: `r${n}` },
    });

    /** Mount with `items`, and let writes succeed as the server would. */
    const start = async (): Promise<InboxNeedsYou> => {
      (window.fetch as sinon.SinonStub).callsFake(async (input, init) => {
        const url = new URL(String(input), location.origin);
        if (((init as RequestInit)?.method ?? 'GET') !== 'GET') {
          const id = url.pathname.split('/').at(-2);
          writes.push(url.pathname);
          items = items.filter((item) => item.id !== `approval:${id}`);
          waiting = items.length;
          return json({ id, status: 'approved' });
        }
        if (url.pathname.endsWith('/console/inbox/count'))
          return json({ waiting, decided: 0, mine: 0, by_kind: {} });
        return json({ items, next_cursor: null });
      });
      waiting = items.length;
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => ids(el).length > 0);
      return el;
    };
    const approve = async (el: InboxNeedsYou, id: string): Promise<void> => {
      const decision = el.shadowRoot!.querySelector(
        `article[data-id="${id}"] inbox-decision`
      )!;
      await waitUntil(() => decision.shadowRoot!.querySelector('sl-button'));
      [...decision.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')]
        .find((button) => button.textContent!.trim() === 'Approve')!
        .click();
    };
    const lines = (el: InboxNeedsYou) =>
      [...el.shadowRoot!.querySelectorAll('article.settled')].map((a) =>
        a.textContent!.replace(/\s+/g, ' ').trim()
      );

    for (const width of [390, 1440])
      it(`leaves one line, no empty box, and shows what waits next at ${width}`, async () => {
        await setViewport({ width, height: 900 });
        items = [approval, other(2), other(3), other(4)];
        const el = await start();
        const root = el.shadowRoot!;
        const card = root
          .querySelector('article[data-id="approval:r1"]')!
          .getBoundingClientRect().height;
        await approve(el, 'approval:r1');
        await waitUntil(() => ids(el).includes('approval:r4'));
        expect(lines(el)).to.deep.equal(['Approved publish_change. Open case']);
        expect(
          root.querySelector('article.settled a')!.getAttribute('href')
        ).to.equal('/console/approvals/r1');
        expect(
          root.querySelector('article.settled')!.getBoundingClientRect().height
        ).to.be.lessThan(Math.min(56, card));
        // The others stay where they were and the next one follows them.
        expect(ids(el)).to.deep.equal([
          'approval:r2',
          'approval:r3',
          'approval:r4',
        ]);
        expect(root.querySelector('article.stale, button.latest')).to.equal(
          null
        );
      });

    it('leaves no empty box for a notice put away after a decision', async () => {
      items = [approval, row(2), row(3), row(4)];
      const el = await start();
      const root = el.shadowRoot!;
      await approve(el, 'approval:r1');
      await waitUntil(() => ids(el).includes('failure:flow-4:tool_error'));
      window.dispatchEvent(new Event('pointermove'));
      root
        .querySelector<HTMLElement>(
          'article[data-id="failure:flow-2:tool_error"] .hide'
        )!
        .click();
      await el.updateComplete;
      expect(root.querySelector('article.stale')).to.equal(null);
      expect(ids(el)).to.deep.equal([
        'failure:flow-3:tool_error',
        'failure:flow-4:tool_error',
      ]);
      expect(lines(el)).to.have.length(1);
    });

    it('keeps the confirmation when nothing else waits', async () => {
      items = [approval];
      const el = await start();
      await approve(el, 'approval:r1');
      await waitUntil(() => lines(el).length === 1);
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('Nothing else is waiting')
      );
      expect(el.hidden).to.equal(false);
      expect(writes).to.have.length(1);
      expect(
        el.shadowRoot!.querySelector('article.stale, inbox-decision')
      ).to.equal(null);
    });

    it('keeps the row and its reason when the last decision is refused', async () => {
      items = [approval];
      const el = await start();
      (window.fetch as sinon.SinonStub).callsFake(async (input, init) =>
        ((init as RequestInit)?.method ?? 'GET') !== 'GET'
          ? new Response('{}', { status: 409 })
          : String(input).includes('/count')
            ? json({ waiting: 1, decided: 0, mine: 0, by_kind: {} })
            : json({ items, next_cursor: null })
      );
      await approve(el, 'approval:r1');
      const decision = el.shadowRoot!.querySelector('inbox-decision')!;
      await waitUntil(() =>
        decision.shadowRoot!.textContent!.includes('This request changed')
      );
      expect(decision.isConnected).to.equal(true);
      expect(lines(el)).to.deep.equal([]);
    });
  });

  for (const change of ['removed', 'revised', 'restricted', 'ineligible']) {
    it(`drops decisions before count refresh when ${change}`, async () => {
      items = [approval, row(2)];
      const el = await revisit();
      const root = el.shadowRoot!;
      const decision = root.querySelector('inbox-decision')!;
      const approve = [
        ...decision.shadowRoot!.querySelectorAll('sl-button'),
      ].find((button) => button.textContent?.trim() === 'Approve');
      expect(approve?.disabled).to.equal(false);
      root.querySelector<HTMLElement>('article[data-id]')!.focus();
      const count = Promise.withResolvers<void>();
      countGate = count.promise;
      const replacement = {
        ...approval,
        eligible: change !== 'ineligible',
        revision: change === 'revised' ? '2' : '1',
        evidence: { ...approval.evidence, can_approve: false, arguments: {} },
      };
      items = change === 'removed' ? [items[1]] : [replacement, items[1]];
      waiting = items.filter((item) => item.eligible).length;
      open();
      try {
        await waitUntil(() => !decision.isConnected, 'kept a stale decision');
        expect(root.textContent).not.to.include(approval.title);
        expect(root.querySelector('inbox-decision')).to.equal(null);
        expect(root.activeElement?.matches('button.latest')).to.equal(true);
      } finally {
        count.resolve();
      }
      await waitUntil(() => !!root.querySelector('button.latest'));
      currentConsoleSession()!.cache.dispose();
      await el.updateComplete;
      expect(
        root.querySelector('button.latest, article, inbox-decision')
      ).to.equal(null);
      expect(writes).to.deep.equal([]);
    });
  }

  it('reveals only the new permissions and argument projection for the same revision', async () => {
    items = [approval];
    waiting = 1;
    const el = await revisit();
    items = [
      {
        ...approval,
        evidence: { ...approval.evidence, arguments: {}, can_approve: false },
      },
    ];
    open();
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('button.latest'));
    await el.reveal();
    const decision = root.querySelector('inbox-decision')!.shadowRoot!;
    expect(decision.textContent).not.to.contain('Restricted project');
    expect(
      [...decision.querySelectorAll('sl-button')].map((button) =>
        button.textContent!.trim()
      )
    ).to.deep.equal(['Reason…', 'Deny', 'Review']);
    expect(writes).to.deep.equal([]);
  });

  it('cannot restore a pending decision after a verified zero and a new count', async () => {
    items = [approval, row(2)];
    const el = await revisit();
    items = [{ ...approval, revision: '2' }];
    waiting = 1;
    open();
    await waitUntil(() => el.shadowRoot!.querySelector('button.latest'));
    waiting = 0;
    await readInboxCounts();
    await waitUntil(() => el.hidden);
    el.holdPlace();
    const page = Promise.withResolvers<Response>();
    (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/console\/inbox\?/))
      .returns(page.promise);
    waiting = 1;
    await readInboxCounts();
    await el.updateComplete;
    expect(
      !!el.shadowRoot!.querySelector('article, button.latest, inbox-decision')
    ).to.equal(false);
    expect(el.shadowRoot!.textContent).not.to.include(approval.title);
    page.resolve(json({ items: [row(3)], next_cursor: null }));
    await waitUntil(() => el.deferred);
    expect(el.hidden).to.equal(true);
    await el.reveal();
    expect(ids(el)).to.deep.equal(['failure:flow-3:tool_error']);
    expect(el.shadowRoot!.querySelector('inbox-decision')).to.equal(null);
    expect(writes).to.deep.equal([]);
  });

  it('clears at once when the refresh finds nothing waiting', async () => {
    const el = await revisit();
    items = [];
    waiting = 0;
    open();
    await waitUntil(() => el.hidden, 'kept rows nothing waits for');
    expect(el.shadowRoot!.querySelector('article')).to.equal(null);
  });

  it('keeps a strip that was empty hidden when rows arrive on refresh', async () => {
    items = [];
    waiting = 0;
    const first = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => first.hidden);
    first.remove();
    gate = new Promise((resolve) => (open = resolve));
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => el.hidden);
    el.holdPlace();
    items = [1, 2].map(row);
    waiting = 2;
    open();
    await waitUntil(() => el.deferred);
    expect(el.hidden).to.equal(true);
    await el.reveal();
    await waitUntil(() => ids(el).length === 2);
  });

  it('offers a request that arrives beside others, not only its count', async () => {
    items = [row(1), row(2)];
    waiting = 2;
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => ids(el).length === 2);
    items = [approval, row(1), row(2)];
    waiting = 3;
    await readInboxCounts();
    await waitUntil(() => el.shadowRoot!.querySelector('button.latest'));
    expect(ids(el)).to.have.length(2);
    await el.reveal();
    expect(ids(el)).to.include('approval:r1');
  });

  describe('after live updates were away', () => {
    beforeEach(startLive);
    afterEach(endLive);

    it('offers the request that arrived meanwhile and moves nothing', async () => {
      items = [row(1), row(2)];
      waiting = 2;
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => ids(el).length === 2);
      await el.updateComplete;
      const height = el.getBoundingClientRect().height;
      dropLive();
      items = [approval, row(1), row(2)];
      waiting = 3;
      returnLive();
      await waitUntil(() => el.shadowRoot!.querySelector('button.latest'));
      expect(ids(el)).to.have.length(2);
      expect(el.getBoundingClientRect().height).to.equal(height);
      el.shadowRoot!.querySelector<HTMLButtonElement>('button.latest')!.click();
      await el.updateComplete;
      expect(ids(el)).to.include('approval:r1');
      expect(writes).to.deep.equal([]);
    });

    it('looks again once a decision that was being sent is refused', async () => {
      items = [approval, row(2)];
      waiting = 2;
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => el.shadowRoot!.querySelector('inbox-decision'));
      const card = el.shadowRoot!.querySelector('inbox-decision')!;
      const say = (name: string) =>
        card.dispatchEvent(
          new CustomEvent(name, { bubbles: true, composed: true })
        );
      say('inbox-deciding');
      dropLive();
      items = [row(2)];
      waiting = 1;
      returnLive();
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(el.shadowRoot!.querySelector('inbox-decision')).to.exist;
      say('inbox-refused');
      await waitUntil(() => !el.shadowRoot!.querySelector('inbox-decision'));
    });

    it('counts again after every gap', async () => {
      items = [row(1)];
      waiting = 1;
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => ids(el).length === 1);
      for (const next of [11, 12, 13]) {
        dropLive();
        waiting = next;
        returnLive();
        await waitUntil(
          () => el.shadowRoot!.textContent!.includes(String(next)),
          `the count ${next}`
        );
      }
    });

    it('takes a decision made elsewhere off the page', async () => {
      items = [approval, row(2)];
      waiting = 2;
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => el.shadowRoot!.querySelector('inbox-decision'));
      dropLive();
      items = [row(2)];
      waiting = 1;
      returnLive();
      await waitUntil(() => !el.shadowRoot!.querySelector('inbox-decision'));
    });
  });

  describe('a call held while Home is open', () => {
    /** An empty Home, then one held call. */
    const arrive = async (item: InboxRow, host: HTMLElement) => {
      items = [];
      waiting = 0;
      const el = document.createElement('inbox-needs-you') as InboxNeedsYou;
      host.prepend(el);
      await waitUntil(() => el.hidden);
      el.holdPlace();
      items = [item];
      waiting = 1;
      await readInboxCounts();
      return el;
    };

    it('becomes the decision card on its own once the page is still', async () => {
      const host = await fixture<HTMLElement>(html`<div></div>`);
      const el = await arrive(approval, host);
      await waitUntil(() => el.deferred);
      // Not in the moment it arrives: a press may be on its way.
      expect(el.hidden).to.equal(true);
      await waitUntil(
        () => el.shadowRoot!.querySelector('inbox-decision'),
        'no card',
        { timeout: 4000 }
      );
      expect(el.hidden).to.equal(false);
      expect(writes).to.deep.equal([]);
    });

    it('waits while something is typed, and takes no focus', async () => {
      const host = await fixture<HTMLElement>(html`<div><input /></div>`);
      const input = host.querySelector('input')!;
      const el = await arrive(approval, host);
      await waitUntil(() => el.deferred);
      input.focus();
      await new Promise((resolve) => setTimeout(resolve, 1900));
      expect(el.hidden).to.equal(true);
      input.blur();
      const other = document.createElement('button');
      host.append(other);
      other.focus();
      await waitUntil(() => !el.hidden, 'no card', { timeout: 4000 });
      expect(document.activeElement).to.equal(other);
    });

    it('takes its place above notices that were already there', async () => {
      items = [row(1), row(2)];
      waiting = 2;
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => ids(el).length === 2);
      items = [approval, row(1), row(2)];
      waiting = 3;
      await readInboxCounts();
      await waitUntil(() => el.shadowRoot!.querySelector('button.latest'));
      expect(ids(el)).to.have.length(2);
      await waitUntil(() => ids(el)[0] === 'approval:r1', 'no card', {
        timeout: 4000,
      });
      expect(writes).to.deep.equal([]);
    });

    it('never moves a request that is already on screen', async () => {
      const second = { ...approval, id: 'approval:r2', case_id: 'r2' };
      items = [approval];
      waiting = 1;
      const el = await fixture<InboxNeedsYou>(
        html`<inbox-needs-you></inbox-needs-you>`
      );
      await waitUntil(() => ids(el).length === 1);
      items = [second, approval];
      waiting = 2;
      await readInboxCounts();
      await waitUntil(() => el.shadowRoot!.querySelector('button.latest'));
      await new Promise((resolve) => setTimeout(resolve, 1900));
      expect(ids(el)).to.deep.equal(['approval:r1']);
    });

    it('leaves a problem behind the link, since nobody waits for it', async () => {
      const host = await fixture<HTMLElement>(html`<div></div>`);
      const el = await arrive(row(1), host);
      await waitUntil(() => el.deferred);
      await new Promise((resolve) => setTimeout(resolve, 1900));
      expect(el.hidden).to.equal(true);
    });
  });

  it('keeps one header line when a late count lengthens it on a phone', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    await waitUntil(() => ids(el).length === 3);
    const header = el.shadowRoot!.querySelector('header')!;
    const before = header.getBoundingClientRect().height;
    window.dispatchEvent(
      new CustomEvent(INBOX_COUNT_EVENT, { detail: 123456 })
    );
    await el.updateComplete;
    expect(header.getBoundingClientRect().height).to.equal(before);
  });
});

describe('Needs you: Home in one request', () => {
  type Answer = () => Response | Promise<Response>;
  let answers: Record<string, Answer>;
  let cache: ConsoleReadCache;
  let badge: CustomEvent<number> | undefined;
  const onBadge = (event: Event) => {
    badge = event as CustomEvent<number>;
  };
  const failure = (status: number) => () =>
    new Response('{"detail":"no"}', { status });
  const counts = (waiting: number) => ({
    waiting,
    decided: 0,
    mine: 0,
    by_kind: {},
  });
  const request = (i: number) =>
    ({
      ...row(i),
      kind: 'approvals',
      id: `approval:${i}`,
      title: `Review call ${i}`,
      evidence: { request_id: String(i), tool: 'example_tool', votes: [] },
    }) as InboxRow;
  const failing = (i: number) => ({
    ...row(i),
    evidence: {
      flow_id: `flow-${i}`,
      flow: `Nightly sync ${i}`,
      cause: 'tool_error',
      count: 5,
    },
  });
  const home = (fields: object = {}) => ({
    page: { items: [1, 2].map(row), next_cursor: null },
    behind: { limits: [], failures: [1, 2].map(row) },
    counts: counts(2),
    failed: [],
    ...fields,
  });
  const reads = (): string[] =>
    (window.fetch as sinon.SinonStub).args
      .map(([input]) => new URL(String(input), location.origin))
      .filter((url) => url.pathname.includes('/console/inbox'))
      .map((url) => {
        const kind = url.searchParams.get('kind');
        return (
          url.pathname.replace('/api/v1/console/inbox', '') +
          (kind ? '?' + kind : '')
        );
      });
  const shown = (el: InboxNeedsYou) =>
    el.shadowRoot!.querySelectorAll('article[data-id]').length;
  const text = (el: InboxNeedsYou) => el.shadowRoot!.textContent ?? '';
  const mount = async (): Promise<InboxNeedsYou> => {
    const el = await fixture<InboxNeedsYou>(
      html`<inbox-needs-you></inbox-needs-you>`
    );
    return el;
  };

  beforeEach(() => {
    setHomeInboxForTest(true);
    badge = undefined;
    localStorage.setItem('accessToken', 'test-only');
    resetInboxCountForTest();
    cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: [], cache });
    window.addEventListener(INBOX_COUNT_EVENT, onBadge);
    answers = {
      '/home': () => json(home()),
      '': () => json({ items: [1, 2].map(row), next_cursor: null }),
      '/count': () => json(counts(2)),
    };
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const { pathname, search } = new URL(String(input), location.origin);
      const part = pathname.replace('/api/v1/console/inbox', '');
      const kind = new URLSearchParams(search).get('kind');
      const answer = answers[part + (kind ? '?' + kind : '')] ?? answers[part];
      return answer ? answer() : json({ items: [], total: 0 });
    });
  });

  afterEach(() => {
    window.removeEventListener(INBOX_COUNT_EVENT, onBadge);
    setConsoleSession(null);
    resetInboxCountForTest();
    setHomeInboxForTest(true);
    sinon.restore();
    localStorage.clear();
  });

  it('shares the opening read with a header that refreshes before mount', async () => {
    const held = Promise.withResolvers<Response>();
    answers['/home'] = () => held.promise;
    beginHomeInbox(cache, new AbortController().signal);
    const header = renewInboxCounts({}, undefined, cache);
    await waitUntil(() => reads().includes('/home'));
    held.resolve(json(home()));
    expect((await header).waiting).to.equal(2);
    const el = await mount();
    await waitUntil(() => shown(el) === 2);
    expect(reads()).to.deep.equal(['/home']);
  });

  it('falls back to the badge endpoint when the opening read times out', async () => {
    const held = Promise.withResolvers<Response>();
    answers['/home'] = () => held.promise;
    beginHomeInbox(cache, new AbortController().signal);
    const header = renewInboxCounts({}, undefined, cache);
    await waitUntil(() => reads().includes('/home'));
    held.resolve(failure(504)());
    expect((await header).waiting).to.equal(2);
    expect(reads()).to.deep.equal(['/home', '/count']);
  });

  it('prioritises the shared Home read', async () => {
    const el = await mount();
    await waitUntil(() => shown(el) === 2);
    const call = (window.fetch as sinon.SinonStub)
      .getCalls()
      .find((c) => String(c.args[0]).endsWith('/inbox/home'));
    expect(call?.args[1]?.priority).to.equal('high');
  });
  it('takes the rows and the count from one answer', async () => {
    const el = await mount();
    await waitUntil(() => shown(el) === 2);
    expect(reads()).to.deep.equal(['/home']);
    expect(badge?.detail).to.equal(2);
  });

  it('names the failing flows behind a full page without asking', async () => {
    answers['/home'] = () =>
      json(
        home({
          page: { items: [1, 2, 3, 4].map(request), next_cursor: 'next' },
          behind: { limits: [], failures: [1, 2].map(failing) },
          counts: counts(20),
        })
      );
    const el = await mount();
    await waitUntil(() => text(el).includes('Nightly sync 2'));
    expect(reads()).to.deep.equal(['/home']);
  });

  for (const status of [404, 405])
    it(`uses the separate requests when the server answers ${status}`, async () => {
      answers['/home'] = failure(status);
      const el = await mount();
      await waitUntil(() => shown(el) === 2 && badge);
      expect(reads().sort()).to.deep.equal(['', '/count', '/home']);
      // The next load does not ask a server that has no such answer.
      await el.load();
      expect(reads().filter((path) => path === '/home').length).to.equal(1);
      expect(shown(el)).to.equal(2);
    });

  it('uses the separate requests when the whole answer fails', async () => {
    answers['/home'] = failure(500);
    const el = await mount();
    await waitUntil(() => shown(el) === 2 && badge?.detail === 2);
    await el.load();
    expect(reads().filter((path) => path === '/home').length).to.equal(2);
  });

  it('clears the rows when access is refused', async () => {
    answers['/home'] = failure(403);
    const el = await mount();
    await waitUntil(() => cache.disposed);
    await el.updateComplete;
    expect(shown(el)).to.equal(0);
    expect(reads()).to.deep.equal(['/home']);
  });

  it('asks for the count alone when only the count failed', async () => {
    answers['/home'] = () => json(home({ counts: null, failed: ['counts'] }));
    const el = await mount();
    await waitUntil(() => shown(el) === 2 && badge?.detail === 2);
    expect(reads()).to.deep.equal(['/home', '/count']);
  });

  it('keeps the rows when the count cannot be read at all', async () => {
    answers['/home'] = () => json(home({ counts: null, failed: ['counts'] }));
    answers['/count'] = failure(500);
    const el = await mount();
    await waitUntil(() => shown(el) === 2);
    expect(badge, 'no number is made up').to.equal(undefined);
    expect(text(el)).to.match(/at least 2/i);
  });

  it('asks for the rows alone when only the rows failed', async () => {
    answers['/home'] = () => json(home({ page: null, failed: ['items'] }));
    const el = await mount();
    await waitUntil(() => shown(el) === 2);
    expect(reads()).to.deep.equal(['/home', '']);
    expect(badge?.detail).to.equal(2);
  });

  for (const part of ['notices', 'workers']) {
    it(`shows the requests when the ${part} cannot be read`, async () => {
      answers['/home'] = () =>
        json({
          page: { items: [request(1)], next_cursor: null },
          behind: null,
          counts: null,
          failed: [part, 'counts'],
        });
      answers[''] = answers['/count'] = failure(500);
      const el = await mount();
      await waitUntil(() => shown(el) === 1);
      expect(text(el)).to.contain('Review call 1');
    });

    it(`never says that nothing waits when the ${part} cannot be read`, async () => {
      answers['/home'] = () =>
        json({
          page: { items: [], next_cursor: null },
          behind: null,
          counts: null,
          failed: [part, 'counts'],
        });
      answers[''] = answers['/count'] = failure(500);
      const el = await mount();
      await waitUntil(() => /could not|try again/i.test(text(el)));
      expect(text(el)).not.to.match(/nothing/i);
      expect(badge).to.equal(undefined);
    });
  }

  it('ends the shared read only when everybody has left', async () => {
    const held = Promise.withResolvers<Response>();
    let signal: AbortSignal | undefined;
    (window.fetch as sinon.SinonStub).callsFake((_input, init) => {
      signal = init?.signal;
      return held.promise;
    });
    const read = homeInboxReader();
    const [page, count] = [new AbortController(), new AbortController()];
    const first = read(page.signal);
    const second = read(count.signal);
    await waitUntil(() => signal);
    page.abort();
    expect(signal!.aborted).to.equal(false);
    held.resolve(json(home()));
    expect((await second)?.counts?.waiting).to.equal(2);
    await first;
    count.abort();
    expect(signal!.aborted).to.equal(true);
    expect((window.fetch as sinon.SinonStub).callCount).to.equal(1);
  });
});
