import { expect } from '@open-wc/testing';
import { render } from 'lit';
import type { AgentsView } from './agents-view';
import './agents-view';
import type { FlowView } from './flow-view';
import './flow-view';
import {
  sortFlowListRows,
  type FlowListRow,
  type FlowsView,
} from './flows-view';

function text(template: unknown): string {
  const host = document.createElement('div');
  render(template, host);
  return (host.textContent || '').replace(/\s+/g, ' ').trim();
}

function catalogue(): FlowsView {
  const view = document.createElement('flows-view') as FlowsView;
  view['canViewCost'] = true;
  const window = { since: '2026-01-01', runs: 1, total_execs: 1 };
  view['acceptFlowRows'](
    [
      { cost: null, window_unpriced_requests: 1 },
      { cost: 0, window_unpriced_requests: 0 },
      { cost: 1.75, window_unpriced_requests: 1, unpriced_requests: 0 },
      { cost: null, window_unpriced_requests: null },
      { estimated_cost: 55 },
    ].map((stats, i) => ({
      id: String(i),
      name: String(i),
      is_enabled: true,
      execution_stats: { ...window, ...stats },
    })),
    Promise.resolve(null),
    'month',
    () => false
  );
  view['willUpdate']();
  return view;
}

describe('Flow price coverage', () => {
  afterEach(() => {
    window.history.replaceState(null, '', window.location.pathname);
  });

  it('distinguishes unpriced, measured and missing window prices on lists and cards', () => {
    const view = catalogue();
    const cell = view.table.columns.find((c) => c.id === 'cost')!.cell;
    for (const show of [cell, (row: FlowListRow) => view.renderFlowCard(row)]) {
      const [unknown, zero, mixed, masked, omitted] = view.rows.map(
        (row: FlowListRow) => text(show(row))
      );
      expect(unknown).to.contain('Unpriced');
      expect(unknown).not.to.contain('$');
      expect(zero).to.contain('$0.00');
      expect(mixed).to.contain('$1.75');
      expect(mixed).to.contain('subtotal');
      expect(masked).not.to.match(/\$|Unpriced/);
      expect(omitted).not.to.contain('$');
    }
  });

  it('sorts measured window prices ahead of missing prices in both directions', () => {
    const view = catalogue();
    const ids = (rows: FlowListRow[]): string[] => rows.map((row) => row.id);
    for (const desc of [true, false]) {
      const order = [...(desc ? ['2', '1'] : ['1', '2']), '0', '3', '4'];
      view.table.setSorting([{ id: 'cost', desc }]);
      expect(ids(view.visibleRows)).to.deep.equal(order);
      expect(
        ids(sortFlowListRows(view.rows, 'cost', desc ? 'desc' : 'asc'))
      ).to.deep.equal(order);
    }
  });

  it('uses lifetime price coverage on detail and on all three agent layouts', () => {
    const detail = document.createElement('flow-view') as FlowView;
    const agents = document.createElement('agents-view') as AgentsView;
    detail['canReadSummaryCost'] = (): boolean => true;
    agents['access'] = {
      canSpend: true,
      canList: true,
      canReadSessions: false,
      scope: null,
    };
    const cell = agents.agentTable.columns.find((c) => c.id === 'spend')!.cell;
    for (const [amount, missing, expected] of [
      [null, 1, 'Unpriced'],
      [0, 0, '$0.00'],
      [0, 2, '$0.00 subtotal'],
      [1.75, 1, '$1.75 subtotal'],
      [2, undefined, '$2.00'],
      [0, undefined, '$0.00'],
      [undefined, undefined, ''],
      [null, null, ''],
    ] as const) {
      const flow = {
        id: 'flow',
        name: 'Example',
        execution_stats: {
          total_execs: 1,
          estimated_cost: amount,
          unpriced_requests: missing,
          window_unpriced_requests: 0,
        },
      };
      detail['flow'] = flow;
      agents['flows'] = [flow];
      agents['loading'] = false;
      for (const template of [
        detail['renderSummaryStrip'](),
        cell(agents['getListRows']()[0]),
        agents['renderAgentCard'](flow),
        agents['renderCanvas'](),
      ]) {
        const rendered = text(template);
        if (expected) expect(rendered).to.contain(expected);
        else expect(rendered).not.to.match(/\$|Unpriced/);
      }
    }

    detail['summaryRevision']++;
    agents['access'].canSpend = false;
    const denied = {
      id: 'flow',
      name: 'Example',
      execution_stats: {
        total_execs: 1,
        estimated_cost: 3,
        unpriced_requests: 1,
      },
    };
    detail['flow'] = denied;
    agents['flows'] = [denied];
    for (const template of [
      detail['renderSummaryStrip'](),
      cell(agents['getListRows']()[0]),
      agents['renderAgentCard'](denied),
      agents['renderCanvas'](),
    ]) {
      expect(text(template)).not.to.match(/\$|Unpriced|subtotal/);
    }
  });
});
