import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';

import './flow-execution-view';
import type { FlowExecutionView } from './flow-execution-view';

/**
 * The execution page's pre-check panel (#2541): the decision, why, the rule
 * that decided and the matched items the run was given. Nothing for a run
 * without a pre-check.
 */
describe('FlowExecutionView pre-check panel', () => {
  let execution: Record<string, unknown>;

  const RUN_DOCUMENT = {
    decision: 'run',
    run_if: 'any',
    forced: false,
    evaluated_at: '2026-03-09T10:00:02Z',
    checks: {
      stale_prs: {
        matched: true,
        count: 1,
        summary: '1 open pull request needs attention',
        items: [
          {
            number: 101,
            title: 'Fix login redirect',
            url: 'https://example.com/acme/app/pull/101',
            reasons: ['failing_checks', 'unresolved_review_threads'],
          },
        ],
      },
      main_red: { matched: false, count: 0, summary: 'main is green' },
    },
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/logs')) {
        return new Response(JSON.stringify({ logs: [] }), { status: 200 });
      }
      if (url.includes('/flows/executions/exec-1')) {
        return new Response(JSON.stringify(execution), { status: 200 });
      }
      if (url.includes('/flows/flow-1')) {
        return new Response(
          JSON.stringify({ id: 'flow-1', name: 'Pull request shepherd' }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({ logs: [], items: [] }), {
        status: 200,
      });
    });
  });

  afterEach(() => {
    fixtureCleanup();
    sinon.restore();
    localStorage.clear();
  });

  const load = async (): Promise<FlowExecutionView> => {
    const el = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;
    el.executionId = 'exec-1';
    await el.updateComplete;
    await waitUntil(
      () => (el as any).execution?.id === 'exec-1',
      'execution did not load'
    );
    await el.updateComplete;
    return el;
  };

  const decisionRoot = async (el: FlowExecutionView) => {
    const decision = el.shadowRoot!.querySelector(
      '[data-precheck-panel] flow-precheck-decision'
    ) as HTMLElement & { updateComplete: Promise<boolean> };
    expect(decision, 'decision component').to.exist;
    await decision.updateComplete;
    return decision.shadowRoot!;
  };

  it('lists the matched items a run was started with and the deciding rule', async () => {
    execution = {
      id: 'exec-1',
      flow_id: 'flow-1',
      status: 'SUCCEEDED',
      start_time: '2026-03-09T10:00:03Z',
      end_time: '2026-03-09T10:04:00Z',
      mcp_usage_logs: [],
      precheck: RUN_DOCUMENT,
    };
    const el = await load();
    const root = await decisionRoot(el);
    expect(
      root.querySelector('[data-precheck-decision]')!.textContent!.trim()
    ).to.equal('Ran');
    expect(root.querySelector('[data-precheck-rule]')!.textContent).to.contain(
      'run_if: any, and stale_prs matched.'
    );
    const items = root.querySelectorAll(
      '[data-precheck-check="stale_prs"] [data-precheck-item]'
    );
    expect(items).to.have.length(1);
    expect(items[0].textContent).to.contain('#101 Fix login redirect');
    expect(items[0].textContent).to.contain(
      'failing checks, unresolved review threads'
    );
    expect(
      root.querySelector('[data-precheck-check="main_red"]')!.textContent
    ).to.contain('No match');
  });

  it('explains a skip: no agent, the fold, the reason and the summary', async () => {
    execution = {
      id: 'exec-1',
      flow_id: 'flow-1',
      status: 'SKIPPED',
      start_time: '2026-03-09T08:00:00Z',
      end_time: '2026-03-09T09:45:00Z',
      mcp_usage_logs: [],
      model_output_summary: 'No open pull requests need attention',
      precheck: {
        decision: 'skip',
        reason: 'nothing_to_do',
        run_if: 'any',
        checks: { stale_prs: { matched: false, count: 0, items: [] } },
        skip_count: 22,
        first_skipped_at: '2026-03-09T08:00:00Z',
        last_skipped_at: '2026-03-09T09:45:00Z',
      },
    };
    const el = await load();
    const panel = el.shadowRoot!.querySelector('[data-precheck-panel]')!;
    expect(panel.textContent).to.contain('No agent started.');
    expect(panel.textContent).to.contain('Skipped 22 times in a row');
    const root = await decisionRoot(el);
    const chip = root.querySelector('[data-precheck-decision]')!;
    expect(chip.getAttribute('variant')).to.equal('neutral');
    expect(chip.textContent!.trim()).to.equal('Skipped');
    expect(root.textContent).to.contain('nothing to do');
    expect(root.textContent).to.contain('No open pull requests need attention');
    expect(root.querySelector('[data-precheck-rule]')!.textContent).to.contain(
      'run_if: any, and no check matched.'
    );
  });

  it('renders nothing for a run that had no pre-check', async () => {
    execution = {
      id: 'exec-1',
      flow_id: 'flow-1',
      status: 'SUCCEEDED',
      start_time: '2026-03-09T10:00:03Z',
      end_time: '2026-03-09T10:04:00Z',
      mcp_usage_logs: [],
      precheck: null,
    };
    const el = await load();
    expect(el.shadowRoot!.querySelector('[data-precheck-panel]')).to.equal(
      null
    );
  });
});
