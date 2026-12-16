import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setConsoleSession } from '../console-session';
import type { ReaderTurn, TurnWindow } from '../session-reader-api';
import {
  mergeTurns,
  turnFacts,
  type SessionLiveTranscript,
} from './session-live-transcript';
import './session-live-transcript';

const ID = '10420000-0000-4000-8000-000000000001';

function turn(n: number, overrides: Partial<ReaderTurn> = {}): ReaderTurn {
  return {
    id: 't' + n,
    timestamp: new Date(Date.UTC(2026, 0, 1, 10, n)).toISOString(),
    prompt: 'Prompt ' + n,
    answer: 'Answer ' + n,
    status: 'completed',
    turn: n,
    execution_id: null,
    model: 'example-model',
    total_tokens: 46,
    estimated_cost: null,
    tools: [],
    tool_count: 0,
    truncated: false,
    ...overrides,
  };
}

function page(
  items: ReaderTurn[],
  extra: Partial<TurnWindow> = {}
): TurnWindow {
  return {
    items,
    total: items.length,
    watermark: 1,
    latest_seq: 1,
    next_before: null,
    next_after: null,
    control: {} as TurnWindow['control'],
    reset: false,
    ...extra,
  };
}

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('session-live-transcript', () => {
  let respond: (url: URL) => Response;
  let urls: URL[];

  beforeEach(() => {
    setConsoleSession(null);
    localStorage.setItem('accessToken', 'test-only');
    urls = [];
    respond = () => json(page([turn(1), turn(2)]));
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.startsWith('/api/')) urls.push(url);
      return respond(url);
    });
  });
  afterEach(() => sinon.restore());

  const mount = async (turnId: string | null = null) => {
    const el = await fixture<SessionLiveTranscript>(
      html`<session-live-transcript
        style="--session-chrome: 600px"
        .sessionId=${ID}
        .turnId=${turnId}
        agentName="Claude Code"
      ></session-live-transcript>`
    );
    await waitUntil(
      () => !el.shadowRoot!.querySelector('[data-skeleton-row]'),
      'turns did not load'
    );
    return el;
  };
  const text = (el: Element) => el.shadowRoot!.textContent ?? '';

  it('reads one bounded window and shows facts and decisions', async () => {
    respond = () =>
      json(
        page([
          turn(1, {
            tools: [
              { id: 'a', name: 'read_file', decision: 'allowed' },
              { id: 'b', name: 'deploy', decision: 'held' },
              { id: 'c', name: 'rm', decision: 'denied' },
            ],
            tool_count: 3,
          }),
          turn(2, { model: null, total_tokens: null }),
        ])
      );
    const el = await mount();
    expect(urls).to.have.length(1);
    expect(urls[0].pathname).to.equal(`/api/v1/runtime-sessions/${ID}/turns`);
    expect(urls[0].searchParams.get('limit')).to.equal('50');
    const body = text(el);
    expect(body).to.contain('2 turns');
    expect(body).to.contain('Following live');
    expect(body).to.contain('Allowed');
    expect(body).to.contain('Held');
    expect(body).to.contain('Denied');
    expect(body).to.contain('Model not reported · Not metered');
    expect(body).to.contain('Claude Code');
  });

  it('opens around a requested turn, paused', async () => {
    const el = await mount('t2');
    expect(urls[0].searchParams.get('around')).to.equal('t2');
    expect(text(el)).to.contain('Paused');
    expect(el.shadowRoot!.querySelector('[data-testid="jump-latest"]')).to
      .exist;
  });

  it('counts unread arrivals while paused and jumps to latest', async () => {
    const el = await mount('t1');
    el.arrive([turn(3)]);
    await el.updateComplete;
    const jump = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid="jump-latest"]'
    )!;
    expect(jump.textContent).to.contain('1 new');
    expect(
      el.shadowRoot!.querySelector('[role="status"][aria-live="polite"]')!
        .textContent
    ).to.contain('A reply arrived.');
    respond = () => json(page([turn(1), turn(2), turn(3)]));
    jump.click();
    await waitUntil(() => text(el).includes('Following live'));
  });

  it('applies changed turns and refetches on reset', async () => {
    const el = await mount();
    respond = (url) =>
      url.searchParams.has('changed_since')
        ? json(page([turn(2, { answer: 'Edited' }), turn(3)], { total: 3 }))
        : json(page([turn(1)]));
    await el.delta();
    await el.updateComplete;
    expect(text(el)).to.contain('Edited');
    expect(text(el)).to.contain('3 turns');
    respond = (url) =>
      url.searchParams.has('changed_since')
        ? json(page([], { reset: true }))
        : json(page([turn(9)]));
    await el.delta();
    await waitUntil(() => text(el).includes('Prompt 9'));
    expect(text(el)).not.to.contain('Edited');
  });

  it('loads earlier turns before the oldest one', async () => {
    respond = (url) =>
      url.searchParams.has('before')
        ? json(page([turn(0)]))
        : json(page([turn(1)], { next_before: 't1' }));
    const el = await mount();
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid="earlier-turns"]'
    )!.click();
    await waitUntil(() => text(el).includes('Prompt 0'));
    expect(urls.at(-1)!.searchParams.get('before')).to.equal('t1');
  });

  it('says when a linked turn is gone and opens at the latest', async () => {
    respond = (url) =>
      url.searchParams.has('around') ? json({}, 404) : json(page([turn(5)]));
    const el = await mount('gone');
    await waitUntil(() => text(el).includes('Prompt 5'));
    expect(text(el)).to.contain('no longer retained');
  });

  it('names missing reply text and keeps the turn order', () => {
    const { turns, added } = mergeTurns([turn(2)], [turn(1), turn(2)]);
    expect(turns.map((t) => t.id)).to.deep.equal(['t1', 't2']);
    expect(added).to.equal(1);
    expect(turnFacts(turn(1, { estimated_cost: 0.0012 }))).to.contain(
      'est. $0.0012'
    );
  });
});
