import { expect, fixture, html, waitUntil, nextFrame } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { Router } from '../../router';
import type { CodeFlowView } from './code-flow-view';
import './code-executions-view';
import type { CodeExecutionsView } from './code-executions-view';

const id = '11111111-2222-4333-8444-555555555555';
const executionId = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
const source = 'async (tools, inputs) => tools.call("report", inputs)';
const flowPath = '/api/v1/mcp/code-flows/' + id;
const flow = {
  flow_id: id,
  name: 'Weekly report',
  revision: 4,
  version: 2,
  latest_version: 2,
  is_enabled: false,
  owner_id: 'owner-1',
  digest: 'b'.repeat(64),
  source,
  source_digest: 'a'.repeat(64),
  inputs: { days: 7 },
  schedule_config: null,
  mode: 'read',
  limits: { calls: 10 },
  tools: { report: 'get_report' },
  effects: { report: 'read' },
  servers: { report: 'server-id' },
  schemas: { report: 'd'.repeat(64) },
};

const button = (root: ShadowRoot, text: string) =>
  Array.from(root.querySelectorAll('sl-button')).find((el) =>
    el.textContent?.includes(text)
  );

function permissions(...permissions: string[]) {
  setConsoleSession({
    enabled: true,
    permissions,
    cache: new ConsoleReadCache({
      account: 'account',
      person: 'owner',
      effectivePerson: 'owner',
      scope: 'account',
      accessRevision: permissions.join(','),
    }),
  });
}

async function open(search = '') {
  const el = await fixture<CodeFlowView>(
    html`<code-flow-view style="width:320px"></code-flow-view>`
  );
  el.onAfterEnter({
    params: { id },
    searchParams: new URLSearchParams(search),
  });
  await waitUntil(
    () => el.shadowRoot!.querySelector('h1')?.textContent === flow.name
  );
  return el;
}

describe('Code Mode flow review', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test'));
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('keeps the page title when a saved flow is unavailable', async () => {
    permissions('view_flows');
    const el = await fixture<CodeFlowView>(
      html`<code-flow-view></code-flow-view>`
    );
    el.onAfterEnter({ params: { id: 'csp-sweep' } });
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('h1')?.textContent).to.equal(
      'Code Mode flow'
    );
    expect(el.shadowRoot!.querySelector('[role=alert]')).to.exist;
  });

  it('opens Edit links with the stored inputs and schedule for editors', async () => {
    permissions('view_flows', 'edit_flows');
    const schedule = { type: 'daily', at: '09:00', timezone: 'UTC' };
    const mock = sinon.stub(window, 'fetch');
    mock
      .onFirstCall()
      .resolves(Response.json({ ...flow, schedule_config: schedule }));
    mock.onSecondCall().resolves(Response.json(flow));
    const el = await open('?edit=true');
    const root = el.shadowRoot!;
    expect(root.activeElement).to.equal(root.querySelector('textarea'));
    expect(JSON.parse(root.querySelector('textarea')!.value)).to.deep.equal(
      flow.inputs
    );
    expect(root.querySelector('schedule-config-editor')).to.have.deep.property(
      'value',
      schedule
    );
    expect(button(root, 'Save disabled')).to.exist;
    button(root, 'Cancel')!.click();
    await el.updateComplete;
    expect(button(root, 'Activate')).not.to.exist;
    el.onAfterEnter({ params: { id }, search: '?edit=false' });
    await waitUntil(() => !!button(root, 'Edit inputs'));
    expect(root.querySelector('textarea')).not.to.exist;
    expect(button(root, 'Activate')).not.to.exist;
  });

  it('keeps read-only comparisons for a viewer and rejects the Edit query', async () => {
    permissions('view_flows');
    const mock = sinon.stub(window, 'fetch');
    mock.onFirstCall().resolves(Response.json({ ...flow, is_enabled: true }));
    mock
      .onSecondCall()
      .resolves(Response.json({ ...flow, version: 1, is_enabled: true }));
    const el = await open('?edit=true');
    const root = el.shadowRoot!;
    expect(button(root, 'Edit inputs')).not.to.exist;
    expect(button(root, 'Save disabled')).not.to.exist;
    expect(button(root, 'Disable flow')).not.to.exist;
    expect(button(root, 'Run now')).not.to.exist;
    button(root, 'Compare')!.click();
    await waitUntil(() => !!button(root, 'Close comparison'));
    expect(button(root, 'Restore version')).not.to.exist;
    expect(root.textContent).not.to.include('Restoring version');
    expect(root.querySelectorAll('.comparison section')).to.have.length(2);
  });

  it('requires both editing and execution grants to activate, even after a role change', async () => {
    const mock = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json(flow));
    permissions('view_flows', 'execute_flows');
    const viewer = await open();
    expect(button(viewer.shadowRoot!, 'Activate')).not.to.exist;
    permissions('view_flows', 'edit_flows', 'execute_flows');
    const editor = await open();
    const root = editor.shadowRoot!;
    root.querySelector<HTMLInputElement>('input[type=checkbox]')!.click();
    await editor.updateComplete;
    const activate = button(root, 'Activate')!;
    expect(activate.disabled).to.be.false;
    permissions('view_flows', 'edit_flows');
    activate.click();
    await editor.updateComplete;
    expect(mock.callCount).to.equal(2);
    expect(button(root, 'Activate')).not.to.exist;
    expect(button(root, 'Edit inputs')).to.exist;
  });

  it('hides promotion without create permission even for an eligible execution', async () => {
    permissions('view_flows', 'edit_flows', 'execute_flows');
    const mock = sinon.stub(window, 'fetch').resolves(
      Response.json({
        execution_id: executionId,
        started_at: '2026-01-01T10:00:00Z',
        finished_at: '2026-01-01T10:00:01Z',
        state: 'completed',
        mode: 'read',
        usage: { calls: 1 },
        limits: { calls: 10 },
        source_digest: flow.source_digest,
        children: [
          {
            sequence: 1,
            started_at: '2026-01-01T10:00:00Z',
            state: 'completed',
            tool_name: 'get_report',
            tool_id: 'report',
            schema_digest: flow.schemas.report,
            policy: 'allowed',
          },
        ],
      })
    );
    const run = await fixture<CodeExecutionsView>(
      html`<code-executions-view></code-executions-view>`
    );
    run.onAfterEnter({ params: { id: executionId } });
    await waitUntil(() => !!run.shadowRoot!.querySelector('li'));
    expect(run.shadowRoot!.querySelector('code-flow-view')).not.to.exist;
    expect(mock.calledOnce).to.be.true;
  });

  it('requires matching source for a completed run and saves only selected draft settings', async () => {
    const hash = await crypto.subtle.digest(
      'SHA-256',
      new TextEncoder().encode(source)
    );
    const source_digest = Array.from(new Uint8Array(hash), (n) =>
      n.toString(16).padStart(2, '0')
    ).join('');
    const mock = sinon.stub(window, 'fetch');
    mock.onFirstCall().resolves(
      Response.json({
        execution_id: executionId,
        started_at: '2026-01-01T10:00:00Z',
        finished_at: '2026-01-01T10:00:01Z',
        state: 'completed',
        mode: 'read',
        usage: { calls: 1 },
        limits: { calls: 10 },
        source_digest,
        children: [
          {
            sequence: 1,
            started_at: '2026-01-01T10:00:00Z',
            state: 'completed',
            tool_id: 'report',
            tool_name: 'get_report',
            schema_digest: 'd'.repeat(64),
            policy: 'allowed',
            audit_id: 'old-record',
          },
        ],
      })
    );
    mock.onSecondCall().resolves(Response.json({ enabled: true, flows: true }));
    mock.onThirdCall().resolves(Response.json({ ...flow, source_digest }));
    const run = await fixture<CodeExecutionsView>(
      html`<code-executions-view></code-executions-view>`
    );
    run.onAfterEnter({ params: { id: executionId } });
    await waitUntil(
      () =>
        !!run
          .shadowRoot!.querySelector('code-flow-view')
          ?.shadowRoot?.querySelector('sl-button')
    );
    const root = run.shadowRoot!.querySelector('code-flow-view')!.shadowRoot!;
    button(root, 'Save as flow')!.click();
    await nextFrame();
    const text = root.querySelector<HTMLTextAreaElement>('[name=source]')!;
    text.value = 'different';
    root.querySelector<HTMLInputElement>('[name=name]')!.value = flow.name;
    root.querySelector<HTMLTextAreaElement>('[name=inputs]')!.value =
      '{"days":7}';
    button(root, 'Save disabled')!.click();
    await waitUntil(() => root.textContent!.includes('does not match'));
    expect(mock.callCount).to.equal(2);
    text.value = source;
    button(root, 'Save disabled')!.click();
    await waitUntil(() => !!root.querySelector('a'));
    expect(mock.thirdCall.args[0]).to.equal(
      '/api/v1/mcp/code-flows/from/' + executionId
    );
    expect(JSON.parse(String(mock.thirdCall.args[1]?.body))).to.deep.equal({
      name: flow.name,
      source,
      inputs: { days: 7 },
      schedule_config: null,
    });
    expect(root.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/code-flows/' + id
    );
    expect(root.querySelector('textarea')).not.to.exist;
    expect(
      JSON.stringify(localStorage) + JSON.stringify(sessionStorage)
    ).not.to.include(source);
  });

  it('keeps saving hidden when account availability excludes flows', async () => {
    const mock = sinon
      .stub(window, 'fetch')
      .resolves(Response.json({ enabled: true, flows: false }));
    const el = await fixture<CodeFlowView>(
      html`<code-flow-view .executionId=${executionId}></code-flow-view>`
    );
    await nextFrame();
    expect(mock.firstCall.args[0]).to.equal(
      '/api/v1/mcp/executions/availability'
    );
    expect(el.shadowRoot!.querySelector('sl-button')).not.to.exist;
  });

  it('requires explicit keyboard review for activation, and disables against the returned revision', async () => {
    const mock = sinon.stub(window, 'fetch');
    mock.onFirstCall().resolves(Response.json(flow));
    mock
      .onSecondCall()
      .resolves(Response.json({ ...flow, is_enabled: true, revision: 5 }));
    mock.onThirdCall().resolves(Response.json({ ...flow, revision: 6 }));
    const el = await open();
    const root = el.shadowRoot!;
    expect(root.textContent).to.include('get_report');
    expect(root.textContent).to.include('owner-1');
    expect(root.textContent).to.include(source);
    expect(button(root, 'Activate')!.disabled).to.be.true;
    root.querySelector('input[type=checkbox]')!.focus();
    await sendKeys({ press: 'Space' });
    await el.updateComplete;
    button(root, 'Activate')!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => !!button(root, 'Disable flow'));
    expect(mock.secondCall.args[0]).to.equal(flowPath + '/activate');
    expect(JSON.parse(String(mock.secondCall.args[1]?.body))).to.deep.equal({
      digest: flow.digest,
      revision: 4,
    });
    button(root, 'Disable flow')!.click();
    await waitUntil(() => !!button(root, 'Activate'));
    expect(button(root, 'Activate')!.disabled).to.be.true;
    expect(mock.thirdCall.args[0]).to.equal(flowPath + '/disable');
    expect(JSON.parse(String(mock.thirdCall.args[1]?.body))).to.deep.equal({
      revision: 5,
    });
  });

  it('starts only the reviewed manual revision, without trigger data', async () => {
    const mock = sinon.stub(window, 'fetch');
    const go = sinon.stub(Router, 'go').returns(true);
    mock
      .onFirstCall()
      .resolves(
        Response.json({ ...flow, is_enabled: true, mode: 'interactive' })
      );
    mock.onSecondCall().resolves(Response.json({ id: executionId }));
    const el = await open();
    const root = el.shadowRoot!;
    expect(root.textContent).to.match(/60\s+seconds/);
    expect(root.textContent).to.include('100-second');
    button(root, 'Run now')!.click();
    await waitUntil(() => go.calledOnce);
    const [url, options] = mock.secondCall.args;
    expect(url).to.equal('/api/v1/flows/' + id + '/trigger');
    expect(options?.method).to.equal('POST');
    expect(options?.body).to.be.undefined;
    expect(new Headers(options?.headers).get('If-Match')).to.equal('"4"');
    expect(go.firstCall.args[0]).to.include(executionId);
  });

  it('links a Code Mode row to version management and a run to its approval timeline', async () => {
    await import('./flows-view');
    const { FlowExecutionView } = await import('./flow-execution-view');
    const row = {
      id,
      name: flow.name,
      agent_type: 'mcp_code',
      is_enabled: false,
      trigger_event_source: 'manual',
    };
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      return Response.json(
        url.includes('/flows') &&
          !url.includes('/executions') &&
          !url.includes('/presets')
          ? [row]
          : []
      );
    });
    const list = await fixture(html`<flows-view></flows-view>`);
    await waitUntil(
      () =>
        !!list.shadowRoot!.querySelector(
          'a[href="/console/code-flows/' + id + '"]'
        )
    );
    const view = new FlowExecutionView();
    const execution = {
      id: executionId,
      flow_id: id,
      status: 'RUNNING',
      start_time: '2026-01-01T10:00:00Z',
      trigger_event_details: { _code_flow_revision: 4 },
    };
    const links = await fixture(
      html`<div>
        ${view['codeTimeline'](execution)}${view['codeTimeline']({ ...execution, trigger_event_details: {} })}
      </div>`
    );
    expect(links.querySelectorAll('sl-button')).to.have.length(1);
    expect(links.querySelector('sl-button')!.getAttribute('href')).to.equal(
      '/console/code-executions/' + executionId
    );
  });

  it('keeps scheduled starts automatic and drops private data when the login changes', async () => {
    sinon.stub(window, 'fetch').resolves(
      Response.json({
        ...flow,
        is_enabled: true,
        schedule_config: { type: 'daily', at: '09:00', timezone: 'UTC' },
      })
    );
    const el = await open();
    const root = el.shadowRoot!;
    expect(button(root, 'Run now')).not.to.exist;
    window.dispatchEvent(new Event('auth-change'));
    await el.updateComplete;
    expect(root.textContent).not.to.include(source);
  });

  it('compares versions and restores historical settings as a fresh disabled draft', async () => {
    const mock = sinon.stub(window, 'fetch');
    const historical = {
      ...flow,
      inputs: { days: 1 },
      version: 1,
      schedule_config: { type: 'daily', at: '09:00', timezone: 'UTC' },
    };
    mock.onFirstCall().resolves(Response.json(flow));
    mock.onSecondCall().resolves(Response.json(historical));
    mock.onThirdCall().resolves(
      Response.json({
        ...historical,
        version: 3,
        latest_version: 3,
        revision: 5,
      })
    );
    const el = await open();
    const root = el.shadowRoot!;
    button(root, 'Compare')!.click();
    await waitUntil(() => !!button(root, 'Restore version'));
    expect(mock.secondCall.args[0]).to.equal(flowPath + '?version=1');
    expect(root.querySelectorAll('.comparison section')).to.have.length(2);
    expect(el.scrollWidth).to.be.at.most(el.clientWidth);
    expect(button(root, 'Activate')).not.to.exist;
    button(root, 'Restore version')!.click();
    await waitUntil(() => !!button(root, 'Activate version 3'));
    expect(mock.thirdCall.args[0]).to.equal(flowPath + '/draft');
    expect(JSON.parse(String(mock.thirdCall.args[1]?.body))).to.deep.equal({
      revision: 4,
      version: 1,
      inputs: { days: 1 },
      schedule_config: historical.schedule_config,
    });
    expect(button(root, 'Activate')!.disabled).to.be.true;
  });

  it('rejects nested inputs and removes stale review after a failed edit', async () => {
    const mock = sinon.stub(window, 'fetch');
    mock.onFirstCall().resolves(Response.json(flow));
    mock
      .onSecondCall()
      .resolves(new Response('private conflict', { status: 409 }));
    const el = await open();
    const root = el.shadowRoot!;
    button(root, 'Edit inputs')!.click();
    await el.updateComplete;
    const inputs = root.querySelector('textarea')!;
    inputs.value = '{"nested":[1]}';
    button(root, 'Save disabled')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(mock.calledOnce).to.be.true;
    inputs.value = '{"days":3}';
    button(root, 'Save disabled')!.click();
    await waitUntil(() => !!button(root, 'Reload flow'));
    expect(JSON.parse(String(mock.secondCall.args[1]?.body))).to.deep.equal({
      revision: 4,
      version: 2,
      inputs: { days: 3 },
      schedule_config: null,
    });
    expect(root.textContent).not.to.include(source);
    expect(root.textContent).not.to.include('private conflict');
  });
});
