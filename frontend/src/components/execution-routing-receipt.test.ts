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

describe('Routing receipt display', () => {
  afterEach(() => setConsoleSession(null));

  const route = {
    purpose: 'gateway',
    timestamp: '2026-01-02T03:04:05Z',
    model_alias: null,
    requested_model: null,
    model: null,
    provider: null,
    upstream_provider: null,
    upstream_request_id: 'upstream-1',
    status_code: 503,
    is_retry: false,
    gateway_attempt: 1,
    upstream_retries: 0,
    endpoint_host: null,
    managed: null,
    credential_reference: null,
    strict: true,
    preferences: null,
  };
  const page = {
    execution_id: 'run',
    total: 1,
    errors: 1,
    session_summaries: 0,
    client_retries: 0,
    upstream_retries: 0,
    next_skip: null,
  };
  const value = (root: ShadowRoot, label: string) =>
    Array.from(root.querySelectorAll('dt'))
      .find((term) => term.textContent === label)
      ?.nextElementSibling?.textContent?.trim();

  it('reports only a recorded storage boolean on each prepared request', async () => {
    const el = await fixture<ExecutionRoutingReceipt>(
      html`<execution-routing-receipt></execution-routing-receipt>`
    );
    el['receipt'] = {
      ...page,
      total: 7,
      requests: [
        { ...route, store: false, transport_attempts: 0 },
        { ...route, store: true, strict: false },
        { ...route, store: null },
        route,
        ...['false', 1, { store: true }].map((store) => ({
          ...route,
          store: store as unknown as boolean,
        })),
      ],
    };
    await el.updateComplete;
    const root = el.shadowRoot!;
    const values = Array.from(root.querySelectorAll('dt'))
      .filter((term) => term.textContent === 'Response storage requested')
      .map((term) => term.nextElementSibling?.textContent?.trim());
    expect(values).to.deep.equal([
      'Off',
      'On',
      ...Array(5).fill('Not recorded'),
    ]);
    expect(value(root, 'Transport attempts')).to.equal('0');
    expect(root.textContent!.replace(/\s+/g, ' ')).to.include(
      'does not confirm provider receipt or retention'
    );
  });

  for (const frame of ['Classic', 'New']) {
    it(`separates strict dispatch counts from retries and receipt in ${frame}`, async () => {
      if (frame === 'New') {
        setConsoleSession({
          enabled: true,
          permissions: ['view_flows'],
          cache: new ConsoleReadCache({
            person: 'member',
            effectivePerson: 'member',
            account: 'account',
            scope: 'account',
            accessRevision: '1',
          }),
        });
      }
      const el = await fixture<ExecutionRoutingReceipt>(
        html`<execution-routing-receipt></execution-routing-receipt>`
      );
      const root = el.shadowRoot!;
      const gatewayId = '0123456789abcdef'.repeat(2);
      for (const count of [undefined, null, 0, 2]) {
        el['receipt'] = {
          ...page,
          requests: [
            {
              ...route,
              gateway_request_id: gatewayId,
              transport_attempts: count,
            },
          ],
        };
        await el.updateComplete;
        expect(value(root, 'Gateway attempt')).to.equal('1');
        expect(value(root, 'Upstream retries')).to.equal('0');
        expect(value(root, 'Transport attempts')).to.equal(
          count == null ? 'Not recorded' : String(count)
        );
        expect(value(root, 'Gateway request ID')).to.equal(gatewayId);
        expect(value(root, 'Upstream request ID')).to.equal('upstream-1');
        expect(root.textContent).to.match(
          /dispatch does not confirm provider receipt/i
        );
      }
    });
  }

  it('keeps old and invalid fields unknown without leaking raw metadata', async () => {
    const el = await fixture<ExecutionRoutingReceipt>(
      html`<execution-routing-receipt></execution-routing-receipt>`
    );
    const root = el.shadowRoot!;
    const legacy = { ...route, gateway_attempt: null, upstream_retries: null };
    for (const count of [-1, 0.5, 1_000_000_000]) {
      el['receipt'] = {
        ...page,
        requests: [
          {
            ...legacy,
            gateway_request_id: 'invalid-reference',
            transport_attempts: count,
          },
        ],
      };
      await el.updateComplete;
      expect(root.textContent).not.to.include('invalid-reference');
      expect(value(root, 'Transport attempts')).to.equal('Not recorded');
      expect(value(root, 'Gateway attempt')).to.equal('Not recorded');
      expect(value(root, 'Upstream retries')).to.equal('Not recorded');
    }
    el['receipt'] = { ...page, requests: [{ ...legacy, strict: null }] };
    await el.updateComplete;
    expect(value(root, 'Response storage requested')).to.equal('Not recorded');
    expect(value(root, 'Upstream request ID')).to.equal('upstream-1');
    expect(value(root, 'Transport attempts')).to.be.undefined;
    const id = 'a'.repeat(32);
    el['receipt'] = {
      ...page,
      requests: [
        {
          ...route,
          strict: false,
          gateway_request_id: id,
          transport_attempts: 2,
        },
      ],
    };
    await el.updateComplete;
    expect(value(root, 'Gateway request ID')).to.equal(id);
    expect(value(root, 'Transport attempts')).to.be.undefined;
  });
});
