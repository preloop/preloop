import { expect } from '@open-wc/testing';
import {
  casesRangeText,
  flowHeaderSentence,
  flowLoadProblem,
  flowNeighbours,
  flowState,
  flowTabFromSearch,
  flowTabHref,
} from './flow-console-page';

describe('flow console page helpers', () => {
  it('reads the tab from the address and defaults to Activity', () => {
    expect(flowTabFromSearch('')).to.equal('activity');
    expect(flowTabFromSearch('?tab=cost')).to.equal('cost');
    expect(flowTabFromSearch('?tab=nonsense')).to.equal('activity');
  });

  it('keeps other query parameters and drops the tab for Activity', () => {
    expect(
      flowTabHref('/console/flows/f1', '?edit=false&x=1', 'setup')
    ).to.equal('/console/flows/f1?edit=false&x=1&tab=setup');
    expect(flowTabHref('/console/flows/f1', '?tab=setup', 'activity')).to.equal(
      '/console/flows/f1'
    );
  });

  it('names the state, retired first', () => {
    expect(flowState({ is_enabled: true })).to.equal('Enabled');
    expect(flowState({ is_enabled: false })).to.equal('Paused');
    expect(flowState({ is_enabled: true, retired_at: '2026-01-01' })).to.equal(
      'Retired'
    );
  });

  it('names trigger and runner in one sentence', () => {
    expect(
      flowHeaderSentence(
        { name: 'x', agent_type: 'codex' },
        'Pull request opened'
      )
    ).to.equal('Pull request opened. Codex CLI runs on a hosted runner.');
    expect(
      flowHeaderSentence(
        { name: 'x', agent_type: 'codex', runner_pool: 'build' },
        'Webhook'
      )
    ).to.equal('Webhook. Codex CLI runs on the runner pool build.');
    expect(
      flowHeaderSentence(
        {
          name: 'x',
          agent_type: 'codex',
          agent_config: { execution_path: 'persistent' },
        },
        ''
      )
    ).to.equal('Codex CLI runs on a persistent agent.');
  });

  it('lists neighbours in spec order, only what the flow names', () => {
    const tracker = '0b8f5a8e-6f0c-4b8e-9f43-1b1b1b1b1b1b';
    const rows = flowNeighbours(
      {
        id: 'f1',
        name: 'x',
        trigger_event_source: tracker,
        ai_model_id: 'm1',
        ai_model_name: 'Synthetic model',
      },
      { tracker: 'Example tracker' }
    );
    expect(rows.map((r) => r.kind)).to.deep.equal([
      'tracker',
      'model',
      'runner',
      'rules',
      'proposals',
    ]);
    expect(rows[0]!.label).to.equal('Example tracker');
    expect(rows[1]!.href).to.equal('/console/models/m1');
    expect(rows[4]!.href).to.contain('flow_id=f1');
    expect(
      flowNeighbours({ id: 'f2', name: 'y', trigger_event_source: 'webhook' })
        .map((r) => r.kind)
        .includes('tracker')
    ).to.equal(false);
  });

  it('states the range of cases with the server total only', () => {
    expect(casesRangeText(0, 25, 1412)).to.equal('1–25 of 1,412');
    expect(casesRangeText(1, 3, null)).to.equal('51–53');
    expect(casesRangeText(0, 0, 0)).to.equal('No cases');
  });

  it('tells no access from a read that failed', () => {
    expect(flowLoadProblem({ status: 404 })).to.equal('no-access');
    expect(flowLoadProblem({ status: 403 })).to.equal('no-access');
    expect(flowLoadProblem({ status: 500 })).to.equal('error');
    expect(flowLoadProblem(new Error('network'))).to.equal('error');
  });
});
