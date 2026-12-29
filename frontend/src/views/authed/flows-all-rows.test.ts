import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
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

describe('Classic Flows page with more than 100 flows (#3761)', () => {
  let fetchStub: sinon.SinonStub;
  let viewport: { width: number; height: number };
  let page: HTMLElement;
  let el: FlowsView;
  let root: ShadowRoot;
  let fleet: Flow[];
  let reads: URL[];
  let refuse: (url: URL) => boolean;

  before(loadShoelaceTokens);

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    viewport = { width: innerWidth, height: innerHeight };
    await setViewport({ width: 1440, height: 900 });
    reads = [];
    refuse = () => false;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname !== '/api/v1/flows/summary') return Response.json([]);
      reads.push(url);
      if (refuse(url)) return new Response('{}', { status: 500 });
      // The server's own default and maximum.
      const limit = Number(url.searchParams.get('limit') ?? 100);
      if (limit > 500) return new Response('{}', { status: 422 });
      const skip = Number(url.searchParams.get('skip') ?? 0);
      return Response.json(fleet.slice(skip, skip + limit), {
        headers: { 'X-Total-Count': String(fleet.length) },
      });
    });
  });

  afterEach(async () => {
    fetchStub.restore();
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
    await el.updateComplete;
  }

  const count = () => root.querySelector('[slot="count"]')?.textContent?.trim();
  const names = () => el.visibleRows.map((row) => row.name);
  async function filter(change: object): Promise<void> {
    el['filters'] = { ...el['filters'], ...change };
    await el.updateComplete;
  }

  it('lists every flow and counts them all', async () => {
    await mount(250);
    expect(names()).to.have.length(250);
    expect(names()).to.include('Example flow 0249');
    expect(count()).to.equal('250 flows');
    expect(reads, 'one request is enough').to.have.length(1);
    expect(reads[0].searchParams.get('include_stats')).to.equal('true');
    expect(reads[0].searchParams.get('stats_since')).to.exist;
  });

  it('reads on past the largest page the server gives', async () => {
    await mount(600);
    expect(names()).to.have.length(600);
    expect(count()).to.equal('600 flows');
    expect(reads.map((url) => url.searchParams.get('skip'))).to.deep.equal([
      '0',
      '500',
    ]);
    const windows = reads.map((url) => url.searchParams.get('stats_since'));
    expect(windows[0], 'the same window on every page').to.equal(windows[1]);
  });

  it('searches, filters and sorts all of them', async () => {
    await mount(600);
    await filter({ query: 'flow 0555' });
    expect(names()).to.deep.equal(['Example flow 0555']);
    expect(count()).to.equal('1 of 600 flows');

    await filter({ query: '', statuses: ['paused'] });
    expect(names()).to.have.length(120);
    expect(names()).to.include('Example flow 0599');

    await filter({ statuses: [], presets: ['preset-late'] });
    expect(names()).to.deep.equal(['Example flow 0420']);

    await filter({ presets: [] });
    el.table.setSorting([{ id: 'runs', desc: true }]);
    await el.updateComplete;
    expect(names()[0]).to.equal('Example flow 0599');
  });

  it('keeps every flow on a live update and on a change of range', async () => {
    await mount(600);
    fleet[580] = { ...fleet[580], name: 'Renamed flow' };
    await el['refreshSummaryStats']();
    await el.updateComplete;
    expect(names()).to.have.length(600);
    expect(names()).to.include('Renamed flow');

    el['range'] = 'week';
    await el['loadRangeStats']();
    await el.updateComplete;
    expect(names()).to.have.length(600);
    expect(count()).to.equal('600 flows');
  });

  it('does not pass off a part of the flows as all of them', async () => {
    await mount(600);
    refuse = (url) => url.searchParams.get('skip') === '500';
    await el['loadData']();
    await el.updateComplete;
    expect(names(), 'the flows on screen stay').to.have.length(600);
    expect(el['loadError']).to.exist;

    page.remove();
    localStorage.removeItem('preloop.flows.view_mode');
    await mount(600);
    expect(names(), 'a first visit').to.have.length(0);
    expect(root.textContent).to.contain('Failed to fetch flow summaries');
  });

  it('shows a flow created in an account that already has 100', async () => {
    await mount(100);
    fleet.push(exampleFlow(100));
    await el['loadData']();
    await el.updateComplete;
    expect(names()).to.include('Example flow 0100');
    expect(count()).to.equal('101 flows');
  });

  it('says so when there are more flows than it reads', async () => {
    await mount(3);
    el['flowsTruncated'] = true;
    await el.updateComplete;
    expect(count()).to.equal('3+ flows');
    await filter({ query: 'flow 0001' });
    expect(count()).to.equal('1 of 3+ flows');
  });
});
