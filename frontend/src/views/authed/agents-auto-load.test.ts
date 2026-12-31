import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { exampleAgent, settleAgents } from '../../test-helpers/agents-page';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import type { AgentsView } from './agents-view';
import './agents-view';

type Agent = ReturnType<typeof exampleAgent>;
interface Read {
  offset: number;
  limit: number;
  query: string | null;
}

describe('Agents page loading', () => {
  let fetchStub: sinon.SinonStub;
  let viewport: { width: number; height: number };
  let page: HTMLElement;
  let el: AgentsView;
  let root: ShadowRoot;
  let fleet: Agent[];
  let reads: Read[];
  /** Replaces the answer to one read, or delays it. */
  let answer: (read: Read) => Response | Promise<Response | void> | void;

  before(loadShoelaceTokens);

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    viewport = { width: innerWidth, height: innerHeight };
    await setViewport({ width: 1440, height: 900 });
    fleet = Array.from({ length: 400 }, (_, i) => exampleAgent(i));
    reads = [];
    answer = () => undefined;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname === '/api/v1/agents') {
        const read = {
          offset: Number(url.searchParams.get('offset') ?? 0),
          limit: Number(url.searchParams.get('limit')),
          query: url.searchParams.get('query'),
        };
        reads.push(read);
        return (await answer(read)) || served(read);
      }
      if (url.pathname.endsWith('/gateway-usage/summary')) {
        return Response.json({ token_usage: { total_tokens: 0 } });
      }
      return Response.json(
        url.pathname.endsWith('/discovery-candidates')
          ? { items: [], total: 0, truncated: false }
          : url.pathname.endsWith('/profile')
            ? { is_superuser: true }
            : []
      );
    });
  });

  afterEach(async () => {
    fetchStub.restore();
    localStorage.clear();
    history.replaceState(null, '', location.pathname);
    await setViewport(viewport);
  });

  function served({ offset, limit, query }: Read): Response {
    const found = fleet.filter(
      (row) => !query || row.display_name.includes(query)
    );
    return Response.json({
      total: found.length,
      limit,
      offset,
      items: found.slice(offset, offset + limit),
    });
  }

  async function mount(
    view: 'list' | 'cards' | 'canvas',
    height = 900
  ): Promise<void> {
    localStorage.setItem('preloop.agents.view_mode', view);
    page = await fixture(
      html`<div style="height: ${height}px; width: 1400px; overflow-y: auto">
        <agents-view></agents-view>
      </div>`
    );
    el = page.querySelector('agents-view')!;
    root = el.shadowRoot!;
    await waitUntil(() => el['agents'] && !el['loading']);
    await settle();
  }

  const settle = () => settleAgents(el);
  const offsets = () => reads.map((read) => read.offset);
  const loaded = () => el['agents']!.items.length;
  const end = () => root.querySelector<HTMLElement>('.load-more');
  const status = () =>
    end()?.querySelector('[role="status"]')?.textContent?.trim();

  async function scrollTo(top: number): Promise<void> {
    page.scrollTop = top;
    await settle();
  }
  const toEnd = () => scrollTo(page.scrollHeight);
  async function loadTo(count: number): Promise<void> {
    while (loaded() < count) await el['loadMoreAgents']();
    await settle();
  }

  /** Holds back the reads that match until the returned function is called. */
  function hold(match: (read: Read) => boolean): () => void {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    answer = (read) => (match(read) ? gate : undefined);
    return release;
  }

  const canvasButton = () =>
    root.querySelector<HTMLElement>('sl-button[slot="actions"]');

  it('pages the canvas by keyboard without moving existing nodes', async () => {
    fleet = fleet.slice(0, 101);
    await mount('canvas');
    await waitUntil(() => !el['animatePositionFrameId']);
    expect(offsets()).to.deep.equal([0]);
    const button = canvasButton();
    expect(button?.textContent?.trim()).to.equal('Load more agents');
    const moved = { x: 123, y: -456 };
    el['nodePositions']['agent-0'] = moved;
    const release = hold(({ offset }) => offset === 50);
    button!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => el['loadingMoreAgents']);
    release();
    await waitUntil(() => loaded() === 100);
    await settle();
    expect(el['nodePositions']['agent-0']).to.deep.equal(moved);
    expect(root.querySelectorAll('.agent-node').length).to.be.lessThan(100);
    expect(root.activeElement).to.equal(button);
    await sendKeys({ press: 'Space' });
    await waitUntil(() => loaded() === 101);
    await settle();
    expect(offsets()).to.deep.equal([0, 50, 100]);
    expect(canvasButton()).to.be.null;
    const last = el['nodePositions']['agent-100'];
    el['translateX'] = 300 - last.x * el['scale'];
    el['translateY'] = 300 - last.y * el['scale'];
    await settle();
    expect(root.querySelector('.canvas-content')?.textContent).to.include(
      'Example agent 100'
    );
  });

  it('retries the same canvas page after a failed read', async () => {
    await mount('canvas');
    answer = () => new Response('{}', { status: 500 });
    canvasButton()!.click();
    await waitUntil(
      () => canvasButton()?.textContent?.trim() === 'Retry loading agents'
    );
    answer = () => undefined;
    canvasButton()!.click();
    await waitUntil(() => loaded() === 100);
    expect(offsets()).to.deep.equal([0, 50, 50]);
  });

  for (const view of ['list', 'cards'] as const)
    describe(view, () => {
      it('loads the next agents near the end, and not before', async () => {
        await mount(view);
        const last = page.scrollHeight - page.clientHeight;
        await scrollTo(last - 1100);
        expect(offsets()).to.deep.equal([0]);

        await scrollTo(last - 700);
        await waitUntil(() => loaded() === 100);
        await settle();
        expect(offsets()).to.deep.equal([0, 50]);
        expect(root.querySelector('.load-more sl-button')).to.equal(null);
      });

      it('shows that it is loading, asks once and does not move the page', async () => {
        await mount(view);
        const release = hold((read) => read.offset === 50);
        const height = page.scrollHeight;
        await toEnd();
        expect(status()).to.equal('Loading more agents…');
        expect(end()!.querySelector('sl-spinner')).to.exist;
        const port = page.getBoundingClientRect();
        expect(end()!.getBoundingClientRect().top).to.be.lessThan(port.bottom);
        expect(page.scrollHeight).to.equal(height);

        await scrollTo(height - 1200);
        await toEnd();
        expect(offsets()).to.deep.equal([0, 50]);
        const top = page.scrollTop;

        release();
        await waitUntil(() => loaded() === 100);
        await settle();
        expect(status()).to.equal('');
        expect(root.querySelector('.load-more sl-spinner')).to.equal(null);
        expect(Math.abs(page.scrollTop - top)).to.be.at.most(2);
      });

      it('fills a tall screen without loading every agent', async () => {
        await mount(view, 6500);
        await waitUntil(() => page.scrollHeight > page.clientHeight);
        await settle();
        await settle();
        expect(loaded()).to.be.within(100, 200);
      });

      it('stops at the last agent', async () => {
        fleet = fleet.slice(0, 60);
        await mount(view);
        await toEnd();
        await waitUntil(() => loaded() === 60);
        await toEnd();
        expect(end()).to.equal(null);
        expect(offsets()).to.deep.equal([0, 50]);
      });
    });

  it('stops when a page brings nothing new', async () => {
    await mount('list');
    answer = (read) =>
      read.offset ? served({ ...read, offset: 0 }) : undefined;
    await toEnd();
    await waitUntil(() => !end());
    await toEnd();
    expect(offsets()).to.deep.equal([0, 50]);
    expect(loaded()).to.equal(50);
  });

  it('waits for the reader after a failure', async () => {
    await mount('list');
    answer = (read) =>
      read.offset ? new Response('{}', { status: 500 }) : undefined;
    await toEnd();
    await waitUntil(() => status() === 'Could not load more agents.');
    await scrollTo(0);
    await toEnd();
    expect(offsets()).to.deep.equal([0, 50]);
    expect(loaded()).to.equal(50);

    answer = () => undefined;
    end()!.querySelector('sl-button')!.click();
    await waitUntil(() => loaded() === 100);
    await settle();
    expect(status()).to.equal('');
  });

  it('drops a page of the old filter and goes on with the new one', async () => {
    await mount('list');
    const release = hold((read) => !read.query && read.offset === 50);
    await toEnd();
    expect(offsets()).to.deep.equal([0, 50]);
    el['searchQuery'] = '1';
    await el['loadAgents']();
    await settle();
    release();
    await settle();
    expect(loaded()).to.equal(50);

    await toEnd();
    await waitUntil(() => loaded() === 100);
    expect(reads.at(-1)).to.deep.equal({ offset: 50, limit: 50, query: '1' });
    expect(
      el['agents']!.items.every((row) => row.display_name.includes('1'))
    ).to.equal(true);
  });

  it('loads only what was loaded before when coming back', async () => {
    await mount('list');
    await loadTo(150);
    await scrollTo(3000);
    history.replaceState(null, '', '/console/agents');
    await el.onBeforeLeave();
    page.remove();
    reads = [];

    await mount('list');
    await waitUntil(
      () => !el['restoreListPosition'] && !el['restoringListPosition']
    );
    await settle();
    expect(offsets()).to.deep.equal([0, 50, 100]);
    expect(Math.abs(page.scrollTop - 3000)).to.be.at.most(2);
  });

  it('keeps the place when new agents are sorted in above it', async () => {
    // Names in another order than the server's, so a page lands all over.
    fleet.forEach((row, i) => {
      row.display_name = `Example ${String((i * 149) % 400).padStart(3, '0')}`;
    });
    await mount('list');
    el['agentTable'].setSorting([{ id: 'agent', desc: false }]);
    await settle();
    const release = hold((read) => read.offset === 50);
    await toEnd();
    // Others can still be sorted in below the first row on the screen.
    const seen = [
      ...root.querySelectorAll<HTMLElement>('[data-selection-id]'),
    ].find(
      (row) =>
        row.getBoundingClientRect().bottom > page.getBoundingClientRect().top
    )!;
    const id = seen.dataset.selectionId!;
    const { top } = seen.getBoundingClientRect();
    const scrolled = page.scrollTop;

    release();
    await waitUntil(() => loaded() === 100);
    await settle();
    await settle();
    const again = root.querySelector(`[data-selection-id="${id}"]`)!;
    expect(Math.abs(again.getBoundingClientRect().top - top)).to.be.at.most(2);
    expect(page.scrollTop).to.be.greaterThan(scrolled + 500);
    // The end is still within a screen, but the reader has not moved on.
    expect(offsets()).to.deep.equal([0, 50]);
  });

  describe('live update (#3750)', () => {
    beforeEach(async () => {
      await mount('list');
      await loadTo(250);
      await scrollTo(6000);
      reads = [];
    });

    it('keeps every loaded agent, with new values and without removed ones', async () => {
      const top = page.scrollTop;
      fleet[240] = { ...fleet[240], display_name: 'Renamed agent' };
      fleet = fleet.filter((row) => row.id !== 'agent-120');
      await el['loadAgents'](true);
      await settle();
      const rows = el['agents']!.items;
      expect(rows).to.have.length(250);
      expect(rows.find((row) => row.id === 'agent-240')!.display_name).to.equal(
        'Renamed agent'
      );
      expect(rows.some((row) => row.id === 'agent-120')).to.equal(false);
      expect(el['agents']!.total).to.equal(399);
      expect(Math.abs(page.scrollTop - top)).to.be.at.most(60);
      expect(reads).to.deep.equal([
        { offset: 0, limit: 100, query: null },
        { offset: 100, limit: 100, query: null },
        { offset: 200, limit: 50, query: null },
      ]);
    });

    it('keeps an agent that moves up the list between two reads', async () => {
      const release = hold((read) => read.offset > 0);
      const update = el['loadAgents'](true);
      await waitUntil(() => reads.length === 3);
      // Agent 230 becomes active after the first page was read without it.
      const [active] = fleet.splice(230, 1);
      fleet.unshift(active);
      release();
      await update;
      expect(loaded()).to.equal(250);
      expect(
        el['agents']!.items.some((row) => row.id === 'agent-230')
      ).to.equal(true);
    });

    it('keeps agents that load while it is under way', async () => {
      const release = hold((read) => read.limit === 100);
      const update = el['loadAgents'](true);
      await waitUntil(() => reads.length === 3);
      await el['loadMoreAgents']();
      expect(loaded()).to.equal(300);
      release();
      await update;
      expect(loaded()).to.equal(300);
    });
  });
});
