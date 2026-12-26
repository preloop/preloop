import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { Router } from '../../router';
import type { CodeExecutionsView } from './code-executions-view';
import './code-executions-view';

const id = '11111111-2222-4333-8444-555555555555';
const path = '/api/v1/mcp/executions/' + id;
const started_at = '2026-01-01T10:00:00Z';
const run = {
  execution_id: id,
  state: 'running',
  started_at,
  cancel_requested: false,
  source_digest: 'a'.repeat(64),
  limits: { calls: 10 },
  usage: { calls: 2 },
  children: [
    {
      sequence: 1,
      started_at,
      tool_name: 'lookup_' + 'a'.repeat(100),
      policy: 'allowed',
      state: 'completed',
      latency_ms: 12,
      cost: 0,
      audit_id: 'event-1',
    },
    {
      sequence: 2,
      started_at,
      tool_name: 'search',
      policy: 'pending',
      state: 'dispatched',
      latency_ms: null,
      cost: null,
      approval_id: 'approval-2',
    },
  ],
};

describe('Code Mode execution timeline', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  async function view() {
    return fixture<CodeExecutionsView>(
      html`<code-executions-view style="width: 320px"></code-executions-view>`
    );
  }

  it('looks up an execution by keyboard and cancels without rewriting dispatched calls', async () => {
    const navigate = sinon.stub(Router, 'go').returns(true);
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if (String(url) === path && init?.method === 'GET')
        return Response.json(run);
      if (String(url) === path + '/cancel' && init?.method === 'POST')
        return Response.json({ ...run, cancel_requested: true });
      throw new Error('Unexpected request');
    });
    const el = await view();
    const root = el.shadowRoot!;
    const input = root.querySelector('input')!;
    input.focus();
    input.value = id;
    await sendKeys({ press: 'Enter' });
    expect(navigate.calledWith('/console/code-executions/' + id)).to.be.true;
    el.onAfterEnter({ params: { id } });
    await waitUntil(() => !!root.querySelector('li'));
    expect(root.querySelectorAll('li')).to.have.length(2);
    expect(root.querySelector('a[href="/console/audit?event=event-1"]')).to
      .exist;
    expect(root.querySelector('a[href="/console/approvals/approval-2"]')).to
      .exist;
    root.querySelector('details')!.open = true;
    expect(el.scrollWidth).to.be.at.most(el.clientWidth);
    const cancel = root.querySelector('sl-button[variant=danger]')!;
    cancel.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => root.textContent!.includes('Cancellation requested'));
    expect(fetch.callCount).to.equal(2);
    expect(root.textContent).to.include(
      'Already dispatched calls may still complete'
    );
    expect(root.textContent).to.include('dispatched');
    expect(cancel.isConnected).to.be.false;
  });

  it('removes cancellation for the old run when the lookup ID changes', async () => {
    const fetch = sinon.stub(window, 'fetch').resolves(Response.json(run));
    const el = await view();
    const root = el.shadowRoot!;
    el.onAfterEnter({ params: { id } });
    await waitUntil(() => !!root.querySelector('sl-button[variant=danger]'));
    const input = root.querySelector('input')!;
    input.value = 'incomplete';
    input.dispatchEvent(new Event('input'));
    await el.updateComplete;
    expect(root.querySelector('sl-button[variant=danger]')).not.to.exist;
    expect(root.querySelector('li')).not.to.exist;
    input.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(fetch.calledOnce).to.be.true;
  });

  it('discards late results after navigation and keeps refusal details private', async () => {
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().returns(pending);
    fetch
      .onSecondCall()
      .resolves(new Response('private refusal', { status: 404 }));
    const el = await view();
    const root = el.shadowRoot!;
    el.onAfterEnter({ params: { id } });
    await waitUntil(() => fetch.calledOnce);
    el.onAfterEnter({ params: { id: id.replace('1', '2') } });
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    finish(Response.json(run));
    await pending;
    await el.updateComplete;
    expect(root.textContent).not.to.include('private refusal');
    expect(root.querySelector('li')).not.to.exist;
  });

  it('shows redacted failures and no cancel control for a partial run', async () => {
    sinon.stub(window, 'fetch').resolves(
      Response.json({
        ...run,
        state: 'partial',
        error: 'timeout',
        children: [
          run.children[0],
          {
            ...run.children[1],
            state: 'denied',
            policy: 'denied',
            error: 'denied',
          },
        ],
      })
    );
    const el = await view();
    el.onAfterEnter({ params: { id } });
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('li'));
    expect(root.textContent).to.include('partial');
    expect(root.textContent).to.include('timeout');
    expect(root.querySelector('li:last-child')!.textContent).to.include(
      'denied'
    );
    expect(root.querySelector('sl-button[variant=danger]')).not.to.exist;
  });
});
