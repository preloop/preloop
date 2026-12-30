import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../api';
import './billing-prepaid-credit';
import { CHECKOUT_STARTED_KEY } from './billing-prepaid-credit';
import type {
  BillingPrepaidCredit,
  CreditHistoryEntry,
  CreditState,
} from './billing-prepaid-credit';

function purchaseAt(when: Date): CreditHistoryEntry {
  return {
    id: `p-${when.getTime()}`,
    created_at: when.toISOString(),
    type: 'purchase',
    amount_usd: '10.00',
    balance_after_usd: '23.34',
  };
}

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
    sessionStorage.clear();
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
    expect(card(el)!.textContent).to.contain('included credit first');
    expect(card(el)!.textContent).to.contain('12 months');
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
    expect(Number(sessionStorage.getItem(CHECKOUT_STARTED_KEY))).to.be.above(0);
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
          buy_blocked_reason: 'Ask the billing account owner to buy credit.',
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
    expect(byId(el, 'credit-blocked')!.textContent).to.contain(
      'billing account owner'
    );
  });

  it('says a cancelled checkout charged nothing', async () => {
    stub(() => json(credits()));
    const el = await mount('cancelled');
    await waitUntil(() => byId(el, 'credit-banner'));
    expect(byId(el, 'credit-banner')!.textContent).to.contain(
      'Nothing was charged'
    );
  });

  it('polls after a paid checkout until its purchase is recorded', async () => {
    const clock = sinon.useFakeTimers({
      now: Date.now(),
      shouldAdvanceTime: true,
    });
    sessionStorage.setItem(CHECKOUT_STARTED_KEY, String(Date.now() - 1000));
    let reads = 0;
    stub(() => {
      reads += 1;
      if (reads === 1) return json(credits());
      // Usage moving the balance is not the purchase arriving.
      if (reads === 2) return json(credits({ balance_usd: '13.00' }));
      return json(
        credits({ history: [purchaseAt(new Date()), ...credits().history] })
      );
    });
    const el = await mount('processing');
    await waitUntil(() => byId(el, 'credit-banner'));
    expect(byId(el, 'credit-banner')!.textContent).to.contain(
      'within a few seconds'
    );
    await clock.tickAsync(3000);
    expect(byId(el, 'credit-banner')!.textContent).to.contain(
      'within a few seconds'
    );
    await clock.tickAsync(3000);
    await waitUntil(() =>
      byId(el, 'credit-banner')!.textContent!.includes('ready to use')
    );
    expect(sessionStorage.getItem(CHECKOUT_STARTED_KEY)).to.equal(null);
    clock.restore();
  });

  it('settles at once when the purchase is already on the first read', async () => {
    sessionStorage.setItem(CHECKOUT_STARTED_KEY, String(Date.now() - 5000));
    stub(() =>
      json(credits({ history: [purchaseAt(new Date()), ...credits().history] }))
    );
    const el = await mount('processing');
    await waitUntil(() =>
      byId(el, 'credit-banner')?.textContent?.includes('ready to use')
    );
    expect(fetchStub.callCount).to.equal(1);
  });

  it('says the payment is still processing when polling gives up', async () => {
    const clock = sinon.useFakeTimers({
      now: Date.now(),
      shouldAdvanceTime: true,
    });
    stub(() => json(credits()));
    const el = await mount('processing');
    await clock.tickAsync(64000);
    await waitUntil(() =>
      byId(el, 'credit-banner')!.textContent!.includes('still being processed')
    );
    clock.restore();
  });

  it('recovers from a failed first read after checkout', async () => {
    const clock = sinon.useFakeTimers({
      now: Date.now(),
      shouldAdvanceTime: true,
    });
    let reads = 0;
    stub(() => {
      reads += 1;
      return reads === 1 ? json({ detail: 'boom' }, 500) : json(credits());
    });
    const el = await mount('processing');
    await waitUntil(() => byId(el, 'prepaid-credit-error'));
    expect(byId(el, 'credit-retry')).to.exist;
    await clock.tickAsync(3000);
    await waitUntil(() => card(el));
    expect(byId(el, 'credit-available')!.textContent).to.contain('$12.34');
    clock.restore();
  });

  it('offers a retry when the first read fails', async () => {
    let fail = true;
    stub(() => (fail ? json({ detail: 'boom' }, 503) : json(credits())));
    const el = await mount();
    await waitUntil(() => byId(el, 'prepaid-credit-error'));
    fail = false;
    (byId(el, 'credit-retry') as HTMLButtonElement).click();
    await waitUntil(() => card(el));
  });

  it('loads an older page once when clicked twice', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    stub(async (url) => {
      if (url.includes('cursor=b')) {
        await gate;
        return json(
          credits({
            history: [
              {
                id: 'c',
                created_at: '2026-11-01T10:00:00Z',
                type: 'expired',
                amount_usd: '-1.00',
                balance_after_usd: '0.00',
              },
            ],
            next_cursor: null,
          })
        );
      }
      return json(credits({ next_cursor: 'b' }));
    });
    const el = await mount();
    await waitUntil(() => byId(el, 'credit-older'));
    const older = byId(el, 'credit-older') as HTMLButtonElement;
    older.click();
    await el.updateComplete;
    expect(older.disabled).to.equal(true);
    older.click();
    release();
    await waitUntil(() => !byId(el, 'credit-older'));
    expect(el.shadowRoot!.querySelectorAll('tbody tr').length).to.equal(3);
  });

  it('keeps an entry a refresh pushed off the first page', async () => {
    const clock = sinon.useFakeTimers({
      now: Date.now(),
      shouldAdvanceTime: true,
    });
    const entry = (id: string, day: number): CreditHistoryEntry => ({
      id,
      created_at: `2026-11-${String(day).padStart(2, '0')}T10:00:00Z`,
      type: 'usage',
      amount_usd: '-1.00',
      balance_after_usd: '5.00',
    });
    let reads = 0;
    stub((url) => {
      if (url.includes('cursor=b')) {
        return json(credits({ history: [entry('c', 1)], next_cursor: null }));
      }
      reads += 1;
      // First page of two: a, b. After a new movement x it is x, a.
      return json(
        reads === 1
          ? credits({
              history: [entry('a', 3), entry('b', 2)],
              next_cursor: 'b',
            })
          : credits({
              history: [entry('x', 4), entry('a', 3)],
              next_cursor: 'a',
            })
      );
    });
    const el = await mount('processing');
    await waitUntil(() => card(el));
    await clock.tickAsync(3000);
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Nov 4'));
    (byId(el, 'credit-older') as HTMLButtonElement).click();
    await waitUntil(() => !byId(el, 'credit-older'));
    const dates = Array.from(el.shadowRoot!.querySelectorAll('tbody tr')).map(
      (row) => row.querySelector('td')!.textContent!.trim()
    );
    expect(dates).to.deep.equal([
      'Nov 4, 2026',
      'Nov 3, 2026',
      'Nov 2, 2026',
      'Nov 1, 2026',
    ]);
    clock.restore();
  });
});
