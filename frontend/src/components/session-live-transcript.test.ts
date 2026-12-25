import {
  aTimeout,
  expect,
  fixture,
  html,
  nextFrame,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import { setConsoleSession } from '../console-session';
import type { ReaderTurn, TurnWindow } from '../session-reader-api';
import {
  MAX_MOUNTED_TURNS,
  mergeTurns,
  turnCursor,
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

  it('says when a prompt has no recorded text', async () => {
    respond = () =>
      json(
        page([
          turn(1, { prompt: null, prompt_missing: true, answer: 'Done' }),
          turn(2),
        ])
      );
    const el = await mount();
    const rows = [...el.shadowRoot!.querySelectorAll('li.row')];
    expect(rows[0]!.textContent).to.contain('Prompt');
    expect(rows[0]!.textContent).to.contain(
      'No prompt text was recorded for this turn.'
    );
    expect(rows[1]!.textContent).not.to.contain('No prompt text');
  });

  it('renders the reply as Markdown and leaves the prompt as typed', async () => {
    respond = () =>
      json(
        page([
          turn(1, {
            prompt: '**as typed**',
            answer: '**Two** left\n\n<img src=x onerror=alert(1)>',
          }),
        ])
      );
    const el = await mount();
    const row = el.shadowRoot!.querySelector('li.row')!;
    expect(row.querySelector('.reply strong')!.textContent).to.equal('Two');
    expect(row.querySelector('.text')!.textContent).to.equal('**as typed**');
    expect(row.querySelector('img')).to.not.exist;
  });

  it('never leaves a turn as an empty row', async () => {
    const bare = {
      prompt: null,
      answer: null,
      model: null,
      total_tokens: null,
      status: null,
    };
    respond = (url) =>
      url.pathname.endsWith('/turns')
        ? json(
            page([
              turn(1, { ...bare, next_timestamp: '2026-01-01T10:02:00Z' }),
              turn(2, bare),
            ])
          )
        : json({ logs: [], items: [] });
    const el = await mount();
    const rows = [...el.shadowRoot!.querySelectorAll('li.row')];
    expect(rows[0]!.textContent).to.contain(
      'No text was recorded for this turn.'
    );
    expect(rows[1]!.textContent).to.contain(
      'Nothing is recorded for this turn yet.'
    );
    for (const line of rows)
      expect(!!line.querySelector('.head .facts')).to.equal(true);
  });

  it('gives a repeated reply to every turn that got it', async () => {
    const turns = [1, 2].map((n) =>
      turn(n, {
        prompt: 'Continue',
        answer: null,
        last_gateway_id: 'event-' + n,
        next_timestamp: n === 1 ? turn(2).timestamp : null,
      })
    );
    respond = (url) =>
      url.pathname.endsWith('/gateway-events')
        ? json({
            logs: turns.map((item) => ({
              id: item.last_gateway_id,
              timestamp: item.timestamp,
              payload: {
                conversation_preview: {
                  messages: [
                    { role: 'assistant', source: 'response', text: 'Done.' },
                  ],
                },
              },
            })),
          })
        : json(page(turns));
    const el = await mount();
    await waitUntil(() => text(el).includes('Done.'));
    for (const line of el.shadowRoot!.querySelectorAll('li.row')) {
      expect(line.textContent).to.contain('Done.');
      expect(line.textContent).not.to.contain('Load recorded reply');
    }
  });

  it('reads response previews and pairs captured calls with their results', async () => {
    const recorded = turn(1, {
      answer: null,
      tools: [{ id: 'a', name: 'read', decision: 'allowed' }],
      tool_count: 1,
    });
    respond = (url) =>
      url.pathname.endsWith('/gateway-events')
        ? json({
            logs: [
              {
                id: 'event',
                timestamp: recorded.timestamp,
                payload: {
                  conversation_preview: {
                    messages: [
                      {
                        role: 'assistant',
                        source: 'request',
                        text: 'Older answer',
                      },
                      {
                        role: 'assistant',
                        source: 'response',
                        text: 'Inventory checked',
                      },
                    ],
                  },
                  tools: [
                    {
                      kind: 'call',
                      call_id: 'abc',
                      name: 'read',
                      text: 'inventory.json',
                    },
                    { kind: 'result', call_id: 'abc', text: '24 units' },
                  ],
                },
              },
            ],
          })
        : json(page([recorded]));
    const el = await mount();
    await waitUntil(() => text(el).includes('Inventory checked'));
    expect(text(el)).not.to.contain('Older answer');
    const card = el.shadowRoot!.querySelector(
      'session-tool-card'
    ) as HTMLElement & { tool: { arguments: string; result: string } };
    expect(card.tool.arguments).to.equal('inventory.json');
    expect(card.tool.result).to.equal('24 units');
    card.shadowRoot!.querySelector('summary')!.click();
    await waitUntil(() => text(card).includes('24 units'));
    expect(text(card)).to.include('inventory.json');
  });

  it('reads the whole of a reply and an opened result the page shortened', async () => {
    const recorded = turn(1, { answer: null });
    const reply = `Start ${'of the report. '.repeat(250)}End`;
    const result = `First ${'line of output. '.repeat(250)}Last`;
    const cut = (value: string) =>
      `${value.slice(0, 900)}\n[... truncated ${value.length - 1800} chars ...]\n${value.slice(-900)}`;
    const event = (id: string, answer: string, output: string) => ({
      id,
      timestamp: recorded.timestamp,
      payload: {
        conversation_preview: {
          messages: [
            {
              position: 1,
              role: 'assistant',
              source: 'response',
              text: answer,
            },
          ],
        },
        tools: [
          { kind: 'call', call_id: 'abc', name: 'read', text: 'a.txt' },
          { kind: 'result', call_id: 'abc', text: output },
        ],
      },
    });
    respond = (url) =>
      url.pathname.endsWith('/gateway-events')
        ? json({
            logs: [
              event('with-reply', cut(reply), 'ok'),
              event('with-result', '', cut(result)),
            ],
          })
        : url.pathname.endsWith('/gateway-events/with-reply')
          ? json(event('with-reply', reply, 'ok'))
          : url.pathname.endsWith('/gateway-events/with-result')
            ? json(event('with-result', '', result))
            : json(page([recorded]));
    const reads = () =>
      urls.filter((url) => /gateway-events\/with-/.test(url.pathname)).length;
    const el = await mount();
    await waitUntil(() => text(el).includes(reply));
    expect(reads()).to.equal(1);

    const card = el.shadowRoot!.querySelector('session-tool-card')!;
    card.shadowRoot!.querySelector('summary')!.click();
    await waitUntil(() => text(card).includes(result));
    expect(reads()).to.equal(2);
    expect(text(card)).not.to.contain('truncated');
  });

  it('retains the recorded reply and result across overlapping pages', async () => {
    const first = turn(1, { answer: null });
    const second = turn(2, { answer: null });
    const call = {
      kind: 'call',
      call_id: 'same',
      name: 'read',
      text: 'sample.txt',
    };
    const event = (
      id: string,
      timestamp: string,
      reply: string,
      tools: unknown[]
    ) => ({
      id,
      timestamp,
      payload: {
        tools,
        conversation_preview: {
          messages: [{ role: 'assistant', source: 'response', text: reply }],
        },
      },
    });
    respond = (url) =>
      !url.pathname.endsWith('/gateway-events')
        ? json(page([first, second]))
        : url.searchParams.has('around')
          ? json({
              logs: [
                event('a', first.timestamp, 'First reply', []),
                event('b', second.timestamp, '', [call]),
              ],
            })
          : json({
              logs: [
                event('b', second.timestamp, '', [call]),
                event('c', second.timestamp, 'Second reply', [
                  { kind: 'result', call_id: 'same', text: 'complete' },
                ]),
              ],
            });
    const el = await mount();
    await waitUntil(() => text(el).includes('Second reply'));
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-turn="t1"] button'
    )!.click();
    await waitUntil(() => text(el).includes('First reply'));
    expect(text(el)).to.contain('Second reply');
    const cards = el.shadowRoot!.querySelectorAll('session-tool-card');
    expect(cards.length).to.equal(1);
    expect(
      (cards[0] as HTMLElement & { tool: { result: string } }).tool.result
    ).to.equal('complete');
  });

  it('loads the final recording of a busy historical turn', async () => {
    const busy = turn(1, { answer: null, last_gateway_id: 'call-39' });
    const logs = Array.from({ length: 40 }, (_, i) => ({
      id: 'call-' + i,
      timestamp: new Date(Date.parse(busy.timestamp) + i * 1000).toISOString(),
      payload: {
        conversation_preview: {
          messages:
            i === 39
              ? [
                  {
                    role: 'assistant',
                    source: 'response',
                    text: 'Final answer',
                  },
                ]
              : [],
        },
      },
    }));
    respond = (url) => {
      if (!url.pathname.endsWith('/gateway-events'))
        return json(page([busy, turn(2)]));
      const around = url.searchParams.get('around');
      return json({
        logs: around === 'call-39' ? logs.slice(-25) : logs.slice(0, 25),
      });
    };
    const el = await mount();
    await waitUntil(() => urls.length === 2);
    await el.updateComplete;
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-turn="t1"] button'
    )!.click();
    await waitUntil(() => text(el).includes('Final answer'));
  });

  it('does not attach a later reply to the last turn of a historical window', async () => {
    respond = (url) =>
      url.pathname.endsWith('/gateway-events')
        ? json({
            logs: [
              {
                id: 'later',
                timestamp: turn(3).timestamp,
                payload: {
                  conversation_preview: {
                    messages: [
                      {
                        role: 'assistant',
                        source: 'response',
                        text: 'Later reply',
                      },
                    ],
                  },
                },
              },
            ],
          })
        : json(
            page(
              [turn(1, { answer: null, next_timestamp: turn(2).timestamp })],
              { next_after: 't1' }
            )
          );
    const el = await mount('t1');
    await waitUntil(() => urls.length === 2);
    await el.updateComplete;
    expect(text(el)).not.to.contain('Later reply');
  });

  it('names the arguments of a finished call and never shows its result as them', async () => {
    // The shape the server stores: names with byte sizes, and result text.
    respond = (url) =>
      url.pathname.endsWith('/activity')
        ? json({
            items: [
              {
                activity_id: 'a',
                activity_type: 'tool_call',
                tool_name: 'create_refund',
                summary: 'Refund created',
                metadata: {
                  arguments_summary: { amount: 3, id: 10, '...': 2 },
                },
              },
              {
                activity_id: 'b',
                activity_type: 'tool_call',
                tool_name: 'list_refunds',
                summary: null,
                metadata: { arguments_summary: {} },
              },
              {
                activity_id: 'c',
                activity_type: 'tool_call',
                tool_name: 'old_call',
                summary: null,
                metadata: {},
              },
            ],
          })
        : url.pathname.endsWith('/gateway-events')
          ? json({ logs: [] })
          : json(
              page([
                turn(1, {
                  tools: [
                    { id: 'a', name: 'create_refund', decision: 'unknown' },
                    { id: 'b', name: 'list_refunds', decision: 'unknown' },
                    { id: 'c', name: 'old_call', decision: 'unknown' },
                  ],
                  tool_count: 3,
                }),
              ])
            );
    const el = await mount();
    await waitUntil(() => text(el).includes('Refund created'));
    const calls = [...el.shadowRoot!.querySelectorAll('.tool')].map((call) =>
      call.textContent!.replace(/\s+/g, ' ').trim()
    );
    expect(calls[0]).to.contain(
      'Arguments: amount, id and 2 more. Their values are not kept in this record.'
    );
    expect(calls[0]).to.contain('Recorded summary: Refund created');
    const line = el.shadowRoot!.querySelector('.tool summary')!.textContent!;
    expect(line).to.contain('amount, id and 2 more');
    expect(line).not.to.contain('Refund created');
    expect(calls[1]).to.contain('Called without arguments.');
    expect(calls[2]).to.contain('Arguments were not recorded.');
    expect(calls[0]).to.contain('No rule held this call');
    expect(text(el)).not.to.contain('Not decided yet');
  });

  it('shows what each call did, or why that cannot be shown', async () => {
    const call = (activity_id: string, change: object) => ({
      activity_id,
      activity_type: 'tool_call',
      tool_name: 'Bash',
      summary: null,
      timestamp: '2026-01-05T10:00:00Z',
      metadata: { arguments_summary: { command: 10 } },
      ...change,
    });
    const asked: string[] = [];
    respond = (url) => {
      if (url.pathname.endsWith('/activity')) {
        asked.push(url.searchParams.get('arguments') ?? '');
        return json({
          items: [
            call('a', {
              arguments: { command: 'make check\nmake lint', timeout: 5 },
              arguments_state: 'recorded',
              audit_event_id: 'event-1',
            }),
            call('b', { arguments_state: 'withheld' }),
            call('c', { arguments_state: 'absent' }),
            call('d', {
              arguments: { command: 'long…' },
              arguments_state: 'cut',
              audit_event_id: 'event-4',
            }),
            call('e', {
              arguments_state: 'names_only',
              audit_event_id: 'event-5',
            }),
          ],
        });
      }
      return url.pathname.endsWith('/gateway-events')
        ? json({ logs: [] })
        : json(
            page([
              turn(1, {
                tools: ['a', 'b', 'c', 'd', 'e'].map((id) => ({
                  id,
                  name: 'Bash',
                  decision: 'allowed',
                })),
                tool_count: 5,
              }),
            ])
          );
    };
    const el = await mount();
    await waitUntil(() => text(el).includes('make check'));
    const calls = [...el.shadowRoot!.querySelectorAll('.tool')];
    const said = calls.map((c) => c.textContent!.replace(/\s+/g, ' '));
    expect(asked).to.deep.equal(['true']);
    expect(calls[0].querySelector('summary code')!.textContent).to.equal(
      'make check make lint'
    );
    expect(calls[0].querySelector('pre')!.textContent).to.equal(
      'make check\nmake lint'
    );
    expect(calls[0].querySelector('a')!.getAttribute('href')).to.equal(
      '/console/audit?event=event-1'
    );
    expect(said[1]).to.contain('You need permission to view the audit log');
    expect(said[2]).to.contain('The audit log has no values for this call.');
    expect(said[3]).to.contain('Shown in part.');
    expect(said[4]).to.contain('A rule keeps only the names');
    expect(text(el)).not.to.contain('not kept in this record');
  });

  /** Eight turns with one call each; one activity page holds three calls. */
  const manyCalls = (missing: string[] = []) => {
    const ids = Array.from({ length: 8 }, (_, n) => 'call-' + n);
    const asked: (string | null)[] = [];
    respond = (url) => {
      if (url.pathname.endsWith('/activity')) {
        const around = url.searchParams.get('around');
        asked.push(around);
        const end = around
          ? Math.min(ids.length, ids.indexOf(around) + 2)
          : ids.length;
        return json({
          items: ids
            .slice(Math.max(0, end - 3), end)
            .filter((id) => !missing.includes(id))
            .map((id) => ({
              activity_id: id,
              activity_type: 'tool_call',
              tool_name: 'Bash',
              summary: null,
              timestamp: '2026-01-05T10:00:00Z',
              metadata: {},
              arguments: { command: 'run ' + id },
              arguments_state: 'recorded',
            })),
        });
      }
      return url.pathname.endsWith('/gateway-events')
        ? json({ logs: [] })
        : json(
            page(
              ids.map((id, n) =>
                turn(n + 1, {
                  tools: [{ id, name: 'Bash', decision: 'allowed' }],
                  tool_count: 1,
                })
              )
            )
          );
    };
    return { ids, asked };
  };

  it('reads on until every shown call has its arguments', async () => {
    const { ids, asked } = manyCalls();
    const el = await mount();
    await waitUntil(() => ids.every((id) => text(el).includes('run ' + id)));
    expect(asked).to.deep.equal([null, 'call-4', 'call-2', 'call-0']);
  });

  it('stops when the record does not hold a call', async () => {
    const { asked } = manyCalls(['call-4']);
    const el = await mount();
    await waitUntil(() => asked.length === 2);
    await aTimeout(50);
    expect(asked).to.deep.equal([null, 'call-4']);
    expect(text(el)).to.contain('run call-3');
    expect(text(el)).to.contain('Arguments were not recorded.');
  });

  it('reads one bounded window and shows facts and decisions', async () => {
    const tools: ReaderTurn['tools'] = [
      { id: 'a', name: 'read_file', decision: 'allowed' },
      { id: 'b', name: 'deploy', decision: 'held' },
      { id: 'c', name: 'rm', decision: 'denied' },
    ];
    respond = (url) =>
      url.pathname.endsWith('/activity')
        ? json({
            items: tools.map(({ id }) => ({
              activity_id: id,
              activity_type: 'tool_call',
              timestamp: '2026-01-01T10:01:00Z',
              metadata: {},
            })),
          })
        : json(
            page([
              turn(1, { tools, tool_count: 3 }),
              turn(2, { model: null, total_tokens: null }),
            ])
          );
    const el = await mount();
    // Turns, their recordings and the arguments of their calls.
    expect(urls).to.have.length(3);
    const recordings = urls.find((u) =>
      u.pathname.endsWith('/gateway-events')
    )!;
    expect(recordings.pathname).to.equal(
      `/api/v1/runtime-sessions/${ID}/gateway-events`
    );
    expect(recordings.searchParams.get('history')).to.equal('delta');
    expect(urls[0].pathname).to.equal(`/api/v1/runtime-sessions/${ID}/turns`);
    expect(urls[0].searchParams.get('limit')).to.equal('50');
    const body = text(el);
    expect(body).to.contain('2 turns');
    expect(body).to.contain('Following live');
    expect(body).to.contain('Allowed');
    expect(body).to.contain('Held');
    expect(body).to.contain('Denied');
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '.tool details button'
    )!.click();
    await waitUntil(() => urls.length === 4);
    const opened = urls[3];
    expect(opened.pathname).to.equal(recordings.pathname);
    expect(opened.searchParams.get('around')).to.equal('a');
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

  it('keeps following when a long turn grows under our own scroll', async () => {
    const el = await mount();
    const box = el.shadowRoot!.querySelector<HTMLElement>('.scroller')!;
    box.style.maxHeight = '240px';
    const long = (n: number) => turn(n, { answer: 'long answer '.repeat(900) });
    el.arrive([long(3), long(4)]);
    await el.updateComplete;
    for (let i = 0; i < 4; i++) await nextFrame();
    // Late layout inside the last turn, with no update of the transcript.
    [
      ...el.shadowRoot!.querySelectorAll<HTMLElement>('li.row'),
    ].pop()!.style.paddingBottom = '700px';
    box.dispatchEvent(new Event('scroll'));
    await nextFrame();
    await nextFrame();
    await el.updateComplete;
    expect(text(el)).to.contain('Following live');
    expect(box.scrollHeight - box.scrollTop - box.clientHeight).to.be.at.most(
      1
    );
    // A small wheel up is a person: it holds, even close to the end.
    box.dispatchEvent(new WheelEvent('wheel', { deltaY: -10 }));
    box.scrollTop -= 10;
    await nextFrame();
    await el.updateComplete;
    expect(text(el)).to.contain('Paused');
  });

  it('starts counting afresh after scrolling back to the end', async () => {
    const el = await mount();
    const box = el.shadowRoot!.querySelector<HTMLElement>('.scroller')!;
    box.style.maxHeight = '240px';
    const long = (n: number) => turn(n, { answer: 'long answer '.repeat(200) });
    const frames = async () => {
      for (let i = 0; i < 4; i++) await nextFrame();
      await el.updateComplete;
    };
    const leave = async () => {
      box.dispatchEvent(new WheelEvent('wheel', { deltaY: -200 }));
      box.scrollTop -= 200;
      await frames();
      expect(text(el)).to.contain('Paused');
    };
    el.arrive([long(3), long(4)]);
    await frames();
    await leave();
    el.arrive([long(5), long(6)]);
    await frames();
    expect(text(el)).to.contain('2 new turns');
    box.scrollTop = box.scrollHeight;
    await frames();
    expect(text(el)).to.contain('Following live');
    await leave();
    expect(text(el)).not.to.contain('new turn');
    el.arrive([long(7)]);
    await frames();
    expect(text(el)).to.contain('1 new turn,');
  });

  it('withdraws earlier spend on an empty refused delta and tolerates missing values', async () => {
    expect(
      turnFacts(turn(1, { estimated_cost: undefined, total_tokens: undefined }))
    ).to.contain('Not metered');
    respond = () =>
      json(
        page([turn(1, { estimated_cost: 2, total_tokens: 70 })], {
          cost_withheld: false,
        })
      );
    const el = await mount();
    expect(text(el)).to.contain('$2.0000');
    respond = () => json(page([], { cost_withheld: true }));
    await el.delta();
    await el.updateComplete;
    expect(text(el)).not.to.contain('$2.0000');
    expect(text(el)).to.contain('70 tokens');
  });

  it('says a reply is covered only when its own requests say so', () => {
    const say = (facts: Partial<ReaderTurn>) =>
      turnFacts(turn(1, { estimated_cost: 0, request_count: 2, ...facts }))
        .split(' · ')
        .slice(2)
        .join(' · ');
    expect(say({ covered_requests: 2 })).to.equal(
      '46 tokens · Covered by subscription'
    );
    expect(say({ covered_requests: 1 })).to.equal(
      '46 tokens · 1 of 2 requests covered by subscription'
    );
    // Not every request could be matched: neither covered nor free.
    expect(say({ covered_requests: null })).to.equal(
      '46 tokens · Cost not known'
    );
    // A real rate of zero, and an older server, stay as they were.
    expect(say({ covered_requests: 0 })).to.equal('est. $0.0000');
    expect(say({})).to.equal('est. $0.0000');
    expect(say({ covered_requests: 1, estimated_cost: 0.5 })).to.equal(
      'est. $0.5000, plus subscription'
    );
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
  const range = (from: number, to: number) =>
    Array.from({ length: to - from + 1 }, (_, i) => turn(from + i));
  it('says once that an ended session has no turns, and leaves no gap', async () => {
    respond = () => json(page([]));
    const el = await mount();
    expect(el.shadowRoot!.textContent).to.contain('no recorded turns yet.');
    el.ended = true;
    await el.updateComplete;
    const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('This session has no recorded turns.');
    expect(text).not.to.contain('0 turns');
    const box = el.shadowRoot!.querySelector<HTMLElement>('.scroller')!;
    expect(box.offsetHeight).to.be.below(120);
  });

  const mounted = (el: Element) =>
    [...el.shadowRoot!.querySelectorAll<HTMLElement>('li[data-turn]')].map(
      (row) => row.dataset.turn
    );
  const button = (el: Element, id: string) =>
    el.shadowRoot!.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`);

  it('reads a hosted thread by conversation with turn-number cursors', async () => {
    const conversation = '20000000-0000-4000-8000-000000000002';
    respond = (url) =>
      url.searchParams.has('before')
        ? json(page([turn(1)]))
        : json(page([turn(2), turn(3)], { next_before: '2' }));
    const el = await fixture<SessionLiveTranscript>(
      html`<session-live-transcript
        .conversationId=${conversation}
        agentName="Example flow"
      ></session-live-transcript>`
    );
    await waitUntil(() => text(el).includes('Prompt 3'));
    expect(urls[0].pathname).to.equal(
      `/api/v1/flow-conversations/${conversation}/turns`
    );
    button(el, 'earlier-turns')!.click();
    await waitUntil(() => text(el).includes('Prompt 1'));
    expect(urls.at(-1)!.searchParams.get('before')).to.equal('2');
    expect(turnCursor(turn(7), true)).to.equal('7');
    expect(turnCursor(turn(7), false)).to.equal('t7');
  });

  it('keeps every turn reachable when paging past the mount cap', async () => {
    respond = (url) => {
      if (url.searchParams.get('before') === 't101')
        return json(page(range(51, 100), { next_before: 't51' }));
      if (url.searchParams.get('after') === 't250')
        return json(page(range(251, 300)));
      return json(page(range(101, 300), { next_before: 't101' }));
    };
    const el = await mount();
    expect(mounted(el)).to.have.length(MAX_MOUNTED_TURNS);
    button(el, 'earlier-turns')!.click();
    await waitUntil(() => mounted(el)[0] === 't51');
    // The newest 50 were dropped to stay under the cap; Later brings them back.
    expect(mounted(el)).to.have.length(MAX_MOUNTED_TURNS);
    expect(mounted(el).at(-1)).to.equal('t250');
    expect(text(el)).to.contain('Paused');
    button(el, 'later-turns')!.click();
    await waitUntil(() => mounted(el).at(-1) === 't300');
    expect(urls.at(-1)!.searchParams.get('after')).to.equal('t250');
    expect(mounted(el)[0]).to.equal('t101');
    expect(button(el, 'later-turns')).to.equal(null);
    // The dropped oldest turns stay one click away.
    respond = () => json(page(range(51, 100), { next_before: 't51' }));
    button(el, 'earlier-turns')!.click();
    await waitUntil(() => urls.at(-1)!.searchParams.has('before'));
    expect(urls.at(-1)!.searchParams.get('before')).to.equal('t101');
  });

  it('never appends past a gap and rereads the latest on jump', async () => {
    respond = (url) =>
      url.searchParams.has('around')
        ? json(page(range(1, 50), { next_after: 't50' }))
        : json(page(range(60, 80)));
    const el = await mount('t10');
    expect(button(el, 'later-turns')).to.exist;
    el.arrive([turn(81), turn(10, { answer: 'Edited 10' })]);
    await el.updateComplete;
    expect(mounted(el)).not.to.include('t81');
    expect(text(el)).to.contain('Edited 10');
    expect(button(el, 'jump-latest')!.textContent).to.contain('1 new');
    button(el, 'jump-latest')!.click();
    await waitUntil(() => mounted(el).at(-1) === 't80');
    const last = urls.at(-1)!;
    expect(last.searchParams.has('after')).to.equal(false);
    expect(last.searchParams.has('around')).to.equal(false);
  });

  it('moves the earlier cursor when live arrivals push turns out', async () => {
    respond = () => json(page(range(1, MAX_MOUNTED_TURNS)));
    const el = await mount();
    expect(button(el, 'earlier-turns')).to.equal(null);
    el.arrive([turn(MAX_MOUNTED_TURNS + 1)]);
    await el.updateComplete;
    expect(mounted(el)[0]).to.equal('t2');
    respond = () => json(page([turn(1)]));
    button(el, 'earlier-turns')!.click();
    await waitUntil(() => mounted(el)[0] === 't1');
    expect(urls.at(-1)!.searchParams.get('before')).to.equal('t2');
  });
});
