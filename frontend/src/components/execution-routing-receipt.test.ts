import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import './execution-routing-receipt';
import type { ExecutionRoutingReceipt } from './execution-routing-receipt';

describe('Execution routing receipt', () => {
  const page = (execution_id: string, last = false) =>
    new Response(
      JSON.stringify({
        execution_id,
        total: 21,
        errors: 0,
        session_summaries: 1,
        client_retries: 1,
        upstream_retries: 2,
        next_skip: last ? null : 20,
        requests: [
          {
            purpose: last ? 'session_summary' : 'gateway',
            timestamp: '2026-01-02T03:04:05Z',
            requested_model: 'example/model',
            model: 'model',
            upstream_provider: last ? null : 'Example Cloud',
            upstream_request_id: execution_id + '-request',
            status_code: 200,
            strict: last ? null : true,
            managed: false,
            preferences: last
              ? null
              : {
                  allow_fallbacks: false,
                  zdr: true,
                  only: ['example-provider'],
                  data_collection: 'deny',
                },
            upstream_retries: last ? null : 2,
          },
        ],
      }),
      { headers: { 'Content-Type': 'application/json' } }
    );

  beforeEach(() => localStorage.setItem('accessToken', 'test-access-token'));
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
  });

  it('only loads when expanded and separates policy, provider and retry evidence', async () => {
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(page('one'));
    fetch.onSecondCall().resolves(page('one', true));
    const element = await fixture<ExecutionRoutingReceipt>(
      html`<execution-routing-receipt
        executionId="one"
      ></execution-routing-receipt>`
    );
    const root = element.shadowRoot!;
    expect(fetch.called).to.equal(false);
    root.querySelector('summary')!.click();
    await waitUntil(() => !!root.querySelector('li'));
    expect(root.textContent)
      .to.include('Example Cloud')
      .and.include('Disabled')
      .and.include('one-request');
    expect(root.textContent)
      .to.include('Allowed providers')
      .and.include('example-provider')
      .and.include('deny');
    expect(root.textContent).to.include('2 recorded upstream retries');
    expect(root.textContent).to.include('cannot confirm a fallback');
    root.querySelector<HTMLButtonElement>('footer button:last-child')!.click();
    await waitUntil(() => root.textContent!.includes('session summary'));
    expect(String(fetch.secondCall.args[0])).to.include(
      '/one/routing-receipt?skip=20&limit=20'
    );
    expect(root.textContent)
      .to.include('Not recorded')
      .and.not.include('Example Cloud');
  });

  it('withdraws an open disclosure on access loss, even with a pending read', async () => {
    let finish!: (response: Response) => void;
    const fetch = sinon
      .stub(window, 'fetch')
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const el = await fixture<ExecutionRoutingReceipt>(
      html`<execution-routing-receipt
        executionId="one"
      ></execution-routing-receipt>`
    );
    el.shadowRoot!.querySelector('summary')!.click();
    await waitUntil(() => fetch.called);
    window.dispatchEvent(new Event('auth-change'));
    finish(page('one'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(el.shadowRoot!.querySelector('details')).to.be.null;
    expect(el['receipt']).to.be.undefined;
    expect(fetch.firstCall.args[1]?.signal?.aborted).to.equal(true);
  });

  it('aborts page two when access to the same execution is lost', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'm',
      account: 'a',
      scope: 'account',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: ['view_flows'], cache });
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(page('one'));
    let finish!: (response: Response) => void;
    fetch
      .onSecondCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const el = await fixture<ExecutionRoutingReceipt>(
      html`<execution-routing-receipt
        executionId="one"
      ></execution-routing-receipt>`
    );
    const root = el.shadowRoot!;
    root.querySelector('summary')!.click();
    await waitUntil(() => !!root.querySelector('li'));
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    root.querySelector<HTMLButtonElement>('footer button:last-child')!.click();
    await waitUntil(() => fetch.calledTwice);
    cache.dispose();
    finish(page('one', true));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(fetch.secondCall.args[1]?.signal?.aborted).to.equal(true);
    expect(root.querySelector('details')).to.be.null;
    expect(el['receipt']).to.be.undefined;
  });

  it('discards a late response from a previous execution', async () => {
    const fetch = sinon.stub(window, 'fetch');
    let complete!: (response: Response) => void;
    fetch.onFirstCall().returns(
      new Promise<Response>((resolve) => {
        complete = resolve;
      })
    );
    fetch.onSecondCall().resolves(page('two'));
    const element = await fixture<ExecutionRoutingReceipt>(
      html`<execution-routing-receipt
        executionId="one"
      ></execution-routing-receipt>`
    );
    const root = element.shadowRoot!;
    root.querySelector('summary')!.click();
    await waitUntil(() => fetch.calledOnce);
    element.executionId = 'two';
    await waitUntil(() => root.textContent!.includes('two-request'));
    complete(page('one'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    await element.updateComplete;
    expect(root.textContent)
      .to.include('two-request')
      .and.not.include('one-request');
  });

  it('discards the previous read when the same run reconnects', async () => {
    const fetch = sinon.stub(window, 'fetch');
    let complete!: (response: Response) => void;
    fetch
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (complete = resolve)));
    fetch.onSecondCall().resolves(page('one', true));
    const element = await fixture<ExecutionRoutingReceipt>(
      html`<execution-routing-receipt
        executionId="one"
      ></execution-routing-receipt>`
    );
    const root = element.shadowRoot!;
    root.querySelector('summary')!.click();
    await waitUntil(() => fetch.calledOnce);
    const parent = element.parentElement!;
    element.remove();
    parent.append(element);
    await waitUntil(() => root.textContent!.includes('one-request'));
    complete(page('one'));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(root.textContent).not.to.include('Example Cloud');
  });
});
