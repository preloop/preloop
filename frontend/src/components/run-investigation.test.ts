import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { invalidateUserProfileCache } from '../api';
import { mockApi, type MockApi } from '../test-helpers/capability-api';
import type { RunInvestigation } from './run-investigation';
import './run-investigation';

const row = {
  id: 'session-1',
  title: 'Build',
  flow_execution_id: 'run-1',
  agent_id: 'agent-1',
  supervision_state: 'failed',
  estimated_cost: 0.25,
  cost_is_known: true,
};
const path = '/api/v1/runtime-sessions';

describe('Run investigation', () => {
  let api: MockApi;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'fixture');
    invalidateUserProfileCache();
  });
  afterEach(() => {
    api.restore();
    invalidateUserProfileCache();
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', '/');
  });

  it('uses the exact run, rejects unrelated rows and opens only the requested outcome', async () => {
    api = mockApi({
      routes: [
        {
          path,
          body: {
            items: [
              row,
              { ...row, id: 'session-2' },
              { ...row, id: 'other', flow_execution_id: 'another' },
            ],
          },
        },
        {
          path: path + '/session-2/tree',
          body: [
            {
              id: 'session-2',
              spawn_id: 'worker',
              outcome: { state: 'failed', pull_requests: [] },
            },
          ],
        },
      ],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation executionId="run-1"></run-investigation>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => root.querySelectorAll('article').length === 2);
    expect(
      new URLSearchParams(api.callsTo(path)[0].search).get('flow_execution_id')
    ).to.equal('run-1');
    const second = root.querySelectorAll('article')[1];
    expect(second.querySelector('a')?.search).to.equal('?sessionId=session-2');
    expect(
      second.querySelector<HTMLAnchorElement>('a[href*="artifacts"]')?.search
    ).to.equal('?sessionId=session-2');
    expect(api.callsTo(/tree$/)).to.be.empty;
    second.querySelector('summary')!.click();
    await waitUntil(() => api.callsTo(/tree$/).length === 1);
    expect(api.callsTo(/tree$/)[0].path).to.equal(path + '/session-2/tree');
    expect(api.calls.every((call) => call.method === 'GET')).to.be.true;
  });

  it('pins an older exact session and restores its artifact link on Back', async () => {
    history.replaceState(
      {
        investigationLink:
          location.origin + '/console/artifacts?sessionId=session-1',
        preloopInAppDepth: 2,
      },
      '',
      '/console/flows/executions/run-1?tab=logs&sessionId=session-1'
    );
    api = mockApi({
      routes: [
        { path, body: { items: [] } },
        { path: path + '/session-1', body: { session: row } },
      ],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation executionId="run-1"></run-investigation>`
    );
    await waitUntil(() => !!panel.shadowRoot!.activeElement);
    expect(panel.shadowRoot!.activeElement?.textContent).to.contain(
      'Artifacts'
    );
    expect(history.state.preloopInAppDepth).to.equal(2);
    expect(location.search).to.contain('tab=logs');
  });

  it('keeps spend scoped to the expanded session', async () => {
    api = mockApi({
      routes: [
        {
          path: path + '/session-1',
          body: {
            session: row,
            usage_by_model: [
              {
                model_alias: 'Small model',
                request_count: 2,
                estimated_cost: 0.25,
              },
            ],
          },
        },
      ],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation .session=${row}></run-investigation>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('summary'));
    expect(api.callsTo(path + '/session-1')).to.be.empty;
    root.querySelector('summary')!.click();
    await waitUntil(() => root.textContent!.includes('Small model'));
    expect(api.callsTo(path + '/session-1')).to.have.length(1);
  });

  it('denies session reads without permission', async () => {
    api = mockApi({ profile: { permissions: ['view_flows'] } });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation executionId="run-1"></run-investigation>`
    );
    await waitUntil(() => api.calls.length > 0);
    await panel.updateComplete;
    expect(api.callsTo(path)).to.be.empty;
    expect(panel.shadowRoot!.querySelector('a')).to.be.null;
  });

  it('uses only permitted destinations for the selected session', async () => {
    api = mockApi({
      profile: { permissions: ['view_runtime_sessions', 'view_flows'] },
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation .session=${row}></run-investigation>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('a'));
    expect(root.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/flows/executions/run-1?sessionId=session-1'
    );
    expect(root.textContent).not.to.contain('Spend');
    expect(root.querySelector('a[href*="agents"]')).to.be.null;
    expect(api.callsTo(path)).to.be.empty;
  });
});
