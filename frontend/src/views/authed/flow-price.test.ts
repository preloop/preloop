import { expect } from '@open-wc/testing';
import { render } from 'lit';
import sinon from 'sinon';
import { getUserProfile, invalidateUserProfileCache } from '../../api';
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
  const window = { since: '2026-01-01', runs: 1, total_execs: 1 };
  view['classicPermissions'] = ['view_flows', 'view_cost'];
  view['flows'] = [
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
  }));
  view['willUpdate']();
  return view;
}

describe('Flow price coverage', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
    invalidateUserProfileCache();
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

  it('uses lifetime price coverage on detail and on all three agent layouts', async () => {
    localStorage.setItem('accessToken', 'test-only');
    sinon.stub(window, 'fetch').resolves(
      Response.json({
        id: 'member',
        account_id: 'account',
        permissions: ['view_flows', 'view_cost'],
      })
    );
    await getUserProfile();
    const detail = document.createElement('flow-view') as FlowView;
    const agents = document.createElement('agents-view') as AgentsView;
    agents['access'] = {
      canSpend: true,
      canList: true,
      canReadSessions: false,
      scope: null,
    };
    detail['permissionsKnown'] = true;
    expect(detail['canViewCost'] && agents['costVisible']()).to.equal(true);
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
        flow_status: 'active',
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
      // A lifetime price cannot stand in for the independent 30-day mean.
      detail['rangeCost'] = null;
      const facts = text(detail['renderFacts'](false));
      expect(facts).to.contain('Cost per run');
      expect(facts).to.contain('See Cost');
      expect(facts).not.to.match(/\$|Unpriced/);
      for (const template of [
        detail['renderSummaryStrip'](),
        detail['renderCostTab'](),
        cell(agents['getListRows']()[0]),
        agents['renderAgentCard'](flow),
        agents['renderCanvas'](),
      ]) {
        const rendered = text(template);
        if (expected) expect(rendered).to.contain(expected);
        else expect(rendered).not.to.match(/\$|Unpriced/);
      }
    }

    detail['withdrawCost']();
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
      detail['renderFacts'](false),
      detail['renderCostTab'](),
      cell(agents['getListRows']()[0]),
      agents['renderAgentCard'](denied),
      agents['renderCanvas'](),
    ]) {
      expect(text(template)).not.to.match(/\$|Unpriced|subtotal/);
    }
  });

  it('discards held Flow coverage and rejects estimates marked withheld', () => {
    const agents = document.createElement('agents-view') as AgentsView;
    const flow = {
      id: 'example',
      name: 'Example',
      execution_stats: {
        estimated_cost: 0,
        unpriced_requests: 1,
        window_unpriced_requests: 2,
      },
    };
    agents['access'] = {
      canSpend: false,
      canList: true,
      canReadSessions: false,
      scope: null,
    };
    agents['flows'] = agents['withheldFlows']([flow]);
    expect(JSON.stringify(agents['flows'])).not.to.include('unpriced_requests');
    agents['access'] = {
      canSpend: true,
      canList: true,
      canReadSessions: false,
      scope: null,
    };
    agents['flows'] = [{ ...flow, cost_withheld: true }];
    expect(agents['getListRows']()[0].spend.kind).to.equal('withheld');
    expect(text(agents['renderAgentCard'](agents['flows'][0]))).not.to.match(
      /\$|Unpriced/
    );
  });

  it('retires old Flow figures on Agents when the Flow read is refused', async () => {
    const agents = document.createElement('agents-view') as AgentsView;
    const flow = {
      id: 'flow',
      name: 'Example',
      execution_stats: { estimated_cost: 0, unpriced_requests: 1 },
    };
    localStorage.setItem('accessToken', 'test-only');
    let status = 200;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      expect(init?.method || 'GET').to.equal('GET');
      if (String(input).includes('/flows/summary'))
        return Response.json(status === 200 ? [flow] : {}, { status });
      return Response.json([]);
    });
    const access = {
      canSpend: true,
      canList: true,
      canReadSessions: false,
      scope: null,
    };
    agents['agentKinds'] = ['flows'];
    agents['access'] = access;
    agents['checkAccess'] = async () => access;
    agents['refreshGatewaySummary'] = async () => {};
    await agents['loadAgents']();
    expect(text(agents['renderCanvas']())).to.include('$0.00 subtotal');
    status = 503;
    await agents['loadAgents']();
    expect(text(agents['renderCanvas']())).to.include('$0.00 subtotal');
    status = 403;
    await agents['loadAgents']();
    expect(text(agents['renderCanvas']())).not.to.match(/\$|Unpriced|subtotal/);
    expect(agents['getListRows']().some((row) => row.spend.kind === 'amount'))
      .to.be.false;
  });
});
