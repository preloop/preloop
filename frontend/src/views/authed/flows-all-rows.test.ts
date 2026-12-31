import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { flowListResponse } from '../../test-helpers/flow-list-server';
import { reachMenu } from '../../test-helpers/reach-menu';
import { bulkActionButton, bulkCountText } from '../../utils/test-bulk-bar';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import type { FlowsView } from './flows-view';
import './flows-view';

function exampleFlow(index: number) {
  return {
    id: `flow-${index}`,
    name: `Example flow ${String(index).padStart(4, '0')}`,
    description: index % 7 === 3 ? 'A longer description of this flow.' : null,
    trigger_event_source: 'manual',
    agent_type: 'openhands',
    is_enabled: index % 5 !== 4,
    source_preset_id: index === 420 ? 'preset-late' : null,
    created_at: '2026-01-01T00:00:00',
    execution_stats: {
      since: '2026-01-01T00:00:00',
      runs: index,
      failed: 0,
      cost: index / 100,
      last_run_at: null,
    },
  };
}
type Flow = ReturnType<typeof exampleFlow>;

describe('Classic Flows page with more flows than it loads (#3761)', () => {
  let viewport: { width: number; height: number };
  let page: HTMLElement;
  let el: FlowsView;
  let root: ShadowRoot;
  let fleet: Flow[];
  /** Reads of the list, without those that only count. */
  let reads: URL[];
  let lookups: URL[];
  let groupReads: URL[];
  let groups: Array<{ key: string; label: string }>;
  let writes: Array<{ method: string; id: string }>;
  /** Holds or refuses a read before the server answers it. */
  let meet: (url: URL) => Promise<Response | void> | Response | void;

  before(loadShoelaceTokens);

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    viewport = { width: innerWidth, height: innerHeight };
    await setViewport({ width: 1440, height: 900 });
    reads = [];
    lookups = [];
    groupReads = [];
    groups = [
      { key: 'none', label: 'No preset' },
      { key: 'preset-late', label: 'Late preset' },
    ];
    writes = [];
    meet = () => {};
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const method = init?.method ?? 'GET';
      const path = url.pathname.replace('/api/v1/flows/', '');
      if (method !== 'GET') {
        writes.push({ method, id: path });
        if (method === 'DELETE') fleet = fleet.filter(({ id }) => id !== path);
        else {
          const change = JSON.parse(String(init!.body));
          fleet = fleet.map((flow) =>
            flow.id === path ? { ...flow, ...change } : flow
          );
        }
        return Response.json({});
      }
      if (path === 'groups') {
        groupReads.push(url);
        const start = Number(url.searchParams.get('cursor') ?? 0);
        const end = start + Number(url.searchParams.get('limit'));
        return (
          (await meet(url)) ??
          Response.json({
            items: groups.slice(start, end),
            next_cursor: end < groups.length ? String(end) : null,
          })
        );
      }
      if (path !== 'summary' && path !== 'lookup') return Response.json([]);
      if (path === 'lookup') lookups.push(url);
      else if (url.searchParams.get('limit') !== '0') reads.push(url);
      return (await meet(url)) ?? flowListResponse(fleet, url);
    });
  });

  afterEach(async () => {
    resetConfirmDialogForTests();
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    history.replaceState(null, '', location.pathname);
    await setViewport(viewport);
  });

  async function mount(count: number, view = 'list'): Promise<void> {
    fleet = Array.from({ length: count }, (_, i) => exampleFlow(i));
    localStorage.setItem('preloop.flows.view_mode', view);
    page = await fixture(
      html`<div style="height: 900px; width: 1400px; overflow-y: auto">
        <flows-view></flows-view>
      </div>`
    );
    el = page.querySelector('flows-view')!;
    root = el.shadowRoot!;
    await waitUntil(() => !el['isLoading'], 'loaded', { timeout: 5000 });
    await settle();
  }

  async function settle(): Promise<void> {
    for (let i = 0; i < 3; i++) {
      await el.updateComplete;
      await root.querySelector('data-table')?.updateComplete;
      await nextFrame();
    }
  }
  const count = () => root.querySelector('[slot="count"]')?.textContent?.trim();
  const names = () => el.visibleRows.map((row) => row.name);
  const skips = () =>
    reads.map(({ searchParams: q }) => `${q.get('skip')}+${q.get('limit')}`);
  const idle = () =>
    waitUntil(() => el['rowsCurrent'] && !el['loadingMoreFlows']);
  async function change(update: () => void): Promise<void> {
    update();
    await el.updateComplete;
    await idle();
    await settle();
  }
  const filter = (next: object) =>
    change(() => (el['filters'] = { ...el['filters'], ...next }));
  async function toEnd(): Promise<void> {
    for (let i = 0; i < 60; i++) {
      page.scrollTop = page.scrollHeight;
      await settle();
      await idle();
      await settle();
      if (!root.querySelector('.load-more')) break;
    }
    page.scrollTop = page.scrollHeight;
    await settle();
  }
  const item = (index: number) =>
    root.querySelector<HTMLElement>(`[data-selection-id="flow-${index}"]`);
  const ticked = (index: number) =>
    item(index)?.querySelector('list-select-checkbox')?.checked;
  const bar = () => root.querySelector('list-bulk-bar')!;
  const header = () =>
    root.querySelector<HTMLElement & Record<string, boolean>>(
      'thead list-select-checkbox'
    )!;
  async function selectAll(): Promise<void> {
    el['selection'].toggle('flow-0');
    await settle();
    bar()
      .shadowRoot!.querySelector<HTMLElement>('[data-action="select-all"]')!
      .click();
    await waitUntil(() => !el['selection'].selectingAll);
    await settle();
  }
  const selected = () => el['selection'].count;

  describe('loading', () => {
    it('starts with 50 flows and counts them all', async () => {
      await mount(250);
      expect(names()).to.have.length(50);
      expect(count()).to.equal('250 flows');
      expect(skips()).to.deep.equal(['0+50']);
      const query = reads[0].searchParams;
      expect(query.get('include_stats')).to.equal('true');
      expect(query.getAll('sort')).to.deep.equal(['-last_run', 'flow']);
    });

    for (const [view, total] of [
      ['list', 600],
      ['cards', 250],
    ] as const)
      it(`reaches the last of ${total} flows by scrolling in ${view}`, async () => {
        await mount(total, view);
        await toEnd();
        expect(names()).to.deep.equal(fleet.map((flow) => flow.name));
        expect(item(total - 1)).to.exist;
        expect(reads).to.have.length(total / 50);
        const windows = reads.map((url) => url.searchParams.get('stats_since'));
        expect(new Set(windows), 'one window for all pages').to.have.length(1);
      });

    it('searches, filters and sorts flows it has not loaded', async () => {
      await mount(600);
      await filter({ query: 'flow 0555' });
      expect(names()).to.deep.equal(['Example flow 0555']);
      expect(count()).to.equal('1 of 600 flows');

      await filter({ query: '', statuses: ['paused'] });
      expect(count()).to.equal('120 of 600 flows');
      await filter({ statuses: [], presets: ['preset-late'] });
      expect(names()).to.deep.equal(['Example flow 0420']);

      await filter({ presets: [] });
      await change(() => el.table.setSorting([{ id: 'runs', desc: true }]));
      expect(names()[0]).to.equal('Example flow 0599');
      expect(names()).to.have.length(50);
    });

    it('waits for a pause in typing before it asks', async () => {
      await mount(250);
      reads = [];
      for (const value of ['0', '02', '020']) {
        root
          .querySelector('list-toolbar')!
          .dispatchEvent(
            new CustomEvent('search-change', { detail: { value } })
          );
        await el.updateComplete;
      }
      expect(names(), 'the flows stay meanwhile').to.have.length(50);
      await idle();
      expect(reads.map((url) => url.searchParams.get('search'))).to.deep.equal([
        '020',
      ]);
    });

    it('ignores a late answer to an older search', async () => {
      await mount(250);
      let release!: () => void;
      const held = new Promise<void>((resolve) => (release = resolve));
      meet = (url) =>
        url.searchParams.get('search') === 'flow 0001' ? held : undefined;
      el['filters'] = { ...el['filters'], query: 'flow 0001' };
      await waitUntil(() => reads.length === 2);
      await filter({ query: 'flow 0002' });
      release();
      await settle();
      expect(names()).to.deep.equal(['Example flow 0002']);
    });

    it('says that no flow matches, not that there are none', async () => {
      await mount(250);
      await filter({ query: 'nothing like this' });
      const state = root.querySelector('table-state')!;
      expect(state.getAttribute('kind')).to.equal('no-results');
      expect(count()).to.equal('0 of 250 flows');
      expect(root.querySelector('list-toolbar'), 'the way back').to.exist;
      await filter({ query: '' });
      expect(names()).to.have.length(50);
    });

    it('offers the types of flows it has not loaded', async () => {
      await mount(600);
      const types = () =>
        [...root.querySelectorAll('.preset-filter sl-option')].map((option) =>
          option.textContent!.trim()
        );
      expect(types()).to.deep.equal(['Custom flow']);
      root
        .querySelector('.preset-filter')!
        .dispatchEvent(new CustomEvent('sl-show'));
      await waitUntil(() => types().length === 2);
      expect(types()).to.deep.equal(['Late preset', 'Custom flow']);
      await filter({ presets: ['preset-late'] });
      expect(types(), 'a filter keeps the other types').to.have.length(2);
    });

    const openTypes = () =>
      root
        .querySelector('.preset-filter')!
        .dispatchEvent(new CustomEvent('sl-show'));

    it('offers every type when there are more than one read returns', async () => {
      await mount(600);
      groups = Array.from({ length: 250 }, (_, i) => ({
        key: `preset-${i}`,
        label: `Preset ${i}`,
      }));
      openTypes();
      const offered = () =>
        [...root.querySelectorAll('.preset-filter sl-option')].map((option) =>
          option.textContent!.trim()
        );
      await waitUntil(() => offered().includes('Preset 249'));
      expect(offered(), 'and "Custom flow"').to.have.length(251);
      expect(
        groupReads.map((url) => url.searchParams.get('cursor'))
      ).to.deep.equal([null, '100', '200']);
    });

    it('stops reading types when the server repeats itself', async () => {
      await mount(600);
      meet = (url) =>
        url.pathname.endsWith('/groups')
          ? Response.json({ items: groups, next_cursor: '100' })
          : undefined;
      openTypes();
      await waitUntil(() => groupReads.length === 2);
      await settle();
      expect(groupReads).to.have.length(2);
    });

    it('offers to try again when the next flows fail to load', async () => {
      await mount(250);
      meet = () => Response.json({}, { status: 500 });
      page.scrollTop = page.scrollHeight;
      await waitUntil(() => el['moreFlowsFailed']);
      await settle();
      expect(names(), 'the loaded flows stay').to.have.length(50);
      const more = root.querySelector('.load-more')!;
      expect(more.textContent).to.contain('Could not load more flows.');
      const failed = reads.length;
      await settle();
      expect(reads, 'it does not keep asking').to.have.length(failed);
      meet = () => {};
      more.querySelector('sl-button')!.click();
      await waitUntil(() => names().length === 100);
    });

    it('shows an error instead of the flows of another search', async () => {
      await mount(250);
      meet = () => Response.json({}, { status: 500 });
      el['filters'] = { ...el['filters'], query: 'flow 0001' };
      await waitUntil(() => el['loadError']);
      await settle();
      expect(names()).to.have.length(0);
      expect(root.textContent).to.contain('Could not load your flows');
      meet = () => {};
      root.querySelector<HTMLElement>('.empty-cta-btn')!.click();
      await waitUntil(() => names().length === 1);
    });

    it('reads the loaded flows again on a live update', async () => {
      await mount(600);
      page.scrollTop = page.scrollHeight;
      await waitUntil(() => names().length === 100);
      await settle();
      const top = page.scrollTop;
      reads = [];
      fleet[70] = { ...fleet[70], description: 'Changed elsewhere' };
      await el['refreshSummaryStats']();
      await settle();
      expect(skips()).to.deep.equal(['0+100']);
      expect(names()).to.have.length(100);
      expect(el.visibleRows[70].description).to.equal('Changed elsewhere');
      expect(page.scrollTop).to.equal(top);
    });

    it('keeps flows that load while a live update is under way', async () => {
      await mount(250);
      let release!: () => void;
      const held = new Promise<void>((resolve) => (release = resolve));
      meet = (url) => (url.searchParams.get('skip') === '0' ? held : undefined);
      const update = el['refreshSummaryStats']();
      await el['loadMoreFlows']();
      expect(names()).to.have.length(100);
      release();
      await update;
      await settle();
      expect(names()).to.deep.equal(
        fleet.slice(0, 100).map((flow) => flow.name)
      );
    });

    /** Scrolls to the end and holds the next flows, then the live update. */
    async function updateWhileLoading() {
      await mount(250);
      const release: Array<(answer?: Response) => void> = [];
      meet = () => new Promise((resolve) => release.push(resolve));
      reads = [];
      page.scrollTop = page.scrollHeight;
      await waitUntil(() => release.length === 1);
      const update = el['refreshSummaryStats']();
      await waitUntil(() => release.length === 2);
      await settle();
      expect(skips(), 'the update reads the next flows too').to.deep.equal([
        '50+50',
        '0+100',
      ]);
      expect(root.querySelector('.load-more')!.textContent).to.contain(
        'Loading more flows…'
      );
      meet = () => {};
      return { page: release[0], update: release[1], updated: update };
    }

    it('goes on loading after a live update replaced a page on its way', async () => {
      const held = await updateWhileLoading();
      held.update();
      await held.updated;
      held.page();
      await settle();
      expect(names().length).to.be.at.least(100);
      await toEnd();
      expect(names()).to.deep.equal(fleet.map((flow) => flow.name));
    });

    it('goes on loading after that live update failed', async () => {
      const held = await updateWhileLoading();
      held.update(Response.json({}, { status: 500 }));
      await held.updated;
      held.page();
      await toEnd();
      expect(names()).to.deep.equal(fleet.map((flow) => flow.name));
    });

    it('asks again when a live update reordered the flows meanwhile', async () => {
      await mount(51);
      let releaseUpdate!: () => void;
      let releasePage!: () => void;
      meet = (url) => {
        if (url.searchParams.get('skip') === '0')
          return new Promise<void>((resolve) => (releaseUpdate = resolve));
        // The server answers from the order before the run.
        const before = flowListResponse(fleet, url);
        return new Promise((resolve) => (releasePage = () => resolve(before)));
      };
      const update = el['refreshSummaryStats']();
      const more = el['loadMoreFlows']();
      await waitUntil(() => releaseUpdate && releasePage);
      meet = () => {};
      // A run moves the last flow to the top, and another one to its place.
      fleet[50] = {
        ...fleet[50],
        execution_stats: {
          ...fleet[50].execution_stats,
          last_run_at: '2026-01-02T00:00:00' as never,
        },
      };
      releaseUpdate();
      await update;
      releasePage();
      await more;
      await toEnd();
      expect(names()).to.have.length(51);
      expect(names()).to.include('Example flow 0049');
    });

    it('starts a change of range from the first flows', async () => {
      await mount(250);
      await el['loadMoreFlows']();
      reads = [];
      el['range'] = 'week';
      await el['loadRangeStats']();
      expect(skips()).to.deep.equal(['0+50']);
      expect(count()).to.equal('250 flows');
    });

    it('shows a flow created in an account that already has 100', async () => {
      await mount(100);
      fleet.push(exampleFlow(100));
      await el['loadData']();
      await toEnd();
      expect(names()).to.include('Example flow 0100');
      expect(count()).to.equal('101 flows');
    });
  });

  describe('Select all', () => {
    for (const view of ['list', 'cards'])
      it(`selects flows before they load in ${view}`, async () => {
        await mount(250, view);
        await selectAll();
        expect(selected()).to.equal(250);
        expect(names(), 'without loading their rows').to.have.length(50);
        expect(bulkCountText(bar())).to.contain('250 selected');
        expect(lookups).to.have.length(1);

        await toEnd();
        expect(ticked(249)).to.equal(true);
        item(249)!
          .querySelector('list-select-checkbox')!
          .dispatchEvent(
            new CustomEvent('selection-toggle', {
              detail: { id: 'flow-249', checked: false, range: false },
            })
          );
        await settle();
        expect(selected()).to.equal(249);
        expect(ticked(249)).to.equal(false);
      });

    it('works from the header, which is full only when all are selected', async () => {
      await mount(250);
      const toggle = (checked: boolean) =>
        header().dispatchEvent(
          new CustomEvent('selection-toggle', {
            detail: { id: null, checked, range: false },
          })
        );
      for (const row of el.visibleRows) el['selection'].toggle(row.id);
      await settle();
      expect(header().checked, 'only the loaded ones').to.equal(false);
      expect(header().indeterminate).to.equal(true);
      toggle(true);
      await waitUntil(() => selected() === 250);
      await settle();
      expect(header().checked).to.equal(true);
      expect(header().indeterminate).to.equal(false);
      toggle(false);
      await settle();
      expect(selected()).to.equal(0);
    });

    it('keeps the selection through another order and a live update', async () => {
      await mount(250);
      await selectAll();
      await change(() => el.table.setSorting([{ id: 'runs', desc: true }]));
      expect(selected()).to.equal(250);
      expect(ticked(249)).to.equal(true);
      fleet.push(exampleFlow(250));
      await el['refreshSummaryStats']();
      await settle();
      expect(selected(), 'not the flow that came later').to.equal(250);
      expect(ticked(250)).to.equal(false);
    });

    it('selects only what the filters match', async () => {
      await mount(600);
      await filter({ statuses: ['paused'] });
      el['selection'].toggle('flow-4');
      await settle();
      await el['selection'].selectAll();
      expect(selected()).to.equal(120);
      expect(lookups[0].searchParams.getAll('status')).to.deep.equal([
        'paused',
      ]);
    });

    it('lets go of flows that a new filter leaves out or has not loaded', async () => {
      await mount(250);
      await selectAll();
      el['filters'] = { ...el['filters'], statuses: ['enabled'] };
      await el.updateComplete;
      expect(el['bulkActions'], 'none until the rows are there').to.be.empty;
      await idle();
      await settle();
      expect(count()).to.equal('200 of 250 flows');
      expect(selected()).to.be.lessThan(51);
      expect(
        el['selection'].selectedItems.every((row) => row.status !== 'paused')
      ).to.equal(true);
    });

    it('leaves the selection alone when the flows cannot be read', async () => {
      await mount(250);
      meet = (url) =>
        url.pathname.endsWith('/lookup')
          ? Response.json({}, { status: 500 })
          : undefined;
      await selectAll();
      expect(selected()).to.equal(1);
    });

    it('does not select after the reader cleared or filtered meanwhile', async () => {
      await mount(250);
      let release!: () => void;
      meet = (url) =>
        url.pathname.endsWith('/lookup')
          ? new Promise<void>((resolve) => (release = resolve))
          : undefined;
      el['selection'].toggle('flow-0');
      let all = el['selection'].selectAll();
      await settle();
      const button = bar().shadowRoot!.querySelector<
        HTMLElement & { disabled: boolean }
      >('[data-action="select-all"]')!;
      expect(button.disabled, 'while it reads').to.equal(true);
      el['selection'].clear();
      release();
      await all;
      expect(selected()).to.equal(0);

      all = el['selection'].selectAll();
      await waitUntil(() => lookups.length === 2);
      await filter({ statuses: ['paused'] });
      release();
      await all;
      expect(selected()).to.equal(0);
    });

    async function run(action: string, message: string): Promise<void> {
      const before = writes.length;
      (await bulkActionButton(bar(), action))!.click();
      await waitUntil(() => document.querySelector('confirm-dialog'));
      const dialog = document.querySelector('confirm-dialog')!;
      await dialog.updateComplete;
      expect(dialog.shadowRoot!.textContent).to.contain(message);
      [...dialog.shadowRoot!.querySelectorAll('sl-button')]
        .find(
          (button) =>
            button.textContent!.trim() === message.split(' ')[0] + ' flows'
        )!
        .click();
      await waitUntil(() => writes.length > before);
      await waitUntil(() => !el['selection'].running, 'done', {
        timeout: 8000,
      });
      await idle();
      await settle();
    }

    it('offers what suits every selected flow, loaded or not', async () => {
      await mount(120);
      await selectAll();
      expect(el['bulkActions'].map(({ id }) => id)).to.deep.equal(['delete']);
      el['selection'].clear();
      await filter({ statuses: ['enabled'] });
      await el['selection'].selectAll();
      expect(el['bulkActions'].map(({ id }) => id)).to.deep.equal([
        'pause',
        'delete',
      ]);
    });

    it('pauses and deletes flows that were never loaded', async () => {
      await mount(120);
      await filter({ statuses: ['enabled'] });
      el['selection'].toggle('flow-0');
      await el['selection'].selectAll();
      await settle();
      await run('pause', 'Pause 96 flows?');
      expect(writes.filter(({ method }) => method === 'PUT')).to.have.length(
        96
      );
      expect(fleet.every((flow) => !flow.is_enabled)).to.equal(true);
      expect(count(), 'none is enabled now').to.equal('0 of 120 flows');

      await filter({ statuses: [] });
      await selectAll();
      await run('delete', 'Delete 120 flows?');
      expect(fleet).to.be.empty;
      expect(root.textContent).to.contain('No flows yet');
    });

    it('goes on with the next flows after deleting the loaded ones', async () => {
      await mount(120);
      for (const row of el.visibleRows) el['selection'].toggle(row.id);
      await settle();
      await run('delete', 'Delete 50 flows?');
      expect(names()).to.have.length(50);
      expect(names()[0]).to.equal('Example flow 0050');
      expect(count()).to.equal('70 flows');
    });
  });

  describe('drawing only what is near the screen', () => {
    const drawn = () => [
      ...root.querySelectorAll<HTMLElement>('[data-selection-id]'),
    ];
    const onScreen = (node: HTMLElement) => {
      const box = node.getBoundingClientRect();
      const port = page.getBoundingClientRect();
      return box.bottom > port.top && box.top < port.bottom;
    };
    const elements = () => {
      let total = 0;
      const walk = (node: Element | ShadowRoot) => {
        for (const child of node.querySelectorAll('*')) {
          total++;
          if (child.shadowRoot) walk(child.shadowRoot);
        }
      };
      walk(root);
      return total;
    };

    for (const view of ['list', 'cards'])
      it(`stays small with 300 flows loaded in ${view}`, async () => {
        await mount(50, view);
        expect(drawn(), 'a short list is drawn whole').to.have.length(50);
        const few = elements();
        page.remove();
        await mount(300, view);
        await toEnd();
        expect(names()).to.have.length(300);
        expect(drawn().length).to.be.lessThan(70);
        expect(elements()).to.be.lessThan(few * 1.5);
        for (const part of [0.2, 0.6, 1]) {
          page.scrollTop = page.scrollHeight * part;
          await settle();
          const spacers = [
            ...root.querySelectorAll<HTMLElement>('[aria-hidden="true"]'),
          ].filter((node) => node.style.overflowAnchor === 'none');
          expect(spacers.some(onScreen), `blank at ${part}`).to.equal(false);
        }
        // The page scrolls, not a box in it.
        for (
          let node = drawn()[0] as HTMLElement | null;
          node && node !== el;
          node = node.parentElement
        )
          expect(node.scrollHeight, node.className).to.be.at.most(
            node.clientHeight + 1
          );
      });

    it('opens the row menu of a flow far down the list', async () => {
      await mount(200);
      await toEnd();
      const actions = item(199)!.querySelector('resource-actions')!;
      await reachMenu(actions);
      expect(
        [...actions.shadowRoot!.querySelectorAll('sl-menu-item')].map((entry) =>
          entry.textContent!.trim()
        )
      ).to.include('Edit');
    });

    it('moves through the loaded flows with the keyboard', async () => {
      await mount(200);
      await toEnd();
      page.scrollTop = 0;
      await settle();
      item(0)!.focus();
      await sendKeys({ press: 'End' });
      await waitUntil(() => root.activeElement === item(199));
      await sendKeys({ press: 'ArrowUp' });
      await waitUntil(() => root.activeElement === item(198));
      await sendKeys({ press: 'Home' });
      await waitUntil(() => root.activeElement === item(0));
    });

    it('draws only the cards near the screen on a phone', async () => {
      await setViewport({ width: 390, height: 844 });
      await mount(150);
      page.style.width = '390px';
      await toEnd();
      expect(root.querySelector('.flows-grid')).to.exist;
      expect(names()).to.have.length(150);
      expect(drawn().length).to.be.within(3, 40);
    });
  });
});
