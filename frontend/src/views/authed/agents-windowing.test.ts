import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { exampleAgent, settleAgents } from '../../test-helpers/agents-page';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import type { AgentsView } from './agents-view';
import './agents-view';

const TOTAL = 400;

describe('Agents page with hundreds of agents (#3749)', () => {
  let fetchStub: sinon.SinonStub;
  let viewport: { width: number; height: number };
  let page: HTMLElement;
  let el: AgentsView;
  let root: ShadowRoot;
  let total: number;

  before(loadShoelaceTokens);

  beforeEach(async () => {
    total = TOTAL;
    localStorage.setItem('accessToken', 'test-access-token');
    viewport = { width: innerWidth, height: innerHeight };
    await setViewport({ width: 1440, height: 900 });
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      const offset = Number(url.searchParams.get('offset') ?? 0);
      const limit = Number(url.searchParams.get('limit') ?? 50);
      const body =
        url.pathname === '/api/v1/agents'
          ? {
              total,
              limit,
              offset,
              items: Array.from(
                { length: Math.min(limit, total - offset) },
                (_, i) => exampleAgent(offset + i)
              ),
            }
          : url.pathname.endsWith('/discovery-candidates')
            ? { items: [], total: 0, truncated: false }
            : url.pathname.endsWith('/profile')
              ? { is_superuser: true }
              : [];
      return new Response(JSON.stringify(body), {
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });

  afterEach(async () => {
    fetchStub.restore();
    localStorage.clear();
    history.replaceState(null, '', location.pathname);
    await setViewport(viewport);
  });

  /** Mounts the page in a scrolling outlet, as the console shell does. */
  async function mount(
    view: 'list' | 'cards',
    count = total,
    width = 1400
  ): Promise<void> {
    localStorage.setItem('preloop.agents.view_mode', view);
    page = await fixture(
      html`<div style="height: 900px; width: ${width}px; overflow-y: auto">
        <agents-view></agents-view>
      </div>`
    );
    el = page.querySelector('agents-view')!;
    root = el.shadowRoot!;
    await waitUntil(() => el['agents'] && !el['loading']);
    while (el['agents']!.items.length < count) await el['loadMoreAgents']();
    await settle();
  }

  const settle = () => settleAgents(el);

  async function scrollTo(top: number): Promise<void> {
    page.scrollTop = top;
    await settle();
  }

  const items = () => [
    ...root.querySelectorAll<HTMLElement>('[data-selection-id]'),
  ];
  const item = (index: number) =>
    root.querySelector<HTMLElement>(`[data-selection-id="agent-${index}"]`);
  const onScreen = (node: HTMLElement | null) => {
    if (!node) return false;
    const box = node.getBoundingClientRect();
    const port = page.getBoundingClientRect();
    return box.bottom > port.top && box.top < port.bottom;
  };
  /** The drawn items cover the screen: no spacer is in view. */
  const covered = () =>
    [...root.querySelectorAll<HTMLElement>('[aria-hidden="true"][style]')]
      .filter((node) => node.style.overflowAnchor === 'none')
      .every((node) => !onScreen(node));

  for (const view of ['list', 'cards'] as const) {
    describe(view, () => {
      it('draws the items near the screen and keeps the length of the page', async () => {
        await mount(view, 50);
        expect(items(), 'a first page is drawn whole').to.have.length(50);
        const perItem = page.scrollHeight / 50;

        await mount(view);
        expect(el['agents']!.items).to.have.length(TOTAL);
        expect(items().length).to.be.lessThan(80);
        expect(onScreen(item(0))).to.equal(true);
        expect(page.scrollHeight).to.be.greaterThan(perItem * TOTAL * 0.75);
      });

      it('scrolls with the page, not in a box of its own', async () => {
        await mount(view);
        for (
          let node: HTMLElement | null = item(0)!;
          node && node !== el;
          node = node.parentElement
        )
          expect(node.scrollHeight, node.className).to.be.at.most(
            node.clientHeight + 1
          );
        await scrollTo(page.scrollHeight);
        expect(onScreen(item(TOTAL - 1)) || !!item(TOTAL - 1)).to.equal(true);
      });

      it('never leaves a blank part on the screen', async () => {
        await mount(view);
        for (const part of [0.1, 0.5, 0.97, 0.3, 0]) {
          await scrollTo(page.scrollHeight * part);
          expect(covered(), `at ${part}`).to.equal(true);
          expect(items().length).to.be.lessThan(80);
        }
      });

      it('keeps what is on the screen in place on the way back up', async () => {
        await mount(view);
        await scrollTo(page.scrollHeight * 0.6);
        for (let step = 0; step < 12; step++) {
          const seen = items().filter(onScreen)[0];
          const before = seen.getBoundingClientRect().top;
          await scrollTo(page.scrollTop - 150);
          if (!seen.isConnected) continue;
          expect(
            Math.abs(seen.getBoundingClientRect().top - before - 150),
            `step ${step}`
          ).to.be.at.most(2);
        }
      });

      it('keeps the focused item, and a selection, off the screen', async () => {
        await mount(view);
        item(2)!.focus();
        root
          .querySelector<HTMLElement>(
            '[data-selection-id="agent-9"] list-select-checkbox'
          )!
          .shadowRoot!.querySelector('sl-checkbox')!
          .click();
        item(2)!.focus();
        await scrollTo(page.scrollHeight * 0.5);
        expect(root.activeElement).to.equal(item(2));
        expect(item(9)).to.equal(null);
        expect(el['selection'].selectedIds).to.deep.equal(['agent-9']);
        await scrollTo(0);
        expect(root.activeElement).to.equal(item(2));
        expect(
          item(9)!.querySelector('list-select-checkbox')!.checked
        ).to.equal(true);
      });

      it('comes back to the same agent after a visit elsewhere', async () => {
        await mount(view);
        await scrollTo(page.scrollHeight * 0.4);
        const seen = items().filter(onScreen)[2];
        const id = seen.dataset.selectionId!;
        const top = seen.getBoundingClientRect().top;
        history.replaceState(null, '', '/console/agents');
        await el.onBeforeLeave();
        page.remove();

        await mount(view, 50);
        await waitUntil(
          () => !el['restoreListPosition'] && !el['restoringListPosition'],
          'position restored',
          { timeout: 5000 }
        );
        await settle();
        const again = root.querySelector<HTMLElement>(
          `[data-selection-id="${id}"]`
        );
        expect(again, 'the agent is drawn').to.exist;
        expect(
          Math.abs(again!.getBoundingClientRect().top - top)
        ).to.be.at.most(2);
      });
    });
  }

  // A narrow table lays its rows out as grids; a phone gets cards.
  for (const [device, width] of [
    ['tablet', 1000],
    ['phone', 390],
  ] as const)
    it(`draws only what is near the screen on a ${device}`, async () => {
      await setViewport({ width, height: 900 });
      await mount('list', 200, width);
      expect(!!root.querySelector('.cards')).to.equal(device === 'phone');

      async function checkWindow(part: number): Promise<void> {
        const count = el['agents']!.items.length;
        await scrollTo(page.scrollHeight * part);
        // At the loaded end, the next page can arrive after scrollTo
        // settles. Measure its rows after the read and anchor restore.
        if (part === 1 && count < total) {
          await waitUntil(
            () =>
              el['agents']!.items.length > count && !el['loadingMoreAgents'],
            `loaded past ${count} agents`
          );
          await settle();
        }
        expect(covered(), `at ${part} of ${count}`).to.equal(true);
        expect(items().length).to.be.lessThan(60);
        if (part === 1)
          expect(onScreen(item(count - 1)), `agent ${count - 1}`).to.equal(
            true
          );
      }

      await checkWindow(0.5);
      while (el['agents']!.items.length < total) await checkWindow(1);
      await checkWindow(1);
      await checkWindow(0.2);
      await checkWindow(0);
    });

  for (const view of ['list', 'cards'] as const)
    it(`keeps the page as small with 1,000 agents as with 100 (${view})`, async () => {
      const elements = () => {
        let count = 0;
        const walk = (node: Element | ShadowRoot) => {
          for (const child of node.querySelectorAll('*')) {
            count++;
            if (child.shadowRoot) walk(child.shadowRoot);
          }
        };
        walk(root);
        return count;
      };
      total = 1000;
      await mount(view, 100);
      const few = elements();
      await mount(view, 1000);
      expect(el['agents']!.items).to.have.length(1000);
      expect(elements()).to.be.lessThan(few * 1.2);
    });

  it('moves through every loaded row with the keyboard', async () => {
    await mount('list');
    item(0)!.focus();
    await sendKeys({ press: 'End' });
    await waitUntil(() => root.activeElement === item(TOTAL - 1));
    await settle();
    expect(onScreen(item(TOTAL - 1))).to.equal(true);
    await sendKeys({ press: 'ArrowUp' });
    await waitUntil(() => root.activeElement === item(TOTAL - 2));
    await sendKeys({ press: 'Home' });
    await waitUntil(() => root.activeElement === item(0));
    await settle();
    expect(onScreen(item(0))).to.equal(true);
    for (let i = 1; i <= 40; i++) {
      await sendKeys({ press: 'ArrowDown' });
      await waitUntil(() => root.activeElement === item(i), `row ${i}`);
    }
    const table = root.querySelector('table')!;
    expect(table.getAttribute('aria-rowcount')).to.equal(String(TOTAL + 1));
    expect(item(40)!.getAttribute('aria-rowindex')).to.equal('42');
  });

  it('keeps cards lined up when the width changes how many fit', async () => {
    await mount('cards');
    const columns = () =>
      new Set(items().map((card) => card.getBoundingClientRect().left)).size;
    const wide = columns();
    await scrollTo(page.scrollHeight * 0.5);
    page.style.width = '760px';
    await settle();
    expect(columns()).to.be.lessThan(wide);
    expect(covered()).to.equal(true);
    // Each drawn row is full, so no card sits beside a hole.
    const lines = new Map<number, number>();
    for (const card of items()) {
      const top = Math.round(card.getBoundingClientRect().top);
      lines.set(top, (lines.get(top) ?? 0) + 1);
    }
    expect([...new Set(lines.values())]).to.deep.equal([columns()]);
  });

  it('keeps a card the reader opened open', async () => {
    await mount('cards');
    item(1)!.querySelector('summary')!.click();
    await settle();
    await scrollTo(page.scrollHeight * 0.5);
    expect(item(1)).to.equal(null);
    await scrollTo(0);
    expect(item(1)!.querySelector('details')!.open).to.equal(true);
  });

  it('gives every agent its own place on the canvas', () => {
    // Each load lays the canvas out, whichever view is shown.
    const view = document.createElement('agents-view');
    for (const count of [1, 5, 9, 60, 400]) {
      const places = Object.values(
        view['computeFittedLayout'](
          Array.from({ length: count }, (_, i) => ({ id: `agent-${i}` }))
        )
      );
      expect(places).to.have.length(count);
      places.forEach((a, i) =>
        places.slice(i + 1).forEach((b) => {
          if (Math.abs(a.x - b.x) < 368 && Math.abs(a.y - b.y) < 284)
            throw new Error(`overlap among ${count}`);
        })
      );
    }
  });
});
