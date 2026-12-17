import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import '../../components/view-header.ts';
import './flow-executions-view';
import { FlowExecutionsView, RANGE_OPTIONS } from './flow-executions-view';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import type { ConfirmDialog } from '../../components/confirm-dialog';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  usePricedExecutions,
  FINISHED_EXECUTION,
  FINISHED_EXECUTION_COST,
  FINISHED_EXECUTION_TOOL_CALLS,
} from './test-finished-execution';
import {
  FLOW_EXECUTION_FILTERS_KEY,
  FLOW_EXECUTION_RANGES,
  FLOW_EXECUTION_STATUSES,
} from '../../utils/list-filters';

const tick = (ms = 150) => new Promise((r) => setTimeout(r, ms));

const EXECUTIONS = [
  {
    id: 'exec-aaaaaaaa-1',
    flow_id: 'flow-1',
    flow_name: 'Nightly Sync',
    status: 'SUCCEEDED',
    start_time: '2026-03-09T10:00:00Z',
    end_time: '2026-03-09T10:05:00Z',
    tool_calls_count: 3,
    agent_session_reference: 'session-aaaaaaaa-1',
  },
  {
    id: 'exec-bbbbbbbb-2',
    flow_id: 'flow-2',
    flow_name: 'Triage',
    status: 'RUNNING',
    start_time: '2026-03-09T11:00:00Z',
  },
];

/** One run with a full token aggregate, for the Tokens column group. */
const TOKEN_EXECUTION = {
  id: 'exec-tokens',
  flow_id: 'flow-1',
  flow_name: 'Nightly Sync',
  status: 'SUCCEEDED',
  start_time: '2026-03-09T10:00:00Z',
  end_time: '2026-03-09T10:01:00Z',
  estimated_cost: 0.083,
  token_usage: {
    prompt_tokens: 12400,
    completion_tokens: 3100,
    total_tokens: 15500,
    input_tokens: 12400,
    output_tokens: 3100,
    cache_read_tokens: 8200,
    cache_write_tokens: 0,
    uncached_input_tokens: 3900,
    cache_hit_ratio: 0.6777,
  },
};

describe('FlowExecutionsView', () => {
  usePricedExecutions();
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    setConsoleSession({
      enabled: false,
      permissions: null,
      cache: new ConsoleReadCache({
        account: 'account',
        person: 'member',
        effectivePerson: 'member',
        scope: 'scope',
        accessRevision: '1',
      }),
    });
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    window.history.replaceState({}, '', '/console/flows/executions');
  });

  afterEach(async () => {
    setConsoleSession(null);
    for (const alert of document.body.querySelectorAll('sl-alert')) {
      await waitUntil(
        () => alert.open || !alert.isConnected,
        'toast did not finish opening or hiding',
        {
          timeout: 10000,
        }
      );
      if (alert.isConnected) await alert.hide();
    }
    sinon.restore();
    fetchStub = undefined as unknown as sinon.SinonStub;
    resetConfirmDialogForTests();
    localStorage.clear();
  });

  function stub(rows: unknown[]) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(
        async () => new Response(JSON.stringify(rows), { status: 200 })
      );
  }

  it('restores filtered paging and resets page on a changed filter', async () => {
    history.replaceState(
      { preloopInAppDepth: 1 },
      '',
      '/console/flows/executions?status=FAILED&page=3&size=50'
    );
    fetchStub = stub([]);
    const view = await fixture<FlowExecutionsView>(
      html`<flow-executions-view></flow-executions-view>`
    );
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('skip=100'))
    );
    view.goToPage(2);
    expect(location.search).to.include('page=2');
    expect(location.search).to.include('status=FAILED');
    view.setStatusFilter('all');
    expect(location.search).not.to.include('page=');
    expect(history.state.preloopInAppDepth).to.equal(1);
  });

  it('renders the header and empty state with no executions', async () => {
    fetchStub = stub([]);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;
    const header = el.shadowRoot?.querySelector('view-header');
    expect(header?.getAttribute('headerText')).to.equal('Flow executions');
    // The default window is 30 days, so the empty state names it.
    expect(el.shadowRoot?.textContent).to.contain(
      'No executions in the last 30 days'
    );
  });

  it('offers all time from the empty state and drops the window', async () => {
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      requested.push(String(input));
      return new Response(JSON.stringify([]), { status: 200 });
    });
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    expect(requested.some((url) => url.includes('started_after='))).to.be.true;
    const widen = el.shadowRoot?.querySelector(
      'sl-button.widen-range'
    ) as HTMLElement;
    expect(widen, 'empty state offers all time').to.exist;
    expect((widen.textContent || '').trim()).to.equal('Show all time');

    requested.length = 0;
    widen.click();
    await tick();
    await el.updateComplete;

    expect(requested.length).to.be.greaterThan(0);
    expect(requested.every((url) => !url.includes('started_after='))).to.be
      .true;
    const range = el.shadowRoot?.querySelector(
      'time-range-select'
    ) as HTMLElement & { value: string };
    expect(range.value).to.equal('all');
    expect(el.shadowRoot?.textContent).to.contain('No executions found');
  });

  it('marks a clicked execution and restores focus on return', async () => {
    fetchStub = stub(EXECUTIONS);
    const render = () =>
      fixture<FlowExecutionsView>(
        html`<flow-executions-view></flow-executions-view>`
      );
    const list = await render();
    await waitUntil(() => !!list.shadowRoot!.querySelector('tbody a.row-link'));
    const link =
      list.shadowRoot!.querySelector<HTMLAnchorElement>('tbody a.row-link')!;
    link.addEventListener('click', (event) => event.preventDefault());
    link.click();
    expect(new URLSearchParams(location.search).get('at')).to.equal(
      link.dataset.execution
    );
    list.remove();
    const restored = await render();
    await waitUntil(() => !!restored.shadowRoot!.activeElement);
    expect(
      restored.shadowRoot!.activeElement?.getAttribute('data-execution')
    ).to.equal(link.dataset.execution);
  });

  it('renders a table row per execution', async () => {
    fetchStub = stub(EXECUTIONS);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;
    const rows = el.shadowRoot?.querySelectorAll('tbody tr');
    expect(rows?.length).to.equal(2);
    expect(el.shadowRoot?.textContent).to.contain('Nightly Sync');
    expect(el.shadowRoot?.textContent).to.contain('Triage');
  });

  it('chips the failure category after the status pill, when there is one', async () => {
    fetchStub = stub([
      {
        id: 'exec-cccccccc-3',
        flow_id: 'flow-3',
        flow_name: 'Refunds',
        status: 'FAILED',
        start_time: '2026-03-09T12:00:00Z',
        end_time: '2026-03-09T12:01:00Z',
        failure_category: 'runner_conflict',
      },
      ...EXECUTIONS,
    ]);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await waitUntil(
      () => (el.shadowRoot?.querySelectorAll('tbody tr').length ?? 0) > 0,
      'execution rows did not finish loading',
      { timeout: 10000 }
    );
    await el.updateComplete;

    const cells = Array.from(
      el.shadowRoot!.querySelectorAll('tbody tr .status-cell')
    );
    const badges = Array.from(cells[0].querySelectorAll('sl-badge')).map(
      (badge) => (badge.textContent || '').trim()
    );
    // Red stays in the pill; the category is the soft chip after it.
    expect(badges).to.eql(['Failed', 'Runner conflict']);
    const chip = cells[0].querySelector('sl-badge[data-failure-category]')!;
    expect(chip.getAttribute('variant')).to.equal('neutral');
    expect(chip.closest('sl-tooltip')!.getAttribute('content')).to.contain(
      'a job of the same name'
    );

    // The runs that carry no category look exactly as they did.
    expect(cells[1].querySelectorAll('sl-badge').length).to.equal(1);
  });

  it('states a stopped and cancelled run with one chip (U-14)', async () => {
    fetchStub = stub([
      {
        id: 'exec-stopped',
        flow_id: 'flow-1',
        flow_name: 'Triage',
        status: 'STOPPED',
        failure_category: 'cancelled',
        start_time: '2026-03-09T10:00:00Z',
        end_time: '2026-03-09T10:01:00Z',
      },
    ]);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;
    const cell = el.shadowRoot!.querySelector('tbody tr .status-cell')!;
    expect(cell.querySelectorAll('sl-badge').length).to.equal(1);
  });

  it('labels a review resumption and links the publishing execution', async () => {
    const publisherId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
    fetchStub = stub([
      {
        id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
        flow_id: 'flow-1',
        flow_name: 'Automated Issue Implementation',
        status: 'FAILED',
        start_time: '2026-03-09T12:00:00Z',
        end_time: '2026-03-09T12:01:00Z',
        estimated_cost: 0.04,
        resume_of: publisherId,
        resume_totals: { total_tokens: 1400, estimated_cost: 0.14 },
      },
    ]);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const line = el.shadowRoot!.querySelector(
      '[data-testid="resume-line"]'
    ) as HTMLElement;
    expect(line, 'resume line').to.exist;
    expect(line.textContent).to.contain('Continuation of original execution');
    expect(line.textContent).to.contain('1.4K');
    expect(line.textContent).to.contain('$0.14');
    const link = line.querySelector(
      '[data-testid="resume-of-link"]'
    ) as HTMLAnchorElement;
    expect(link.getAttribute('href')).to.contain(
      `/console/flows/executions/${publisherId}`
    );
  });

  it('fits the table inside its wrapper at 1440', async () => {
    // 1125px is the content width the console gives this table at a 1440
    // viewport, where the content-sized layout measured 1250px and pushed
    // the cost column and the kebab off-screen.
    fetchStub = stub([
      {
        id: 'exec-dddddddd-4',
        flow_id: 'flow-4',
        flow_name: 'A flow with a decidedly long name for one column',
        status: 'SUCCEEDED',
        start_time: '2026-03-09T10:00:00Z',
        end_time: '2026-03-09T10:05:00Z',
        tool_calls_count: 16,
        estimated_cost: 0.08,
        trigger_subject:
          'preloop/preloop #138 · Pull request opened · 949d625b',
        model_alias: 'deepseek/deepseek-v4-pro',
        provider_name: 'deepseek',
        runner: { kind: 'hosted', pool: 'hosted' },
      },
      ...EXECUTIONS,
    ]);
    const host = (await fixture(
      html`<div style="width: 1125px;">
        <flow-executions-view></flow-executions-view>
      </div>`
    )) as HTMLElement;
    const el = host.querySelector('flow-executions-view') as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const wrapper = el.shadowRoot!.querySelector(
      '.table-wrapper'
    ) as HTMLElement;
    const table = wrapper.querySelector('table') as HTMLElement;
    expect(table.scrollWidth).to.be.at.most(wrapper.clientWidth);

    // The column that went off-screen was the last one, so state it: the
    // kebab's own header ends inside the wrapper, not past its right edge.
    const headers = [...table.querySelectorAll('thead th')];
    const actions = headers[headers.length - 1] as HTMLElement;
    const wrapperBox = wrapper.getBoundingClientRect();
    expect(
      actions.getBoundingClientRect().right,
      'the actions column ends inside the wrapper'
    ).to.be.at.most(wrapperBox.left + wrapper.clientWidth + 1);
  });

  it('lets the CI hint give way before the subject text at 1440 (B-09)', async () => {
    // A webhook run dispatched from CI carries "via GitHub Actions" after the
    // subject. The hint never shrank, so the subject collapsed to "p..".
    fetchStub = stub([
      {
        id: 'exec-ci-1',
        flow_id: 'flow-1',
        flow_name: 'Pull request reviewer',
        status: 'SUCCEEDED',
        start_time: '2026-03-09T10:00:00Z',
        end_time: '2026-03-09T10:05:00Z',
        trigger_subject:
          'example/example #1203 · Pull request synchronize · 949d625b',
        trigger_subject_url: 'https://example.com/example/example/pull/1203',
        trigger_subject_ci: 'GitHub Actions',
        trigger_subject_ci_url: 'https://example.com/actions/runs/1',
        model_alias: 'deepseek/deepseek-v4-pro',
      },
    ]);
    const host = (await fixture(
      html`<div style="width: 1125px;">
        <flow-executions-view></flow-executions-view>
      </div>`
    )) as HTMLElement;
    const el = host.querySelector('flow-executions-view') as FlowExecutionsView;
    await tick();
    await el.updateComplete;
    const cell = el.shadowRoot!.querySelector('td.subject-cell') as HTMLElement;
    const textBox = cell
      .querySelector('.execution-subject-text')!
      .getBoundingClientRect();
    const cellWidth = cell.clientWidth;
    expect(
      textBox.width,
      'the subject text keeps most of its cell'
    ).to.be.at.least(cellWidth * 0.5);
  });

  it('keeps the Subject column usable at the narrowest layout', async () => {
    // The table declares a 1080px min-width, which is the fixed columns
    // (954px) plus a ~120px floor for the flexible Subject column. At a
    // narrower wrapper the table scrolls instead of crushing the column that
    // names the run to a sliver.
    fetchStub = stub([
      {
        id: 'exec-running-narrow',
        flow_id: 'flow-2',
        flow_name: 'Triage',
        status: 'RUNNING',
        start_time: new Date(Date.now() - 12.5 * 60_000).toISOString(),
        trigger_subject:
          'example/example #138 · Pull request opened · 949d625b',
        model_alias: 'deepseek-v4.1-flash',
      },
    ]);
    const host = (await fixture(
      html`<div style="width: 960px;">
        <flow-executions-view></flow-executions-view>
      </div>`
    )) as HTMLElement;
    const el = host.querySelector('flow-executions-view') as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const wrapper = el.shadowRoot!.querySelector(
      '.table-wrapper'
    ) as HTMLElement;
    const table = wrapper.querySelector('table') as HTMLElement;
    expect(table.clientWidth).to.be.at.least(1080);
    expect(table.scrollWidth).to.be.greaterThan(wrapper.clientWidth);

    const subject = table.querySelector('td.subject-cell') as HTMLElement;
    expect(subject, 'subject cell').to.exist;
    expect(subject.clientWidth).to.be.at.least(120);
    // The subject wraps inside its floor so the distinguishing reference
    // remains readable without hovering or widening the table.
    const subjectText = subject.querySelector(
      '.execution-subject-text'
    ) as HTMLElement;
    expect(subjectText, 'subject text').to.exist;
    expect(subjectText.scrollWidth).to.be.at.most(subjectText.clientWidth + 1);
    expect(getComputedStyle(subjectText).whiteSpace).to.equal('normal');
    expect(subjectText.textContent).to.contain('#138');

    const durationText = table.querySelector(
      'td.duration-cell .duration-text'
    ) as HTMLElement;
    const modelCell = table.querySelector('td.model-cell') as HTMLElement;
    expect(durationText.getBoundingClientRect().right).to.be.at.most(
      modelCell.getBoundingClientRect().left + 1
    );
  });

  it('prints the tool calls and cost the execution page states', async () => {
    // The row is the same fixture the execution page test opens. On staging
    // the two said 0 vs 16 tool calls and $0.03 vs $0.08 for one run, because
    // the table printed the stored rollups and the page showed the
    // aggregation; the server now projects the aggregation onto the row.
    fetchStub = stub([FINISHED_EXECUTION]);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await waitUntil(
      () => (el.shadowRoot?.querySelectorAll('tbody tr').length ?? 0) > 0,
      'execution rows did not finish loading',
      { timeout: 10000 }
    );
    await el.updateComplete;

    const cells = [
      ...el.shadowRoot!.querySelectorAll('tbody tr td.numeric'),
    ].map((cell) => (cell.textContent || '').trim());
    // Tool calls, then tokens (empty here: this fixture carries no gateway
    // token usage), then the cost those tokens bought.
    expect(cells).to.deep.equal([
      String(FINISHED_EXECUTION_TOOL_CALLS),
      '',
      `$${FINISHED_EXECUTION_COST.toFixed(2)}`,
    ]);
  });

  it('preselects the status and flow filters from the query string', async () => {
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      requested.push(url);
      const body = url.includes('/executions')
        ? EXECUTIONS
        : [{ id: 'flow-1', name: 'Nightly Sync' }];
      return new Response(JSON.stringify(body), { status: 200 });
    });
    const original = window.location.href;
    window.history.replaceState(
      {},
      '',
      '/console/flows/executions?status=FAILED&flow_id=flow-1'
    );

    try {
      const el = (await fixture(
        html`<flow-executions-view></flow-executions-view>`
      )) as FlowExecutionsView;
      await tick();
      await el.updateComplete;

      expect(requested.some((url) => url.includes('status=FAILED'))).to.be.true;
      expect(requested.some((url) => url.includes('flow_id=flow-1'))).to.be
        .true;
      const status = el.shadowRoot?.querySelector(
        'sl-select.status-filter'
      ) as HTMLElement & { value: string };
      expect(status.value).to.equal('FAILED');
      const flow = el.shadowRoot?.querySelector(
        'sl-select.flow-filter'
      ) as HTMLElement & { value: string };
      expect(flow.value).to.equal('flow-1');
    } finally {
      window.history.replaceState({}, '', original);
    }
  });

  it('accepts the shorter ?flow= deep link and widens the range for it', async () => {
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      requested.push(String(input));
      return new Response(JSON.stringify(EXECUTIONS), { status: 200 });
    });
    const original = window.location.href;
    window.history.replaceState(
      {},
      '',
      '/console/flows/executions?flow=flow-2'
    );

    try {
      const el = (await fixture(
        html`<flow-executions-view></flow-executions-view>`
      )) as FlowExecutionsView;
      await tick();
      await el.updateComplete;

      expect(requested.some((url) => url.includes('flow_id=flow-2'))).to.be
        .true;
      // A link to one flow's runs must not hide them behind a 30 day window.
      expect(requested.some((url) => url.includes('started_after='))).to.be
        .false;
      const range = el.shadowRoot?.querySelector(
        'time-range-select'
      ) as HTMLElement & { value: string };
      expect(range.value).to.equal('all');
    } finally {
      window.history.replaceState({}, '', original);
    }
  });

  it('lets URL params win over stored filters', async () => {
    localStorage.setItem(
      FLOW_EXECUTION_FILTERS_KEY,
      JSON.stringify({
        status: 'SUCCEEDED',
        flow: 'flow-stored',
        range: 'week',
        q: 'nightly',
      })
    );
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      requested.push(String(input));
      return new Response(JSON.stringify(EXECUTIONS), { status: 200 });
    });
    window.history.replaceState(
      {},
      '',
      '/console/flows/executions?status=FAILED&flow_id=flow-1'
    );

    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const executions = requested.filter((url) => url.includes('/executions'));
    expect(executions.some((url) => url.includes('status=FAILED'))).to.be.true;
    expect(executions.some((url) => url.includes('flow_id=flow-1'))).to.be.true;
    expect(executions.some((url) => url.includes('flow_id=flow-stored'))).to.be
      .false;
    expect(executions.some((url) => url.includes('status=SUCCEEDED'))).to.be
      .false;
    expect(executions.some((url) => url.includes('started_after='))).to.be
      .false;
    const status = el.shadowRoot?.querySelector(
      'sl-select.status-filter'
    ) as HTMLElement & { value: string };
    expect(status.value).to.equal('FAILED');
    expect(
      JSON.parse(localStorage.getItem(FLOW_EXECUTION_FILTERS_KEY) || '{}')
        .status
    ).to.equal('SUCCEEDED');
  });

  it('restores stored status, flow, and range when the URL has no filters', async () => {
    localStorage.setItem(
      FLOW_EXECUTION_FILTERS_KEY,
      JSON.stringify({
        status: 'SUCCEEDED',
        flow: 'flow-1',
        range: 'week',
        q: 'nightly',
      })
    );
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      requested.push(String(input));
      return new Response(
        JSON.stringify(
          String(input).includes('/flows') &&
            !String(input).includes('/executions')
            ? [{ id: 'flow-1', name: 'Nightly Sync' }]
            : EXECUTIONS
        ),
        { status: 200 }
      );
    });

    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const executions = requested.find((url) => url.includes('/executions'));
    expect(executions).to.contain('status=SUCCEEDED');
    expect(executions).to.contain('flow_id=flow-1');
    expect(executions).to.contain('search=nightly');
    const started = new URL(
      executions || '',
      'http://localhost'
    ).searchParams.get('started_after');
    const age = Date.now() - Date.parse(started || '');
    expect(age).to.be.greaterThan(6 * 24 * 60 * 60 * 1000);
    expect(age).to.be.lessThan(8 * 24 * 60 * 60 * 1000);
    const status = el.shadowRoot?.querySelector(
      'sl-select.status-filter'
    ) as HTMLElement & { value: string };
    const flow = el.shadowRoot?.querySelector(
      'sl-select.flow-filter'
    ) as HTMLElement & { value: string };
    const range = el.shadowRoot?.querySelector(
      'time-range-select'
    ) as HTMLElement & { value: string };
    expect(status.value).to.equal('SUCCEEDED');
    expect(flow.value).to.equal('flow-1');
    expect(range.value).to.equal('week');
    expect(window.location.search).to.contain('status=SUCCEEDED');
    expect(window.location.search).to.contain('flow_id=flow-1');
    expect(window.location.search).to.contain('range=week');
    expect(window.location.search).to.contain('q=nightly');
    const toolbar = el.shadowRoot?.querySelector('list-toolbar') as
      (HTMLElement & { search: string }) | null;
    expect(toolbar?.search).to.equal('nightly');
    expect(el.shadowRoot?.querySelector('.reset-filters')).to.exist;
  });

  it('writes storage when a filter changes', async () => {
    fetchStub = stub(EXECUTIONS);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const select = el.shadowRoot?.querySelector(
      'sl-select.status-filter'
    ) as HTMLElement & { value: string };
    select.value = 'SUCCEEDED';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await tick();
    await el.updateComplete;

    const saved = JSON.parse(
      localStorage.getItem(FLOW_EXECUTION_FILTERS_KEY) || '{}'
    );
    expect(saved.status).to.equal('SUCCEEDED');
    expect(window.location.search).to.contain('status=SUCCEEDED');
  });

  it('ignores and clears garbage in filter storage', async () => {
    localStorage.setItem(FLOW_EXECUTION_FILTERS_KEY, 'not-json');
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      requested.push(String(input));
      return new Response(JSON.stringify(EXECUTIONS), { status: 200 });
    });

    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    expect(localStorage.getItem(FLOW_EXECUTION_FILTERS_KEY)).to.equal(null);
    const executions = requested.find((url) => url.includes('/executions'));
    expect(executions).to.contain('started_after=');
    expect(executions).to.not.match(/[?&]status=/);
    const status = el.shadowRoot?.querySelector(
      'sl-select.status-filter'
    ) as HTMLElement & { value: string };
    expect(status.value).to.equal('');
    expect(el.shadowRoot?.querySelector('.reset-filters')).to.equal(null);
  });

  it('clears storage and the URL when filters are reset', async () => {
    localStorage.setItem(
      FLOW_EXECUTION_FILTERS_KEY,
      JSON.stringify({
        status: 'FAILED',
        flow: 'flow-1',
        range: 'all',
        q: 'sync',
      })
    );
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      requested.push(String(input));
      return new Response(JSON.stringify([]), { status: 200 });
    });

    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const reset = el.shadowRoot?.querySelector(
      '.reset-filters'
    ) as HTMLButtonElement;
    expect(reset).to.exist;
    requested.length = 0;
    reset.click();
    await tick();
    await el.updateComplete;

    expect(localStorage.getItem(FLOW_EXECUTION_FILTERS_KEY)).to.equal(null);
    expect(window.location.search).to.equal('');
    const executions = requested.find((url) => url.includes('/executions'));
    expect(executions).to.not.match(/[?&]status=/);
    expect(executions).to.not.contain('flow_id=');
    expect(executions).to.contain('started_after=');
    expect(el.shadowRoot?.querySelector('.reset-filters')).to.equal(null);
  });

  it('drops a pending search when the view is torn down', async () => {
    fetchStub = stub(EXECUTIONS);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const toolbar = el.shadowRoot?.querySelector('list-toolbar');
    toolbar?.dispatchEvent(
      new CustomEvent('search-change', { detail: { value: 'nightly' } })
    );
    const callsBefore = fetchStub.callCount;
    el.remove();
    await tick(400);

    // The debounced request must not fire against a detached element.
    expect(fetchStub.callCount).to.equal(callsBefore);
  });

  it('still searches when history.replaceState throws', async () => {
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      requested.push(String(input));
      return new Response(JSON.stringify(EXECUTIONS), { status: 200 });
    });
    const replaceState = sinon
      .stub(window.history, 'replaceState')
      .throws(new DOMException('The operation is insecure.', 'SecurityError'));
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;
    replaceState.resetHistory();
    requested.length = 0;

    const toolbar = el.shadowRoot?.querySelector('list-toolbar');
    toolbar?.dispatchEvent(
      new CustomEvent('search-change', { detail: { value: 'ni' } })
    );
    toolbar?.dispatchEvent(
      new CustomEvent('search-change', { detail: { value: 'nightly' } })
    );
    await tick(400);
    await el.updateComplete;

    expect(requested.some((url) => url.includes('search=nightly'))).to.equal(
      true
    );
    const saved = JSON.parse(
      localStorage.getItem(FLOW_EXECUTION_FILTERS_KEY) || '{}'
    );
    expect(saved.q).to.equal('nightly');
    expect(replaceState.callCount).to.be.lessThan(3);
  });

  it('offers every execution status in the status filter', async () => {
    fetchStub = stub(EXECUTIONS);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const options = Array.from(
      el.shadowRoot?.querySelectorAll('sl-select.status-filter sl-option') || []
    ).map((option) => option.getAttribute('value'));
    expect(options).to.eql([
      '',
      ...FLOW_EXECUTION_STATUSES.filter((status) => status !== 'all'),
    ]);
  });

  it('names the operator queues and asks for both timed-out spellings', async () => {
    const requested: string[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      requested.push(String(input));
      return new Response(JSON.stringify([]), { status: 200 });
    });
    window.history.replaceState(
      {},
      '',
      '/console/flows/executions?status=TIMED_OUT'
    );
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const labels = Array.from(
      el.shadowRoot?.querySelectorAll('sl-select.status-filter sl-option') || []
    ).map((option) => option.textContent?.trim());
    expect(labels).to.include.members([
      'Waiting for approval',
      'Stopped',
      'Timed out',
    ]);
    const status = el.shadowRoot?.querySelector(
      'sl-select.status-filter'
    ) as HTMLElement & { value: string };
    expect(status.value).to.equal('TIMEOUT');
    const list = requested.filter((url) =>
      url.includes('/api/v1/flows/executions?')
    );
    expect(list.some((url) => /status=TIMEOUT&status=TIMED_OUT/.test(url))).to
      .be.true;
  });

  it('keeps the stored range allowlist in step with the control', () => {
    expect([...FLOW_EXECUTION_RANGES]).to.deep.equal(
      RANGE_OPTIONS.map((option) => option.value)
    );
  });

  it('names the filter selects for a screen reader without printing them', async () => {
    fetchStub = stub(EXECUTIONS);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const flow = el.shadowRoot?.querySelector('sl-select.flow-filter');
    const status = el.shadowRoot?.querySelector('sl-select.status-filter');
    expect(flow?.getAttribute('label')).to.equal('Flow');
    expect(status?.getAttribute('label')).to.equal('Status');
    const printed = flow?.shadowRoot?.querySelector(
      '[part~="form-control-label"]'
    ) as HTMLElement | null;
    // Named, but clipped: the bar has no room to print the label.
    expect(printed && printed.getBoundingClientRect().height).to.be.lessThan(2);
  });

  it('reloads executions when the status filter changes', async () => {
    fetchStub = stub(EXECUTIONS);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;
    const callsBefore = fetchStub.callCount;

    const select = el.shadowRoot?.querySelector(
      'sl-select.status-filter'
    ) as HTMLElement & { value: string };
    expect(select).to.exist;
    select.value = 'RUNNING';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await tick();
    await el.updateComplete;

    expect(fetchStub.callCount).to.be.greaterThan(callsBefore);
    expect(
      fetchStub
        .getCalls()
        .some((c) => String(c.args[0]).includes('status=RUNNING'))
    ).to.be.true;
  });

  it('counts the page against the matched total the server reports', async () => {
    fetchStub = sinon.stub(window, 'fetch').callsFake(
      async () =>
        new Response(JSON.stringify(EXECUTIONS), {
          status: 200,
          headers: { 'X-Total-Count': '1412' },
        })
    );
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await waitUntil(
      () =>
        (
          el.shadowRoot?.querySelector('[slot="count"]')?.textContent || ''
        ).trim() === '2 of 1,412 executions',
      'executions count should include the X-Total-Count header',
      { timeout: 4000 }
    );

    const count = el.shadowRoot?.querySelector('[slot="count"]');
    expect((count?.textContent || '').trim()).to.equal('2 of 1,412 executions');
  });

  it('counts only what it can see when the server sends no total', async () => {
    fetchStub = stub(EXECUTIONS);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;

    const count = el.shadowRoot?.querySelector('[slot="count"]');
    expect((count?.textContent || '').trim()).to.equal('2 executions');
  });

  it('surfaces the flow-executions endpoint with pagination params', async () => {
    fetchStub = stub([]);
    const el = (await fixture(
      html`<flow-executions-view></flow-executions-view>`
    )) as FlowExecutionsView;
    await tick();
    await el.updateComplete;
    expect(
      fetchStub
        .getCalls()
        .some((c) => String(c.args[0]).includes('/api/v1/flows/executions'))
    ).to.be.true;
  });

  describe('duration column', () => {
    async function renderRows(rows: unknown[]) {
      fetchStub = stub(rows);
      const el = (await fixture(
        html`<flow-executions-view></flow-executions-view>`
      )) as FlowExecutionsView;
      await waitUntil(
        () =>
          (el.shadowRoot?.querySelectorAll('tbody tr').length ?? 0) ===
          rows.length,
        'the requested execution rows did not finish rendering',
        { timeout: 10000 }
      );
      await el.updateComplete;
      return el;
    }

    const cellText = (el: FlowExecutionsView, rowIndex: number) => {
      const cells = el.shadowRoot
        ?.querySelectorAll('tbody tr')
        [rowIndex]?.querySelectorAll('td');
      // Flow, Subject, Status, Started, Duration, Model, Tool calls, $ est.
      return (cells?.[4]?.textContent || '').replace(/\s+/g, ' ').trim();
    };

    it('names the time columns Started and Duration', async () => {
      const el = await renderRows(EXECUTIONS);
      const headers = Array.from(
        el.shadowRoot?.querySelectorAll('thead th') || []
      ).map((th) => (th.textContent || '').trim());

      expect(headers).to.contain('Duration');
      expect(headers).to.contain('Started');
      expect(headers).to.not.contain('End Time');
      expect(headers).to.not.contain('Start Time');
    });

    it('shows the completed duration for a finished execution', async () => {
      const el = await renderRows([
        {
          id: 'exec-done',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:04:32Z',
        },
      ]);

      expect(cellText(el, 0)).to.equal('4m 32s');
    });

    it('shows live elapsed time for a running execution', async () => {
      const el = await renderRows([
        {
          id: 'exec-running',
          flow_id: 'flow-2',
          flow_name: 'Triage',
          status: 'RUNNING',
          start_time: new Date(Date.now() - 65_000).toISOString(),
        },
      ]);

      const text = cellText(el, 0);
      expect(text).to.match(/^Running · \d+m \d+s$/);
    });

    /** The Model cell and rendered duration label of one row. */
    const durationGeometry = (el: FlowExecutionsView, rowIndex: number) => {
      const cells = el.shadowRoot
        ?.querySelectorAll('tbody tr')
        [rowIndex]?.querySelectorAll('td');
      const durationCell = cells?.[4] as HTMLElement;
      const modelCell = cells?.[5] as HTMLElement;
      const durationText = durationCell?.querySelector(
        '.duration-text'
      ) as HTMLElement;
      return { modelCell, durationText };
    };

    it('keeps a live duration clear of the model cell', async () => {
      const el = await renderRows([
        {
          id: 'exec-running-long',
          flow_id: 'flow-2',
          flow_name: 'Triage',
          status: 'RUNNING',
          // 12m 30s elapsed, the case from the report.
          start_time: new Date(Date.now() - 12.5 * 60_000).toISOString(),
          model_alias: 'deepseek-v4.1-flash',
        },
      ]);

      expect(cellText(el, 0)).to.match(/^Running · 12m 3[01]s$/);

      const { modelCell, durationText } = durationGeometry(el, 0);
      // The label must end before the Model cell starts; when the Duration
      // column is too narrow the nowrap text paints over it (issue #1250).
      expect(durationText.getBoundingClientRect().right).to.be.at.most(
        modelCell.getBoundingClientRect().left + 1
      );
    });

    it('fits the practical widest live duration label without clipping', async () => {
      const el = await renderRows([
        {
          id: 'exec-running-max',
          flow_id: 'flow-2',
          flow_name: 'Triage',
          status: 'RUNNING',
          // ~41.7 days in: `formatDurationBetween` emits `999h 59m`, the
          // widest span the Duration column is tuned to fit. The formatter
          // has no hour cap, so anything longer clips with an ellipsis.
          start_time: new Date(
            Date.now() - (999 * 60 + 59) * 60_000
          ).toISOString(),
          model_alias: 'deepseek-v4.1-flash',
        },
      ]);

      expect(cellText(el, 0)).to.equal('Running · 999h 59m');

      const { modelCell, durationText } = durationGeometry(el, 0);
      expect(durationText.getBoundingClientRect().right).to.be.at.most(
        modelCell.getBoundingClientRect().left + 1
      );
    });

    it('shows the missing-value mark for a terminal execution with no end time', async () => {
      const el = await renderRows([
        {
          id: 'exec-legacy',
          flow_id: 'flow-3',
          flow_name: 'Legacy',
          status: 'FAILED',
          start_time: '2026-03-09T10:00:00Z',
        },
      ]);

      expect(cellText(el, 0)).to.equal('-');
    });

    it('shows the missing-value mark when the timestamps are unusable', async () => {
      const el = await renderRows([
        {
          id: 'exec-skew',
          flow_id: 'flow-4',
          flow_name: 'Skewed',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:05:00Z',
          end_time: '2026-03-09T10:00:00Z',
        },
      ]);

      expect(cellText(el, 0)).to.equal('-');
    });
  });

  describe('wave 7 columns', () => {
    /** Checks a box in the column picker the way an operator would. */
    async function toggleColumn(
      el: FlowExecutionsView,
      id: string,
      visible: boolean
    ) {
      const picker = el.shadowRoot?.querySelector('column-picker');
      const item = picker?.shadowRoot?.querySelector(
        `sl-menu-item[data-column="${id}"]`
      ) as HTMLElement & { checked: boolean };
      item.checked = visible;
      picker?.shadowRoot
        ?.querySelector('sl-menu')
        ?.dispatchEvent(new CustomEvent('sl-select', { detail: { item } }));
      await el.updateComplete;
    }

    async function renderRows(rows: unknown[]) {
      fetchStub = stub(rows);
      const el = (await fixture(
        html`<flow-executions-view></flow-executions-view>`
      )) as FlowExecutionsView;
      await waitUntil(
        () =>
          (el.shadowRoot?.querySelectorAll('tbody tr').length ?? 0) ===
          rows.length,
        'the requested execution rows did not finish rendering',
        { timeout: 10000 }
      );
      await el.updateComplete;
      return el;
    }

    it('lists the wave 7 columns in order', async () => {
      const el = await renderRows(EXECUTIONS);
      const headers = Array.from(
        el.shadowRoot?.querySelectorAll('thead th') || []
      ).map((th) => (th.textContent || '').trim());

      expect(headers).to.eql([
        'Flow',
        'Subject',
        'Status',
        'Started',
        'Duration',
        'Agent / model',
        'Tool calls',
        // Tokens before cost.
        'Tokens',
        '$ est.',
        '',
      ]);
    });

    it('shows the alias alone and +N for a multi model run', async () => {
      const el = await renderRows([
        {
          id: 'exec-multi',
          agent_type: 'codex',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:01:00Z',
          model_alias: 'anthropic/claude-sonnet-4',
          provider_name: 'anthropic',
          models_used: [
            {
              model_alias: 'anthropic/claude-sonnet-4',
              provider_name: 'anthropic',
              request_count: 4,
            },
            {
              model_alias: 'openai/gpt-5',
              provider_name: 'openai',
              request_count: 1,
            },
          ],
        },
      ]);

      const cell = el.shadowRoot?.querySelector('tbody .model-cell');
      expect(el.shadowRoot?.querySelector('tbody')?.textContent).to.contain(
        'Codex CLI'
      );
      // The list has no provider column, so the cell prints the alias once:
      // "anthropic/claude-sonnet-4 anthropic" said the vendor twice.
      expect(
        cell?.querySelector('.execution-model-alias')?.textContent
      ).to.equal('claude-sonnet-4');
      expect(cell?.querySelector('.execution-model-provider')).to.not.exist;
      expect(
        cell?.querySelector('.execution-model')?.getAttribute('title')
      ).to.contain('anthropic');
      expect(
        cell?.querySelector('.execution-model-more')?.textContent
      ).to.equal('+1');
      expect(
        cell?.querySelector('.execution-model')?.getAttribute('title')
      ).to.contain('openai/gpt-5');
    });

    it('chips only the runner that is not the account default', async () => {
      const el = await renderRows([
        {
          id: 'exec-hosted',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:01:00Z',
          runner: { kind: 'hosted', name: 'Preloop hosted' },
        },
        {
          id: 'exec-private',
          flow_id: 'flow-2',
          flow_name: 'Triage',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:01:00Z',
          runner: { kind: 'private', name: 'Office Mac' },
        },
      ]);

      // The account runs hosted by default, so "Hosted" on every row would
      // just repeat the default; only the run that left it is chipped.
      const badges = Array.from(
        el.shadowRoot!.querySelectorAll('[data-testid="runner-kind-badge"]')
      );
      expect(badges.map((badge) => badge.textContent!.trim())).to.eql([
        'Private',
      ]);
      expect(badges[0]!.getAttribute('data-runner-kind')).to.equal('private');
    });

    it('shows a dash when a run has no attributable model', async () => {
      const el = await renderRows([
        {
          id: 'exec-no-model',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:01:00Z',
        },
      ]);

      const cellText = () =>
        (
          el.shadowRoot?.querySelector('tbody .model-cell')?.textContent || ''
        ).trim();
      await waitUntil(
        () => cellText() === '-',
        'model cell should render the missing-value mark when the run has no model',
        { timeout: 4000 }
      );
      const cell = el.shadowRoot?.querySelector('tbody .model-cell');
      expect((cell?.textContent || '').trim()).to.equal('-');
      expect(cell?.querySelector('.execution-model-more')).to.not.exist;
    });

    it('writes the status as a soft title case chip', async () => {
      const el = await renderRows(EXECUTIONS);
      const chips = Array.from(
        el.shadowRoot?.querySelectorAll(
          'tbody .status-cell sl-badge:not([data-testid="runner-kind-badge"])'
        ) || []
      );

      expect(chips[0]?.textContent?.trim()).to.equal('Succeeded');
      expect(chips[0]?.getAttribute('variant')).to.equal('success');
      expect(chips[0]?.classList.contains('solid')).to.be.false;
      expect(chips[1]?.textContent?.trim()).to.equal('Running');
    });

    it('shows Started as relative time with the absolute time in the title', async () => {
      const el = await renderRows(EXECUTIONS);
      const started = el.shadowRoot?.querySelector('tbody .started-cell');

      expect(started?.getAttribute('title')).to.contain('2026-03-09');
      expect((started?.textContent || '').trim()).to.not.contain('2026-03-09');
    });

    it('states the token total before cost, and the parts on request', async () => {
      const el = await renderRows([TOKEN_EXECUTION]);

      await waitUntil(
        () => Boolean(el.shadowRoot?.querySelector('tbody token-figures')),
        'Expected the executions response to render its token figures'
      );

      const cells = Array.from(
        el.shadowRoot?.querySelectorAll('tbody tr td') || []
      );
      const tokenIndex = cells.findIndex((cell) =>
        cell.querySelector('token-figures')
      );
      const costIndex = cells.findIndex((cell) =>
        (cell.textContent || '').includes('$0.08')
      );
      expect(tokenIndex).to.be.greaterThan(-1);
      expect(tokenIndex, 'tokens before cost').to.be.lessThan(costIndex);

      // The list compares runs by their total; in, out and cached are their
      // own columns now, so the cell states one number instead of three.
      const figures = cells[tokenIndex].querySelector('token-figures')!;
      await (figures as unknown as { updateComplete: Promise<unknown> })
        .updateComplete;
      const text = (figures.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
      expect(text).to.contain('15.5K');
      expect(text).to.not.contain(' in');
      expect(text).to.not.contain('cache');
    });

    it('turns the token parts on from the column picker, each sortable', async () => {
      const el = await renderRows([TOKEN_EXECUTION]);
      const picker = el.shadowRoot?.querySelector('column-picker');
      expect(picker?.closest('thead tr'), 'the header offers the columns').to
        .exist;
      expect(el.shadowRoot?.querySelector('list-toolbar column-picker')).to.be
        .null;

      const items = Array.from(
        picker?.shadowRoot?.querySelectorAll('sl-menu-item') || []
      );
      const groupLabels = Array.from(
        picker?.shadowRoot?.querySelectorAll('sl-menu-label') || []
      ).map((label) => (label.textContent || '').trim());
      expect(groupLabels).to.contain('Tokens');
      const parts = items
        .map((item) => item.getAttribute('data-column'))
        .filter((id) => id && id.startsWith('tokens'));
      expect(parts).to.eql([
        'tokens',
        'tokens-in',
        'tokens-out',
        'tokens-cached',
      ]);

      const inItem = items.find(
        (item) => item.getAttribute('data-column') === 'tokens-in'
      )!;
      expect(inItem.hasAttribute('checked'), 'input is off by default').to.be
        .false;

      await toggleColumn(el, 'tokens-in', true);

      const headers = Array.from(
        el.shadowRoot?.querySelectorAll('thead th') || []
      ).map((th) => (th.textContent || '').trim());
      expect(headers).to.contain('In');
      const inHeader = el.shadowRoot?.querySelector(
        '.sort-button[data-sort-key="tokens-in"]'
      );
      expect(inHeader, 'the part sorts on its own').to.exist;
      expect(
        el.shadowRoot?.querySelector('.sort-button[data-sort-key="tokens"]'),
        'the total still sorts'
      ).to.exist;
    });

    it('remembers which columns an operator chose', async () => {
      const first = await renderRows([TOKEN_EXECUTION]);
      await toggleColumn(first, 'tokens-cached', true);

      // A second visit to the page, on the same browser profile.
      fetchStub.restore();
      const second = await renderRows([TOKEN_EXECUTION]);
      const headers = Array.from(
        second.shadowRoot?.querySelectorAll('thead th') || []
      ).map((th) => (th.textContent || '').trim());
      expect(headers).to.contain('Cached');
    });

    it('shows the estimated cost, dashing an unpriced run', async () => {
      const el = await renderRows([
        {
          id: 'exec-cost',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:01:00Z',
          estimated_cost: 0.083,
        },
        {
          id: 'exec-unpriced',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T09:00:00Z',
          end_time: '2026-03-09T09:01:00Z',
          estimated_cost: 0,
        },
      ]);

      const costCells = Array.from(
        el.shadowRoot?.querySelectorAll('tbody tr') || []
      ).map((row) => (row.querySelectorAll('td')[8]?.textContent || '').trim());
      expect(costCells).to.eql(['$0.08', '-']);
    });

    it('anchors the flow name at the execution and makes the row clickable', async () => {
      const el = await renderRows(EXECUTIONS);
      const row = el.shadowRoot?.querySelector('tbody tr');
      const link = row?.querySelector('a.row-link') as HTMLAnchorElement;

      expect(link?.getAttribute('href')).to.contain(
        '/console/flows/executions/exec-aaaaaaaa-1'
      );
      expect(row?.classList.contains('execution-row')).to.be.true;
    });

    it('offers open, open session and the run control in the row menu', async () => {
      const el = await renderRows(EXECUTIONS);
      const menus = Array.from(
        el.shadowRoot?.querySelectorAll('tbody resource-actions') || []
      ) as Array<
        HTMLElement & { actions: Array<{ id: string; href?: string }> }
      >;

      expect(menus.length).to.equal(2);
      const finished = menus[0].actions.map((action) => action.id);
      expect(finished).to.eql(['open', 'retry', 'open-session']);
      expect(menus[0].actions[2].href).to.contain('?tab=transcript');
      const running = menus[1].actions.map((action) => action.id);
      expect(running).to.contain('cancel');
    });

    // The running row carries no session reference, and a link to a session
    // that does not exist lands on a search with no results.
    it('offers no session link for a run that never opened one', async () => {
      const el = await renderRows(EXECUTIONS);
      const menus = Array.from(
        el.shadowRoot?.querySelectorAll('tbody resource-actions') || []
      ) as Array<HTMLElement & { actions: Array<{ id: string }> }>;

      expect(menus[1].actions.map((action) => action.id)).to.not.contain(
        'open-session'
      );
    });

    it('offers retry on a failed run', async () => {
      const el = await renderRows([
        {
          id: 'exec-failed',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'FAILED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:01:00Z',
        },
      ]);
      const menu = el.shadowRoot?.querySelector(
        'tbody resource-actions'
      ) as HTMLElement & { actions: Array<{ id: string }> };

      expect(menu.actions.map((action) => action.id)).to.contain('retry');
    });

    it('asks for 25 rows a page', async () => {
      await renderRows([]);
      expect(
        fetchStub.getCalls().some((c) => String(c.args[0]).includes('limit=26'))
      ).to.be.true;
    });

    it('pages with the shared pager and a chosen page size', async () => {
      const el = await renderRows(EXECUTIONS);
      const urls = () => fetchStub.getCalls().map((c) => String(c.args[0]));
      const pager = el.shadowRoot!.querySelector('table-pagination')!;
      pager.dispatchEvent(
        new CustomEvent('page-change', { detail: { pageIndex: 1 } })
      );
      await waitUntil(
        () => urls().some((url) => url.includes('skip=25')),
        'second page of 25'
      );
      pager.dispatchEvent(
        new CustomEvent('page-size-change', { detail: { pageSize: 50 } })
      );
      await waitUntil(
        () => urls().some((url) => url.includes('limit=51')),
        'first page of 50'
      );
      expect(el.shadowRoot!.querySelector('.pagination')).to.equal(null);
    });

    it('says live updates are off before a connection exists, never disconnected', async () => {
      const el = await renderRows(EXECUTIONS);
      const status = el.shadowRoot?.querySelector('.connection-status');

      expect(status?.getAttribute('data-connection')).to.equal('off');
      expect((status?.textContent || '').trim()).to.equal('Live updates off');
      expect(el.shadowRoot?.textContent).to.not.contain('Disconnected');
      expect(el.shadowRoot?.querySelector('.connection-dot.dropped')).to.not
        .exist;
    });

    it('turns the indicator red only after a live connection dropped', async () => {
      const el = await renderRows(EXECUTIONS);
      (el as unknown as { wsConnected: boolean }).wsConnected = true;
      (el as unknown as { wsWasConnected: boolean }).wsWasConnected = true;
      await el.updateComplete;
      expect(
        el.shadowRoot?.querySelector('.connection-status')?.textContent?.trim()
      ).to.equal('Live updates on');

      (el as unknown as { wsConnected: boolean }).wsConnected = false;
      await el.updateComplete;
      const status = el.shadowRoot?.querySelector('.connection-status');
      expect(status?.getAttribute('data-connection')).to.equal('dropped');
      expect((status?.textContent || '').trim()).to.equal('Live updates lost');
    });
  });

  describe('wave 7 review fixes', () => {
    async function render() {
      const el = (await fixture(
        html`<flow-executions-view></flow-executions-view>`
      )) as FlowExecutionsView;
      await waitUntil(
        () =>
          !!el.shadowRoot?.querySelector('tbody tr') ||
          (el as unknown as { loadError: string | null }).loadError !== null,
        'execution rows or the load error did not finish rendering',
        { timeout: 10000 }
      );
      await el.updateComplete;
      return el;
    }

    async function clickDialogButton(label: string) {
      const dialog = document.body.querySelector(
        'confirm-dialog'
      ) as ConfirmDialog | null;
      expect(dialog, 'confirm-dialog is mounted').to.exist;
      await dialog!.updateComplete;
      const button = [
        ...(dialog!.shadowRoot?.querySelectorAll('sl-button') || []),
      ].find((candidate) => candidate.textContent?.trim() === label);
      expect(button, `dialog button "${label}"`).to.exist;
      (button as HTMLElement).click();
      await tick(20);
    }

    function actionById(el: FlowExecutionsView, id: string) {
      const menus = Array.from(
        el.shadowRoot?.querySelectorAll('tbody resource-actions') || []
      ) as Array<
        HTMLElement & {
          actions: Array<{
            id: string;
            onClick?: () => void;
            disabled?: boolean;
            tooltip?: string;
          }>;
        }
      >;
      for (const menu of menus) {
        const action = menu.actions.find((candidate) => candidate.id === id);
        if (action) return action;
      }
      throw new Error(`no "${id}" action in the row menus`);
    }

    it('states a failed load, keeps live updates, and retries on demand', async () => {
      let fail = true;
      fetchStub = sinon.stub(window, 'fetch').callsFake(async () => {
        if (fail) throw new Error('Network unreachable');
        return new Response(JSON.stringify(EXECUTIONS), { status: 200 });
      });
      const connect = sinon.spy(unifiedWebSocketManager, 'subscribe');

      const el = await render();

      expect(el.shadowRoot?.querySelector('sl-alert.load-error')).to.exist;
      expect(el.shadowRoot?.textContent).to.contain(
        'Could not load the executions'
      );
      // The old code threw out of connectedCallback before subscribing.
      expect(connect.called, 'still subscribed to live updates').to.be.true;
      expect(el.shadowRoot?.textContent).to.not.contain('No executions found');

      fail = false;
      (
        el.shadowRoot?.querySelector('.load-error .retry-button') as HTMLElement
      ).click();
      await tick();
      await el.updateComplete;

      expect(el.shadowRoot?.querySelector('sl-alert.load-error')).to.not.exist;
      expect(el.shadowRoot?.querySelectorAll('tbody tr').length).to.equal(2);
    });

    it('explains the disabled retry for a controller continuation in the list', async () => {
      fetchStub = sinon.stub(window, 'fetch').resolves(
        new Response(
          JSON.stringify([
            {
              id: 'repair',
              flow_id: 'flow-1',
              flow_name: 'Follow-up',
              status: 'FAILED',
              start_time: '2026-09-15T15:25:00Z',
              resume_of: 'publisher',
            },
          ]),
          { status: 200 }
        )
      );
      const el = await render();
      expect(el.shadowRoot?.querySelectorAll('tbody tr').length).to.equal(1);
      const action = actionById(el, 'retry');
      expect(action.disabled).to.be.true;
      expect(action.tooltip).to.contain('follow-up preview');
    });

    it('explains the disabled retry for a paused-run continuation in the list', async () => {
      fetchStub = sinon.stub(window, 'fetch').resolves(
        new Response(
          JSON.stringify([
            {
              id: 'resumed',
              flow_id: 'flow-1',
              status: 'SUCCEEDED',
              start_time: '2026-09-15T15:25:00Z',
              park_resume_of: 'original',
            },
          ]),
          { status: 200 }
        )
      );
      const el = await render();
      const action = actionById(el, 'retry');
      expect(action.disabled).to.be.true;
      expect(action.tooltip).to.contain('Run the original execution again');
    });

    it('asks before it cancels a run and does nothing when the answer is no', async () => {
      const requests: string[] = [];
      fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
        requests.push(String(input));
        return new Response(JSON.stringify(EXECUTIONS), { status: 200 });
      });
      const el = await render();

      actionById(el, 'cancel').onClick?.();
      await tick(20);

      const dialog = document.body.querySelector(
        'confirm-dialog'
      ) as ConfirmDialog;
      await dialog.updateComplete;
      expect(dialog.shadowRoot?.textContent).to.contain('Stop the run of');
      expect(
        dialog.shadowRoot?.querySelector('sl-dialog')?.getAttribute('label')
      ).to.equal('Cancel run');

      await clickDialogButton('Keep running');
      expect(requests.some((url) => url.includes('/command'))).to.be.false;
    });

    it('sends the stop only after the run cancel is confirmed', async () => {
      const requests: string[] = [];
      fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
        requests.push(String(input));
        return new Response(JSON.stringify(EXECUTIONS), { status: 200 });
      });
      const el = await render();

      actionById(el, 'cancel').onClick?.();
      await tick(20);
      await clickDialogButton('Cancel run');

      expect(
        requests.some((url) =>
          url.includes('/api/v1/flows/executions/exec-bbbbbbbb-2/command')
        )
      ).to.be.true;
    });

    it('stops a queued run and shows it as STOPPED without a reload', async () => {
      // A run that never started: the stop command writes STOPPED itself and
      // there is no runtime to publish a status update, so the row has to
      // change on the strength of the accepted command. The follow-up list
      // read is held open here, and still answers PENDING when it lands, the
      // way a read that raced the write would.
      const pending = [
        {
          id: 'exec-queued',
          flow_id: 'flow-1',
          flow_name: 'Automated runs',
          status: 'PENDING',
          start_time: '2026-09-15T15:25:00Z',
        },
      ];
      let release: () => void = () => {};
      const reload = new Promise<void>((resolve) => {
        release = resolve;
      });
      let listReads = 0;
      let commands = 0;
      fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        if (url.includes('/command') && method === 'POST') {
          commands += 1;
          return new Response(JSON.stringify({ status: 'stopped' }), {
            status: 200,
          });
        }
        listReads += 1;
        if (listReads > 1) await reload;
        return new Response(JSON.stringify(pending), { status: 200 });
      });
      const el = await render();

      const statusText = () =>
        (
          el.shadowRoot?.querySelector('tbody tr td:nth-child(3)')
            ?.textContent || ''
        ).trim();
      expect(statusText()).to.contain('Pending');

      actionById(el, 'cancel').onClick?.();
      await tick(20);
      await clickDialogButton('Cancel run');

      expect(commands, 'the stop was sent').to.equal(1);
      expect(statusText(), 'the row still read Pending').to.contain('Stopped');

      release();
      await tick(20);
    });

    function stubFailedRetry(flows: unknown[]) {
      const executions = [
        {
          id: 'exec-failed',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'FAILED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:01:00Z',
        },
      ];
      return sinon.stub(window, 'fetch').callsFake(async (input) => {
        const url = String(input);
        if (url.includes('/retry')) {
          return new Response(JSON.stringify({}), { status: 200 });
        }
        if (url.includes('/api/v1/flows/executions')) {
          return new Response(JSON.stringify(executions), { status: 200 });
        }
        if (url.includes('/api/v1/flows')) {
          return new Response(JSON.stringify(flows), { status: 200 });
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
    }

    it('disables retry for a read-only review from the flow summary', async () => {
      fetchStub = stubFailedRetry([{ id: 'flow-1', ci_only: true }]);
      const el = await render();
      await waitUntil(() => actionById(el, 'retry').disabled === true);
      expect(actionById(el, 'retry').tooltip).to.contain(
        'restricted CI identity'
      );
    });

    it('opens retry confirm with the current flow model from the flows list', async () => {
      fetchStub = stubFailedRetry([
        {
          id: 'flow-1',
          name: 'Nightly Sync',
          agent_type: 'codex',
          ai_model_name: 'gpt-4o-mini',
        },
      ]);
      const el = await render();
      await waitUntil(
        () =>
          fetchStub.getCalls().some((call) => {
            const url = String(call.args[0]);
            return (
              url.includes('/api/v1/flows') && !url.includes('/executions')
            );
          }),
        'flows list loaded for retry confirm',
        { timeout: 4000 }
      );
      await tick(20);
      // Names and models come from the summaries, not the full /flows rows.
      const flowLists = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter(
          (url) => url.includes('/api/v1/flows') && !url.includes('/executions')
        );
      expect(flowLists.length).to.be.greaterThan(0);
      expect(flowLists.every((url) => url.includes('/api/v1/flows/summary'))).to
        .be.true;

      actionById(el, 'retry').onClick?.();
      await tick(20);

      const dialog = document.body.querySelector(
        'confirm-dialog'
      ) as ConfirmDialog;
      expect(dialog, 'confirm-dialog is mounted').to.exist;
      await dialog.updateComplete;
      const text = dialog.shadowRoot?.textContent || '';
      expect(text).to.contain('codex');
      expect(text).to.contain('gpt-4o-mini');
      expect(text).to.contain('re-resolved from the current flow definition');
    });

    it('says so when a retry comes back without a run to open', async () => {
      fetchStub = stubFailedRetry([
        {
          id: 'flow-1',
          name: 'Nightly Sync',
          agent_type: 'codex',
          ai_model_name: 'gpt-4o-mini',
        },
      ]);
      const el = await render();
      const toasts: string[] = [];
      el.addEventListener('show-toast', (event) => {
        toasts.push((event as CustomEvent).detail.message);
      });

      actionById(el, 'retry').onClick?.();
      await tick(20);
      await clickDialogButton('Retry run');
      await tick();

      expect(toasts).to.eql([
        'The retry did not return a new run. Check the executions list.',
      ]);
    });

    it('drops the connection-state listener when the view goes away', async () => {
      fetchStub = stub(EXECUTIONS);
      const unsubscribeState = sinon.spy();
      sinon
        .stub(unifiedWebSocketManager, 'onStateChange')
        .returns(unsubscribeState);

      const el = await render();
      expect(unsubscribeState.called).to.be.false;

      el.remove();
      await tick(0);

      expect(unsubscribeState.calledOnce, 'state listener released').to.be.true;
    });
  });
  describe('execution links', () => {
    const startUrl = window.location.pathname + window.location.search;

    afterEach(() => {
      window.history.replaceState(null, '', startUrl);
    });

    /**
     * Every link a run offers has to be an app-absolute path.
     *
     * The list is served at /console/flows/executions, so a link built
     * relative to the page resolved to /console/flows/console/flows/... and
     * 404ed. The assertion is deliberately blunt: any href this view hands
     * out must start at the root.
     */
    it('keeps every execution link absolute from the executions page', async () => {
      window.history.replaceState(null, '', '/console/flows/executions');
      fetchStub = stub(EXECUTIONS);
      const el = (await fixture(
        html`<flow-executions-view></flow-executions-view>`
      )) as FlowExecutionsView;
      await tick();
      await el.updateComplete;

      const hrefs = Array.from(
        el.shadowRoot?.querySelectorAll('a[href]') || []
      ).map((anchor) => anchor.getAttribute('href') || '');
      expect(hrefs.length, 'rows carry links').to.be.greaterThan(0);
      for (const href of hrefs) {
        expect(href, `${href} starts at the app root`).to.match(/^\//u);
        expect(href, `${href} is not doubled`).to.not.contain(
          '/console/flows/console/'
        );
      }

      expect(hrefs).to.contain('/console/flows/executions/exec-aaaaaaaa-1');
      expect(
        (
          el as unknown as { executionUrl: (e: unknown) => string }
        ).executionUrl(EXECUTIONS[1])
      ).to.equal('/console/flows/executions/exec-bbbbbbbb-2');

      const actionHrefs = (
        el as unknown as {
          getRowActions: (e: unknown) => { href?: string }[];
        }
      )
        .getRowActions(EXECUTIONS[0])
        .map((action) => action.href)
        .filter((href): href is string => typeof href === 'string');
      expect(actionHrefs.length, 'row actions carry links').to.be.greaterThan(
        0
      );
      for (const href of actionHrefs) {
        expect(href, `${href} starts at the app root`).to.match(/^\//u);
        expect(href, `${href} is not doubled`).to.not.contain(
          '/console/flows/console/'
        );
      }
    });
  });
});
