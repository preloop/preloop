import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../test-helpers/live-gap';
import './working-now';
import type { WorkingNow } from './working-now';

const row = (n: number) => ({
  id: `session-${n}`,
  agent_name: `Example agent ${n}`,
  agent_kind: 'codex',
  display_title: `Task ${n}`,
});

describe('working-now', () => {
  let bodies: Record<string, unknown>[];
  let reply: () => Response;
  const session = (permissions: string[] | null) =>
    setConsoleSession({
      enabled: true,
      permissions,
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
  const page = (total: number) =>
    new Response(
      JSON.stringify({
        items: [1, 2, 3].slice(0, total).map(row),
        total,
        next_cursor: null,
      })
    );
  const mount = () => fixture<WorkingNow>(html`<working-now></working-now>`);
  const text = (el: WorkingNow) =>
    el.shadowRoot!.textContent!.replace(/\s+/g, ' ').trim();

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    bodies = [];
    session(['view_runtime_sessions']);
    sinon.stub(window, 'fetch').callsFake(async (_input, init) => {
      bodies.push(JSON.parse(String(init?.body)));
      return reply();
    });
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.clear();
  });

  it('names what agents are doing and links to Live, without moving the page', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    (window.fetch as sinon.SinonStub).callsFake(async (_input, init) => {
      bodies.push(JSON.parse(String(init?.body)));
      await gate;
      return page(12);
    });
    const el = await mount();
    const before = el.getBoundingClientRect().height;
    release();
    await waitUntil(() => text(el).includes('12 working now'));
    expect(text(el)).to.contain('Example agent 1: Task 1');
    expect(text(el)).to.contain('9 more');
    expect(el.getBoundingClientRect().height).to.equal(before);
    expect(bodies).to.have.length(1);
    expect(bodies[0]).to.deep.include({ limit: 3 });
    expect(
      [...el.shadowRoot!.querySelectorAll('a')].at(-1)!.getAttribute('href')
    ).to.equal('/console/sessions?status=live');
  });

  it('does not repeat a name the title already starts with', async () => {
    reply = () =>
      new Response(
        JSON.stringify({
          items: [
            {
              ...row(1),
              agent_name: 'Review',
              display_title: 'Review: Tidy cache keys',
            },
          ],
          total: 1,
          next_cursor: null,
        })
      );
    const el = await mount();
    await waitUntil(() => text(el).includes('1 working now'));
    expect(text(el)).to.contain('Review: Tidy cache keys');
    expect(text(el)).not.to.contain('Review: Review');
  });

  it('says how many subagents run inside the sessions it counts', async () => {
    reply = () =>
      new Response(
        JSON.stringify({
          items: [row(1)],
          total: 1,
          nested: 4,
          next_cursor: null,
        })
      );
    const el = await mount();
    await waitUntil(() =>
      text(el).includes('1 working now · 4 subagents inside')
    );
    expect(bodies[0]).to.deep.include({ nest: true });
  });

  it('reads again after the live connection came back, and keeps its height', async () => {
    startLive();
    try {
      reply = () => page(1);
      const el = await mount();
      await waitUntil(() => text(el).includes('1 working now'));
      const before = el.getBoundingClientRect().height;
      reply = () => page(3);
      dropLive();
      returnLive();
      await waitUntil(() => text(el).includes('3 working now'));
      expect(bodies).to.have.length(2);
      expect(el.getBoundingClientRect().height).to.equal(before);
    } finally {
      endLive();
    }
  });

  it('says so when nothing is live', async () => {
    reply = () => page(0);
    const el = await mount();
    await waitUntil(() => text(el).includes('No live sessions.'));
  });

  it('offers a retry after a failure and nothing after a refusal', async () => {
    reply = () => new Response('{}', { status: 500 });
    const el = await mount();
    await waitUntil(() => text(el).includes('Could not check'));
    reply = () => new Response('{}', { status: 403 });
    el.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => text(el) === '');
  });

  it('reads nothing without permission to see sessions', async () => {
    session(['view_agents']);
    const el = await mount();
    expect(text(el)).to.equal('');
    expect(bodies).to.have.length(0);
  });

  it('gives the first task its own line on a phone, at one height in every state', async () => {
    await setViewport({ width: 390, height: 844 });
    try {
      const hold = Promise.withResolvers<void>();
      sinon.restore();
      sinon.stub(window, 'fetch').callsFake(async () => {
        await hold.promise;
        return page(11);
      });
      const el = await mount();
      const root = el.shadowRoot!;
      const before = root.querySelector('p')!.offsetHeight;
      hold.resolve();
      await waitUntil(() => root.querySelector('.rows a'));
      expect(root.querySelector('p')!.offsetHeight).to.equal(before);
      const task = root.querySelector('.rows')!;
      const count = root.querySelector('strong')!.getBoundingClientRect();
      expect(task.getBoundingClientRect().top).to.be.at.least(count.bottom - 2);
      expect(task.scrollWidth).to.be.at.most(task.clientWidth);
      expect(
        [...root.querySelectorAll('.rows a')].filter((a) => a.checkVisibility())
      ).to.have.length(1);
      const live = root.querySelector('a[href*="status=live"]')!;
      expect(
        Math.abs(live.getBoundingClientRect().top - count.top)
      ).to.be.below(4);
    } finally {
      await setViewport({ width: 800, height: 600 });
    }
  });
});
