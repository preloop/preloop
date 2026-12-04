import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../api';
import './billing-prepaid-credit';
import type {
  BillingPrepaidCredit,
  CreditState,
} from './billing-prepaid-credit';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function credits(overrides: Partial<CreditState> = {}): CreditState {
  return {
    enabled: true,
    available_usd: '12.34',
    balance_usd: '13.34',
    held_usd: '1.00',
    low_balance: false,
    next_expiry: { amount_usd: '10.00', expires_at: '2027-12-01T00:00:00Z' },
    packs: [
      { id: 'hosted_credits_10', amount_usd: 10 },
      { id: 'hosted_credits_25', amount_usd: 25 },
    ],
    can_buy: true,
    buy_blocked_reason: null,
    history: [
      {
        id: 'a',
        created_at: '2026-12-02T10:00:00Z',
        type: 'usage',
        amount_usd: '-0.42',
        balance_after_usd: '13.34',
      },
      {
        id: 'b',
        created_at: '2026-12-01T10:00:00Z',
        type: 'purchase',
        amount_usd: '10.00',
        balance_after_usd: '13.76',
      },
    ],
    next_cursor: null,
    ...overrides,
  };
}

describe('billing-prepaid-credit', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });
  afterEach(() => {
    localStorage.clear();
    fetchStub?.restore();
    sinon.restore();
  });

  function stub(
    handler: (url: string, init?: RequestInit) => Response | Promise<Response>
  ) {
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) =>
        handler(typeof input === 'string' ? input : input.toString(), init)
      );
  }

  async function mount(status = ''): Promise<BillingPrepaidCredit> {
    const el = await fixture<BillingPrepaidCredit>(
      html`<billing-prepaid-credit
        checkout-status=${status}
      ></billing-prepaid-credit>`
    );
    await waitUntil(() => fetchStub.called);
    await new Promise((resolve) => setTimeout(resolve, 0));
    await el.updateComplete;
    return el;
  }

  const card = (el: BillingPrepaidCredit) =>
    el.shadowRoot!.querySelector('[data-testid="prepaid-credit"]');
  const byId = (el: BillingPrepaidCredit, id: string) =>
    el.shadowRoot!.querySelector(`[data-testid="${id}"]`);

  it('renders nothing when the plugin is absent', async () => {
    stub(() => json({ detail: 'Not Found' }, 404));
    const el = await mount();
    expect(card(el)).to.equal(null);
  });

  it('renders nothing when prepaid credit is disabled', async () => {
    stub(() => json(credits({ enabled: false })));
    const el = await mount();
    expect(card(el)).to.equal(null);
  });

  it('shows balance, held, expiry and history', async () => {
    stub(() => json(credits({ low_balance: true })));
    const el = await mount();
    await waitUntil(() => card(el));
    expect(byId(el, 'credit-available')!.textContent).to.contain('$12.34');
    expect(byId(el, 'credit-held')!.textContent).to.contain('$1.00 held');
    expect(byId(el, 'credit-expiry')!.textContent).to.contain('$10.00 expires');
    expect(byId(el, 'credit-low')).to.exist;
    const rows = el.shadowRoot!.querySelectorAll('tbody tr');
    expect(rows.length).to.equal(2);
    expect(rows[0].textContent).to.contain('Usage');
    expect(rows[0].textContent).to.contain('−$0.42');
    expect(rows[1].textContent).to.contain('+$10.00');
  });

  it('pages older history with the cursor', async () => {
    stub((url) =>
      url.includes('cursor=b')
        ? json(
            credits({
              history: [
                {
                  id: 'c',
                  created_at: '2026-11-01T10:00:00Z',
                  type: 'promotional_grant',
                  amount_usd: '5.00',
                  balance_after_usd: '5.00',
                },
              ],
              next_cursor: null,
            })
          )
        : json(credits({ next_cursor: 'b' }))
    );
    const el = await mount();
    await waitUntil(() => byId(el, 'credit-older'));
    (byId(el, 'credit-older') as HTMLButtonElement).click();
    await waitUntil(
      () => el.shadowRoot!.querySelectorAll('tbody tr').length === 3
    );
    expect(el.shadowRoot!.textContent).to.contain('Promotional grant');
    expect(byId(el, 'credit-older')).to.equal(null);
  });

  it('opens checkout for a pack', async () => {
    const assign = sinon.stub();
    stub((url) =>
      url.endsWith('/billing/credits/checkout')
        ? json({
            action: 'redirect',
            url: 'https://checkout.example/session',
            code: 'credit_checkout_created',
            message: 'Opening checkout.',
          })
        : json(credits())
    );
    const el = await mount();
    el.navigate = assign;
    await waitUntil(() => byId(el, 'credit-buy-hosted_credits_25'));
    (byId(el, 'credit-buy-hosted_credits_25') as HTMLButtonElement).click();
    await waitUntil(() => assign.called);
    expect(assign.firstCall.args[0]).to.equal(
      'https://checkout.example/session'
    );
    const post = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).endsWith('/checkout'))!;
    expect(JSON.parse(post.args[1].body)).to.deep.equal({
      pack_id: 'hosted_credits_25',
      return_to: '/console/settings/plan',
    });
  });

  it('shows the server message when checkout is refused', async () => {
    stub((url) =>
      url.endsWith('/checkout')
        ? json({ detail: 'A checkout for this pack is already pending.' }, 409)
        : json(credits())
    );
    const el = await mount();
    await waitUntil(() => byId(el, 'credit-buy-hosted_credits_10'));
    (byId(el, 'credit-buy-hosted_credits_10') as HTMLButtonElement).click();
    await waitUntil(() => byId(el, 'credit-error'));
    expect(byId(el, 'credit-error')!.textContent).to.contain('already pending');
  });

  it('disables buying with the reason', async () => {
    stub(() =>
      json(
        credits({
          can_buy: false,
          buy_blocked_reason: 'Prepaid credit needs a paid plan.',
        })
      )
    );
    const el = await mount();
    await waitUntil(() => card(el));
    const button = byId(
      el,
      'credit-buy-hosted_credits_10'
    ) as HTMLButtonElement;
    expect(button.disabled).to.equal(true);
    expect(byId(el, 'credit-blocked')!.textContent).to.contain('paid plan');
  });

  it('says a cancelled checkout charged nothing', async () => {
    stub(() => json(credits()));
    const el = await mount('cancelled');
    await waitUntil(() => byId(el, 'credit-banner'));
    expect(byId(el, 'credit-banner')!.textContent).to.contain(
      'Nothing was charged'
    );
  });

  it('polls after a paid checkout until the credit arrives', async () => {
    const clock = sinon.useFakeTimers({ shouldAdvanceTime: true });
    let reads = 0;
    stub(() => {
      reads += 1;
      return json(reads < 2 ? credits() : credits({ balance_usd: '23.34' }));
    });
    const el = await mount('processing');
    await waitUntil(() => byId(el, 'credit-banner'));
    expect(byId(el, 'credit-banner')!.textContent).to.contain(
      'within a few seconds'
    );
    await clock.tickAsync(3000);
    await waitUntil(() =>
      byId(el, 'credit-banner')!.textContent!.includes('ready to use')
    );
    clock.restore();
  });
});
