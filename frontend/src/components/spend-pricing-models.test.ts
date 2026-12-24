import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './spend-pricing-models';
import type { SpendPricingModels } from './spend-pricing-models';
import type { GatewayUsageByModel } from '../types';

function json(body: unknown, status = 200): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const gap = (alias: string, extra: object = {}) => ({
  id: `price:${alias}`,
  model_alias: alias,
  requests: 12,
  first_at: '2026-12-01T00:00:00+00:00',
  last_at: '2026-12-02T00:00:00+00:00',
  providers: ['example-provider'],
  cause: 'unknown_price',
  ai_model_id: null,
  model_name: null,
  current_alias: alias,
  fingerprint: 'f',
  editor: { available: false, ai_model_id: null },
  historical: { available: false, reason: 'use_editor' },
  dismissed: false,
  ...extra,
});

const usage = (alias: string, extra: object = {}) =>
  ({
    ai_model_id: null,
    model_alias: alias,
    provider_name: 'example-provider',
    request_count: 5,
    zero_priced_request_count: 5,
    token_usage: {},
    estimated_cost: 0,
    last_request_at: '2026-12-02T00:00:00Z',
    ...extra,
  }) as unknown as GatewayUsageByModel;

describe('spend-pricing-models', () => {
  let stub: sinon.SinonStub;
  let gaps: object[];
  let dismissals: object[];
  let failWrites: boolean;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    gaps = [gap('model-a'), gap('model-b', { cause: 'priced_since' })];
    dismissals = [];
    failWrites = false;
    stub = sinon.stub(window, 'fetch');
    stub.callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.includes('/console/price-gaps'))
        return json({ items: gaps, total: gaps.length, complete: true });
      if (url.includes('/attention/dismissals')) {
        if (method === 'GET') return json({ items: dismissals });
        if (failWrites) return json({ detail: 'no' }, 500);
        return method === 'DELETE' ? json(null, 204) : json({ id: 'd' });
      }
      return json({}, 200);
    });
  });
  afterEach(() => {
    stub.restore();
    localStorage.removeItem('accessToken');
  });

  const mount = async (extra: Partial<SpendPricingModels> = {}) => {
    const element = await fixture<SpendPricingModels>(html`
      <spend-pricing-models
        .usage=${[usage('zero-model')]}
        .periodStart=${'2026-11-20T00:00:00Z'}
        .periodEnd=${'2026-12-20T00:00:00Z'}
        .canSetPrice=${extra.canSetPrice ?? true}
        .canAccept=${extra.canAccept ?? true}
        .canApplyPast=${extra.canApplyPast ?? true}
        .openFirst=${extra.openFirst ?? false}
      ></spend-pricing-models>
    `);
    await waitUntil(() =>
      element.shadowRoot!.querySelector('#missing ~ ul li')
    );
    return element;
  };
  const row = (element: SpendPricingModels, key: string) =>
    element.shadowRoot!.querySelector<HTMLElement>(`li[data-key="${key}"]`)!;
  const writes = (method: string) =>
    stub
      .getCalls()
      .filter(
        (c) =>
          (c.args[1]?.method ?? 'GET') === method &&
          String(c.args[0]).includes('/attention/dismissals')
      );

  it('opens one price form at a time, on the row', async () => {
    const element = await mount();
    row(element, 'gap:model-a')
      .querySelector<HTMLElement>('[data-fix]')!
      .click();
    await element.updateComplete;
    const form = row(element, 'gap:model-a').querySelector('inbox-price-form')!;
    expect(form.subject.alias).to.equal('model-a');
    expect(form.subject.onlyUnpriced).to.equal(true);
    row(element, 'zero:zero-model')
      .querySelector<HTMLElement>('[data-fix]')!
      .click();
    await element.updateComplete;
    const forms = element.shadowRoot!.querySelectorAll('inbox-price-form');
    expect(forms.length).to.equal(1);
    expect(forms[0].subject.alias).to.equal('zero-model');
    expect(forms[0].subject.onlyUnpriced).to.equal(false);
  });

  it('opens the first missing price for a link that asked for it', async () => {
    const element = await mount({ openFirst: true });
    await waitUntil(() =>
      element.shadowRoot!.querySelector('inbox-price-form')
    );
    expect(
      row(element, 'gap:model-a').querySelector('inbox-price-form') !== null
    ).to.equal(true);
  });

  it('offers past usage, not another price, for a model priced since', async () => {
    const element = await mount();
    const priced = row(element, 'gap:model-b');
    expect(priced.querySelector('[data-fix]') === null).to.equal(true);
    let since = '';
    element.addEventListener('apply-past', (event) => {
      since = (event as CustomEvent<{ since: string }>).detail.since;
    });
    priced.querySelector<HTMLElement>('sl-button')!.click();
    expect(since).to.equal('2026-12-01');
  });

  it('marks a $0 model as free and can ask again', async () => {
    const element = await mount();
    const zero = () => row(element, 'zero:zero-model');
    zero().querySelector<HTMLElement>('[data-free]')!.click();
    await waitUntil(() => zero().querySelector('[data-ask]'));
    expect(zero().textContent).to.contain('Marked as free.');
    const put = writes('PUT')[0];
    expect(decodeURIComponent(String(put.args[0]))).to.contain(
      'pricing:zero-priced:zero-model'
    );
    expect(JSON.parse(put.args[1].body)).to.eql({
      fingerprint: 'zero:zero-model',
      reason: 'expected',
    });
    zero().querySelector<HTMLElement>('[data-ask]')!.click();
    await waitUntil(() => zero().querySelector('[data-free]'));
    expect(writes('DELETE')).to.have.length(1);
  });

  it('keeps the question when the answer was not saved', async () => {
    const element = await mount();
    failWrites = true;
    row(element, 'zero:zero-model')
      .querySelector<HTMLElement>('[data-free]')!
      .click();
    await waitUntil(() => element.shadowRoot!.querySelector('[role="alert"]'));
    expect(
      row(element, 'zero:zero-model').querySelector('[data-free]') !== null
    ).to.equal(true);
  });

  it('lists the models but offers nothing a person may not do', async () => {
    const element = await mount({
      canSetPrice: false,
      canAccept: false,
      canApplyPast: false,
    });
    expect(element.shadowRoot!.querySelectorAll('li').length).to.equal(3);
    expect(
      element.shadowRoot!.querySelectorAll('li sl-button').length
    ).to.equal(0);
  });

  it('says so when every model has a price', async () => {
    gaps = [];
    const element = await fixture<SpendPricingModels>(
      html`<spend-pricing-models .usage=${[]}></spend-pricing-models>`
    );
    await waitUntil(() =>
      element.shadowRoot!.textContent!.includes('Every model used has a price.')
    );
    expect(element.shadowRoot!.textContent).to.contain(
      'No model was recorded at $0 in this period.'
    );
  });
});
