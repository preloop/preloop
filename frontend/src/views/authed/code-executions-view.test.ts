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

const digest = 'b'.repeat(64);

function held(count: number, mode = 'plan') {
  const calls = Array.from({ length: count }, (_, i) => ({
    name: 'close_issue',
    id: 'tool-1',
    server: 'Issue tracker',
    server_id: 'server-1',
    effect: 'write',
    arguments: {
      target: 'ISSUE-' + (i + 1),
      state: 'closed',
      version: i,
      note: '[redacted]',
    },
    version_field: 'version',
  }));
  return {
    ...run,
    mode,
    state: 'awaiting_approval',
    approval: {
      digest,
      actor: 'Agent 1',
      calls,
      expires_at: new Date(Date.now() + 60_000).toISOString(),
      state: 'pending',
    },
    children: calls.map((preview, i) => ({
      sequence: i + 1,
      started_at,
      tool_name: preview.name,
      preview,
      state: 'planned',
      policy: 'pending',
      approval_id: digest,
      latency_ms: null,
      cost: null,
    })),
  };
}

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
  it('explains transfer policy decisions without rendering raw policy details', async () => {
    const reasons = [
      ['transfer_denied', 'A rule blocks'],
      ['transfer_unknown', 'no transfer rule'],
      ['route_unclassified', 'classification'],
      ['approval_required', 'requires approval'],
      ['policy_changed', 'changed during'],
      ['policy_invalid', 'configuration'],
      ['invalid_payload', 'measure this payload'],
      ['byte_budget', 'byte limit'],
      ['call_budget', 'call limit'],
      ['private unrecognized value', 'Review the call history'],
    ];
    const fetch = sinon.stub(window, 'fetch');
    const el = await view();
    const root = el.shadowRoot!;
    for (const [index, [reason, message]] of reasons.entries()) {
      fetch.onCall(index).resolves(
        Response.json({
          ...run,
          mode: 'read',
          state: 'partial',
          error: 'denied',
          usage: {
            calls: 2,
            policy_calls: 1,
            policy_bytes: 512,
            policy_approvals: 0,
          },
          policy_reason: reason,
        })
      );
      el.onAfterEnter({ params: { id } });
      await waitUntil(
        () =>
          root
            .querySelector('[aria-label="Transfer policy"]')
            ?.textContent?.includes(message) === true
      );
      expect(root.textContent).not.to.include(reason);
      expect(root.textContent).to.include('Calls counted · 1');
      expect(root.textContent).to.include('Bytes counted · 512');
      expect(root.textContent).to.include('Approved writes · 0');
      expect(root.querySelector('a[href="/console/audit?event=event-1"]')).to
        .exist;
      expect(el.scrollWidth).to.be.at.most(el.clientWidth);
    }
  });

  it('previews all 27 changes in order and submits only the reviewed digest once', async () => {
    const plan = held(27);
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(Response.json(plan));
    fetch.onSecondCall().resolves(
      Response.json({
        ...plan,
        state: 'completed',
        approval: { ...plan.approval, state: 'approved' },
        children: plan.children.map((item) => ({
          ...item,
          state: 'completed',
          audit_id: 'audit-' + item.sequence,
        })),
      })
    );
    const el = await view();
    const root = el.shadowRoot!;
    el.onAfterEnter({ params: { id } });
    await waitUntil(() => !!root.querySelector('.review'));
    const rows = root.querySelectorAll('ol[aria-label="Proposed changes"] li');
    expect(rows.length).to.equal(27);
    rows.forEach((row, i) => {
      expect(row.textContent).to.include('"ISSUE-' + (i + 1) + '"');
      expect(row.textContent).to.include('required version');
    });
    expect(root.textContent).to.include('27 ×');
    expect(root.textContent).to.include('Issue tracker');
    expect(root.textContent).to.include('Agent 1');
    expect(root.textContent).to.include('[redacted]');
    expect(root.querySelector('a[href^="/console/approvals/"]')).not.to.exist;
    expect(el.scrollWidth).to.be.at.most(el.clientWidth);
    expect(fetch.calledOnce).to.be.true;
    const approve = root.querySelector(
      '.review sl-button[variant=primary]'
    ) as HTMLElement;
    approve.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(
      () => root.querySelectorAll('a[href^="/console/audit"]').length === 27
    );
    expect(fetch.calledTwice).to.be.true;
    const [url, options] = fetch.secondCall.args;
    expect(String(url)).to.equal(path + '/decision');
    expect(options?.method).to.equal('POST');
    expect(JSON.parse(String(options?.body))).to.deep.equal({
      digest,
      approve: true,
    });
    expect(root.activeElement).to.equal(root.querySelector('[role=status]'));
    expect(root.querySelector('.review')).not.to.exist;
  });

  it('shows earlier effects, declines the next write, and blocks duplicate clicks', async () => {
    const interactive = held(1, 'interactive');
    const previous = {
      ...interactive.children[0],
      state: 'completed',
      approval_id: 'c'.repeat(64),
      audit_id: 'create-event',
      preview: { ...interactive.approval.calls[0], name: 'create_issue' },
    };
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(
      Response.json({
        ...interactive,
        children: [previous, { ...interactive.children[0], sequence: 2 }],
      })
    );
    fetch.onSecondCall().resolves(
      Response.json({
        ...interactive,
        children: [previous],
        state: 'partial',
        approval: { ...interactive.approval, state: 'denied' },
      })
    );
    const el = await view();
    const root = el.shadowRoot!;
    el.onAfterEnter({ params: { id } });
    await waitUntil(() => !!root.querySelector('.review'));
    const review = root.querySelector('.review')!;
    expect(review.textContent).to.include('Already completed');
    expect(review.textContent).to.include('create_issue');
    expect(review.textContent).to.include('close_issue');
    const deny = review.querySelector('sl-button')!;
    deny.click();
    deny.click();
    await waitUntil(() => !root.querySelector('.review'));
    expect(fetch.calledTwice).to.be.true;
    expect(JSON.parse(String(fetch.secondCall.args[1]?.body))).to.deep.equal({
      digest,
      approve: false,
    });
    expect(root.querySelector('a[href="/console/audit?event=create-event"]')).to
      .exist;
    expect(root.textContent).to.include('denied');
  });

  it('withdraws expired and empty plans without posting any decision', async () => {
    const stale = held(1);
    stale.approval.expires_at = started_at;
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(Response.json(stale));
    fetch
      .onSecondCall()
      .resolves(
        Response.json({ ...held(0), state: 'completed', approval: null })
      );
    const el = await view();
    const root = el.shadowRoot!;
    el.onAfterEnter({ params: { id } });
    await waitUntil(() => root.textContent!.includes('approval expired'));
    expect(root.querySelector('.review sl-button')).not.to.exist;
    el.onAfterEnter({ params: { id } });
    await waitUntil(() =>
      root.textContent!.includes('No changes in this plan')
    );
    expect(root.querySelector('.review')).not.to.exist;
    expect(fetch.getCalls().every((call) => call.args[1]?.method === 'GET')).to
      .be.true;
  });

  it('clears stale approval controls after a rejected decision without replaying it', async () => {
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(Response.json(held(1)));
    fetch
      .onSecondCall()
      .resolves(new Response('private conflict', { status: 409 }));
    const el = await view();
    const root = el.shadowRoot!;
    el.onAfterEnter({ params: { id } });
    await waitUntil(() => !!root.querySelector('.review'));
    root
      .querySelector('.review sl-button[variant=primary]')!
      .dispatchEvent(new MouseEvent('click'));
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(fetch.calledTwice).to.be.true;
    expect(root.querySelector('.review')).not.to.exist;
    expect(root.textContent).not.to.include('private conflict');
  });

  it('updates live interactive executions until the next concrete review and expires in place', async () => {
    const fetch = sinon.stub(window, 'fetch');
    fetch
      .onFirstCall()
      .resolves(Response.json({ ...run, mode: 'interactive' }));
    fetch.onSecondCall().resolves(Response.json(held(1, 'interactive')));
    const el = await view();
    const root = el.shadowRoot!;
    const clock = sinon.useFakeTimers({
      now: Date.now(),
      toFake: ['setTimeout', 'clearTimeout', 'Date'],
    });
    el.onAfterEnter({ params: { id } });
    await clock.tickAsync(3100);
    expect(root.querySelector('.review sl-button')).to.exist;
    await clock.tickAsync(61_000);
    expect(root.textContent).to.include('approval expired');
    expect(root.querySelector('.review sl-button')).not.to.exist;
    expect(fetch.calledTwice).to.be.true;
  });
});
