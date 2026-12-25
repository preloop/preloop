import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { invalidateUserProfileCache } from '../api';
import {
  mockApi,
  type MockApi,
  type RecordedCall,
} from '../test-helpers/capability-api';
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

  it('keeps legacy and multi-run sessions and opens only the requested outcome', async () => {
    api = mockApi({
      routes: [
        {
          path,
          body: {
            items: [
              {
                ...row,
                flow_execution_id: null,
                session_source_type: 'flow_execution',
                session_source_id: 'run-1',
              },
              { ...row, id: 'session-2', flow_execution_id: 'another' },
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
    expect(
      new URLSearchParams(second.querySelector('a')?.search).get('sessionId')
    ).to.equal('session-2');
    expect(second.querySelector('a')?.search).to.include('runId=run-1');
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
        {
          path,
          method: 'POST',
          body: {
            items: [
              { ...row, id: 'session-10' },
              { ...row, flow_execution_id: null },
            ],
          },
        },
      ],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation executionId="run-1"></run-investigation>`
    );
    await waitUntil(() => !!panel.shadowRoot!.activeElement);
    expect(panel.shadowRoot!.activeElement?.textContent).to.contain(
      'Artifacts'
    );
    const scoped = api.callsTo(path, 'POST')[0];
    expect(scoped.search).to.include('flow_execution_id=run-1');
    expect(scoped.body).to.deep.equal({ query: 'session-1' });
    expect(history.state.preloopInAppDepth).to.equal(2);
    expect(location.search).to.contain('tab=logs');
  });

  it('retains the originating run of a shared session only after a scoped match', async () => {
    history.replaceState(
      null,
      '',
      '/console/runtime-sessions?sessionId=session-1&runId=earlier'
    );
    api = mockApi({
      routes: [{ path, method: 'POST', body: { items: [row] } }],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation .session=${row}></run-investigation>`
    );
    await waitUntil(
      () =>
        panel.shadowRoot!.querySelector('a')?.pathname.endsWith('/earlier') ===
        true
    );
    expect(api.callsTo(path, 'POST')[0].search).to.include(
      'flow_execution_id=earlier'
    );
  });

  it('restores a run session page and moves between pages without losing the tab', async () => {
    history.replaceState(null, '', '/console/flows/executions/run-1?tab=logs');
    api = mockApi({
      routes: [
        {
          path,
          body: (call: RecordedCall) => {
            const offset = Number(
              new URLSearchParams(call.search).get('offset')
            );
            return {
              items: [{ ...row, id: 's-' + offset }],
              has_more: offset === 0,
            };
          },
        },
      ],
    });
    const render = () =>
      fixture<RunInvestigation>(
        html`<run-investigation executionId="run-1"></run-investigation>`
      );
    const first = await render();
    await waitUntil(
      () => !!first.shadowRoot!.querySelector('section > button')
    );
    first.shadowRoot!.querySelector('section > button')!.click();
    await waitUntil(
      () => !!first.shadowRoot!.querySelector('[data-session="s-10"]')
    );
    expect(location.search).to.include('sessionOffset=10');
    first.remove();
    const restored = await render();
    await waitUntil(
      () => !!restored.shadowRoot!.querySelector('[data-session="s-10"]')
    );
    restored.shadowRoot!.querySelector('section > button')!.click();
    await waitUntil(
      () => !!restored.shadowRoot!.querySelector('[data-session="s-0"]')
    );
    expect(location.search).to.equal('?tab=logs');
  });

  it('keeps spend scoped to the expanded session', async () => {
    api = mockApi({
      routes: [
        { path, body: { items: [{ ...row, supervision_state: null }] } },
        {
          path: path + '/session-1',
          body: {
            session: { ...row, flow_execution_id: 'other-run' },
            usage_by_model: [
              {
                model_alias: 'Small model',
                request_count: 2,
                estimated_cost: 0.25,
              },
              {
                model_alias: 'Unpriced',
                request_count: 1,
                estimated_cost: null,
              },
              { model_alias: 'Included', request_count: 1, estimated_cost: 0 },
            ],
          },
        },
      ],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation executionId="run-1"></run-investigation>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('summary'));
    expect(api.callsTo(path + '/session-1')).to.be.empty;
    root.querySelector('summary')!.click();
    await waitUntil(() => root.textContent!.includes('Small model'));
    const splits = [...root.querySelectorAll('li')];
    expect(splits[0].textContent).to.contain('$0.25');
    expect(splits[1].textContent).to.contain('Unknown');
    expect(splits[2].textContent).to.contain('$0.00');
    expect(api.callsTo(path + '/session-1')).to.have.length(1);
    panel.hideCost = true;
    await panel.updateComplete;
    expect(root.textContent).not.to.include('Small model');
    panel.hideCost = false;
    await panel.updateComplete;
    expect(panel['spend'].has(panel['rows'][0])).to.equal(false);
    expect(root.textContent).not.to.include('Small model');
  });

  it('says that a run used no model, without a Retry', async () => {
    api = mockApi({
      routes: [
        { path, body: { items: [{ ...row, total_requests: 0 }] } },
        { path: path + '/session-1', status: 500, body: {} },
      ],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation executionId="run-1"></run-investigation>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => root.textContent!.includes('No model use recorded'));
    expect(root.textContent).not.to.match(/unavailable|Retry|Unknown/);
  });

  it('says that spend is unavailable only after a failed read', async () => {
    let fail = true;
    api = mockApi({
      routes: [
        {
          path,
          body: {
            items: [{ ...row, supervision_state: null, total_requests: 2 }],
          },
        },
        {
          path: path + '/session-1',
          get status() {
            return fail ? 500 : 200;
          },
          body: {
            session: row,
            usage_by_model: [
              { model_alias: 'Small', request_count: 2, estimated_cost: 0.1 },
            ],
          },
        },
      ],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation executionId="run-1"></run-investigation>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('summary'));
    expect(root.textContent).not.to.include('unavailable');
    root.querySelector('summary')!.click();
    await waitUntil(
      () => root.textContent!.includes('unavailable'),
      'no word about the failed read',
      { timeout: 8000 }
    );
    fail = false;
    root.querySelector<HTMLButtonElement>('details button')!.click();
    await waitUntil(() => root.textContent!.includes('Small'));
  });

  it('drops the model split on a same-session cost refusal', async () => {
    api = mockApi({
      routes: [
        {
          path: path + '/session-1',
          body: {
            session: row,
            usage_by_model: [
              { model_alias: 'Small', request_count: 2, estimated_cost: 0.17 },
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
    root.querySelector('summary')!.click();
    await waitUntil(() => root.textContent!.includes('$0.17'));
    panel.session = { ...panel.session!, cost_withheld: true };
    await panel.updateComplete;
    expect(root.textContent).not.to.contain('$');
    expect(root.textContent).to.contain('Withheld');
    expect(root.querySelector('a[href*="artifacts"]')).to.exist;
    expect(api.callsTo(path + '/session-1')).to.have.length(1);
  });

  it('honors a detail veto even if the list still carries a price', async () => {
    api = mockApi({
      routes: [
        {
          path: path + '/session-1',
          body: {
            session: {
              ...row,
              estimated_cost: null,
              cost_withheld: true,
              cost_is_known: false,
            },
            usage_by_model: [{ request_count: 2, estimated_cost: 0.17 }],
          },
        },
      ],
    });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation .session=${row}></run-investigation>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('summary'));
    root.querySelector('summary')!.click();
    await waitUntil(() => api.callsTo(path + '/session-1').length > 0);
    await panel.updateComplete;
    expect(root.textContent).not.to.contain('$');
    expect(root.textContent).to.contain('Withheld');
  });

  it('honors a run-level cost refusal while keeping session links', async () => {
    api = mockApi({ routes: [{ path, body: { items: [row] } }] });
    const panel = await fixture<RunInvestigation>(
      html`<run-investigation
        executionId="run-1"
        .hideCost=${true}
      ></run-investigation>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('article a'));
    expect(root.textContent).not.to.contain('Spend');
    expect(root.textContent).not.to.contain('$0.25');
    expect(api.callsTo(path + '/session-1')).to.be.empty;
  });

  it('lists a linked session that is older than the first page', async () => {
    const before = location.href;
    history.replaceState(null, '', '?sessionId=older');
    try {
      api = mockApi({
        routes: [
          { path, body: { items: [row], has_more: false } },
          // The linked session is looked up by its id.
          { path, method: 'POST', body: { items: [{ ...row, id: 'older' }] } },
          { path: path + '/older', body: { ...row, id: 'older' } },
        ],
      });
      const host = await fixture(
        html`<div>
          <run-investigation executionId="run-1"></run-investigation>
        </div>`
      );
      const root = host.querySelector('run-investigation')!.shadowRoot!;
      await waitUntil(() => root.querySelectorAll('article').length === 2);
    } finally {
      history.replaceState(null, '', before);
    }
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
