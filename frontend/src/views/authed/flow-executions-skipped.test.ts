import { expect, fixture, fixtureCleanup, html } from '@open-wc/testing';
import sinon from 'sinon';

import '../../components/view-header.ts';
import './flow-executions-view';
import type { FlowExecutionsView } from './flow-executions-view';
import './flow-view';
import { FLOW_EXECUTION_FILTERS_KEY } from '../../utils/list-filters';

const tick = (ms = 150) => new Promise((r) => setTimeout(r, ms));

/** Twenty-two quiet ticks folded into one row by the server (#2541). */
const FOLDED_SKIP = {
  id: 'exec-skip-1',
  flow_id: 'flow-1',
  flow_name: 'Pull request shepherd',
  status: 'SKIPPED',
  start_time: '2026-03-09T08:00:00Z',
  end_time: '2026-03-09T09:45:00Z',
  precheck_decision: 'skip',
  precheck_reason: 'nothing_to_do',
  precheck_skip_count: 22,
  precheck_first_skipped_at: '2026-03-09T08:00:00Z',
  precheck_last_skipped_at: '2026-03-09T09:45:00Z',
  precheck_summary: 'No open pull requests need attention',
};

const RAN = {
  id: 'exec-ran-1',
  flow_id: 'flow-1',
  flow_name: 'Pull request shepherd',
  status: 'SUCCEEDED',
  start_time: '2026-03-09T07:00:00Z',
  end_time: '2026-03-09T07:04:00Z',
};

describe('SKIPPED executions in the lists', () => {
  let requested: string[];

  const stubFetch = (rows: unknown[]) => {
    requested = [];
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.endsWith('/auth/users/me'))
        return Response.json({
          id: 'member',
          account_id: 'a',
          permissions: null,
        });
      requested.push(url);
      if (url.includes('/flows/executions')) {
        return new Response(JSON.stringify(rows), { status: 200 });
      }
      if (url.includes('/flows/flow-1')) {
        return new Response(
          JSON.stringify({
            id: 'flow-1',
            name: 'Pull request shepherd',
            is_enabled: true,
            trigger_event_source: 'schedule',
            execution_stats: { total_execs: 2 },
          }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify([]), { status: 200 });
    });
  };

  const executionsRequests = () =>
    requested
      .filter((url) => url.includes('/flows/executions?'))
      .map((url) => new URL(url, window.location.origin));

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    window.history.replaceState({}, '', '/console/flows/executions');
  });

  afterEach(() => {
    fixtureCleanup();
    sinon.restore();
    localStorage.clear();
    window.history.replaceState({}, '', '/');
  });

  const mountList = async (): Promise<FlowExecutionsView> => {
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;
    return el;
  };

  it('renders a folded skip as one neutral row with its count and summary', async () => {
    stubFetch([FOLDED_SKIP, RAN]);
    const el = await mountList();
    const rows = el.shadowRoot!.querySelectorAll('tr.execution-row');
    expect(rows).to.have.length(2);
    const skipRow = rows[0];
    const chip = skipRow.querySelector('.status-cell sl-badge')!;
    expect(chip.getAttribute('variant')).to.equal('neutral');
    expect(chip.textContent!.trim()).to.equal('Skipped');
    const line = skipRow.querySelector('[data-precheck-skip]')!;
    expect(line.textContent).to.match(
      /Skipped 22 times since .+: nothing to do/
    );
    expect(line.textContent).to.contain('No open pull requests need attention');
    // A folded skip spans its first and latest tick: not a duration.
    expect(rows[1].querySelector('[data-precheck-skip]')).to.equal(null);
  });

  it('hides skipped runs by default, server-side', async () => {
    stubFetch([RAN]);
    const el = await mountList();
    const toggle = el.shadowRoot!.querySelector(
      'sl-switch[data-hide-skipped]'
    ) as HTMLInputElement;
    expect(toggle.checked).to.equal(true);
    const [first] = executionsRequests();
    expect(first.searchParams.getAll('exclude_status')).to.deep.equal([
      'SKIPPED',
    ]);
    expect(localStorage.getItem(FLOW_EXECUTION_FILTERS_KEY)).to.equal(null);
  });

  it('persists "show skipped" and restores it on the next visit', async () => {
    stubFetch([FOLDED_SKIP, RAN]);
    const el = await mountList();
    const toggle = el.shadowRoot!.querySelector(
      'sl-switch[data-hide-skipped]'
    ) as HTMLInputElement;
    toggle.checked = false;
    toggle.dispatchEvent(new CustomEvent('sl-change'));
    await tick();
    await el.updateComplete;

    const last = executionsRequests().pop()!;
    expect(last.searchParams.has('exclude_status')).to.equal(false);
    const stored = JSON.parse(
      localStorage.getItem(FLOW_EXECUTION_FILTERS_KEY) || '{}'
    );
    expect(stored.hideSkipped).to.equal(false);
    expect(window.location.search).to.contain('skipped=shown');

    // Next visit: no URL, the stored choice comes back.
    fixtureCleanup();
    sinon.restore();
    window.history.replaceState({}, '', '/console/flows/executions');
    stubFetch([FOLDED_SKIP, RAN]);
    const again = await mountList();
    const restored = again.shadowRoot!.querySelector(
      'sl-switch[data-hide-skipped]'
    ) as HTMLInputElement;
    expect(restored.checked).to.equal(false);
    expect(executionsRequests()[0].searchParams.has('exclude_status')).to.equal(
      false
    );
  });

  it('shows skipped runs when the status filter asks for them', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/flows/executions?status=SKIPPED'
    );
    stubFetch([FOLDED_SKIP]);
    const el = await mountList();
    const [first] = executionsRequests();
    expect(first.searchParams.getAll('status')).to.deep.equal(['SKIPPED']);
    expect(first.searchParams.has('exclude_status')).to.equal(false);
    const option = el.shadowRoot!.querySelector(
      'sl-select.status-filter sl-option[value="SKIPPED"]'
    );
    expect(option?.textContent?.trim()).to.equal('Skipped');
  });

  it('shows skips on the flow page, folded, with no toggle', async () => {
    stubFetch([FOLDED_SKIP, RAN]);
    const el = (await fixture(html`<flow-view></flow-view>`)) as any;
    el.onBeforeEnter({ params: { flowId: 'flow-1' }, search: '' });
    await tick(300);
    await el.updateComplete;
    const flowRequests = executionsRequests();
    expect(flowRequests.length).to.be.greaterThan(0);
    expect(flowRequests[0].searchParams.has('exclude_status')).to.equal(false);
    const line = el.shadowRoot!.querySelector(
      '[data-recent-executions] [data-precheck-skip]'
    );
    expect(line?.textContent).to.match(/Skipped 22 times/);
  });
});
