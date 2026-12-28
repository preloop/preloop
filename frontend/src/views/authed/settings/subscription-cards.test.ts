import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../../api';
import { ConsoleReadCache } from '../../../console-read-cache';
import { setConsoleSession } from '../../../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../../utils/console-preferences';
import './subscriptions-view';

const date = new Date().toISOString();
const price = {
  basis: 'flat',
  amount: '20',
  currency: 'USD',
  billing_period: 'monthly',
  source: 'list',
};
const member = { id: 'person', name: 'Jane Doe' };
const catalog = {
  as_of: '2026-12-08',
  plans: ['anthropic', 'cursor'].map((provider) => ({
    provider,
    key: provider + '_pro',
    label: provider + ' Pro',
    price_basis: 'flat',
    prices: { monthly: '20' },
    tiers: {},
  })),
};
const windows = ['current', 'recent', 'stale', 'reset'].map((state, index) => ({
  key: state,
  label: state + ' limit',
  state,
  used_percent: 38,
  remaining_percent: state === 'reset' ? null : 62,
  resets_at: date,
  observed_at: date,
  source: 'gateway_headers',
  status: index ? 'allowed_warning' : 'allowed',
}));

function directory() {
  const seats = Array.from({ length: 6 }, (_, index) => ({
    id: 's' + index,
    email: null,
    assigned_user: null,
    identity_source: 'manual',
    login_ids: index ? ['login' + index] : ['login0', 'extra'],
    windows: index ? [] : windows,
  }));
  const provider_subscriptions = Array.from({ length: 5 }, (_, index) => ({
    id: 'plan' + index,
    provider: 'anthropic',
    provider_label: 'Claude',
    origin: 'manual',
    plan_label: 'Claude Pro',
    plan_key: 'anthropic_pro',
    price: index === 1 ? { ...price, amount: null, source: 'none' } : price,
    monthly_cost: index === 1 ? null : '20',
    unresolved_reason: index === 2 ? 'Waiting on provider' : null,
    catalog_date: catalog.as_of,
    seats: index ? [seats[index + 1]] : seats.slice(0, 2),
  }));
  return {
    providers: [
      {
        provider: 'cursor',
        label: 'Cursor',
        tracked: false,
        note: 'No quota API',
      },
    ],
    subscriptions: seats.flatMap((seat) =>
      seat.login_ids.map((id) => ({
        id,
        credential_status: 'active',
        owners: [],
        models: [],
        agents: Array.from({ length: 4 }, (_, i) => ({
          id: String(i),
          name: 'Agent ' + i,
          hostname: 'Host ' + i,
        })),
        created_at: date,
        last_used_at: null,
        stale: id === 'extra',
        provider: 'anthropic',
      }))
    ),
    overview: {
      active: 5,
      seats: 6,
      unpriced: 1,
      monthly: { USD: '60', EUR: '20' },
      parent: null as { name: string; count: number } | null,
    },
    provider_subscriptions,
  };
}

function text(root: ShadowRoot): string {
  return (root.textContent ?? '').replace(/\s+/g, ' ');
}
function button(root: ShadowRoot | Element, label: string): HTMLElement {
  const result = [
    ...root.querySelectorAll<HTMLElement>('button,sl-button'),
  ].find((item) => item.textContent?.trim() === label);
  expect(result, label).to.exist;
  return result!;
}
function field(root: ShadowRoot, key: string, value: string): void {
  const element = root.querySelector<HTMLInputElement | HTMLSelectElement>(
    'form [name=' + key + ']'
  )!;
  element.value = value;
  element.dispatchEvent(
    new Event(element.tagName === 'SELECT' ? 'change' : 'input', {
      bubbles: true,
    })
  );
}

describe('Subscription cards in both frames', () => {
  let body: ReturnType<typeof directory>;
  let fetch: sinon.SinonStub;
  let cache: ConsoleReadCache;
  let writes: { method: string; url: string; data: Record<string, unknown> }[];
  let update: () => void;
  let writable: boolean;
  beforeEach(() => {
    body = directory();
    writable = true;
    writes = [];
    update = () => {};
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'synthetic');
    cache = new ConsoleReadCache({
      person: 'person',
      effectivePerson: 'person',
      account: 'account',
      scope: 'own',
      accessRevision: 'one',
    });
    fetch = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input),
        method = init?.method ?? 'GET';
      if (method !== 'GET') {
        writes.push({
          method,
          url,
          data: JSON.parse(String(init?.body ?? '{}')),
        });
        update();
        return Response.json({ id: 'saved' });
      }
      return Response.json(
        url.endsWith('/plans')
          ? catalog
          : url.endsWith('/members')
            ? [member]
            : url.includes('/auth/users/me')
              ? {
                  permissions: writable
                    ? ['manage_budgets', 'manage_agents']
                    : [],
                }
              : url.includes('/seats?') &&
                  url.includes('include_overview=false')
                ? { ...body, overview: null }
                : url.includes('/count')
                  ? { matched: 6, total: 6 }
                  : body
      );
    });
  });
  afterEach(() => {
    fetch.restore();
    cache.dispose();
    setConsoleSession(null);
    localStorage.clear();
    invalidateApiCaches();
    resetConsolePreferencesForTest();
  });

  async function mount(fresh = true): Promise<ShadowRoot> {
    setNewConsoleForTest(fresh);
    if (fresh)
      setConsoleSession({
        enabled: true,
        cache,
        permissions: writable ? ['manage_budgets', 'manage_agents'] : [],
      });
    const el = await fixture(html`<subscriptions-view></subscriptions-view>`);
    const root = el.shadowRoot!;
    await waitUntil(
      () =>
        !!root.querySelector('.summary-line') &&
        (!writable || !!root.querySelector('[data-add]'))
    );
    return root;
  }
  function cards(root: ShadowRoot): ShadowRoot[] {
    return [...root.querySelectorAll('subscription-card')].map(
      (el) => el.shadowRoot!
    );
  }
  async function dialog(root: ShadowRoot): Promise<ShadowRoot> {
    await waitUntil(
      () =>
        !!root
          .querySelector('subscription-edit-dialog')
          ?.shadowRoot?.querySelector('form')
    );
    return root.querySelector('subscription-edit-dialog')!.shadowRoot!;
  }
  async function save(form: ShadowRoot): Promise<void> {
    form.querySelector<HTMLElement>('[data-save]')!.click();
    await waitUntil(() => writes.length > 0);
  }

  it('protects search cost / fails_when typing reloads the full inventory / no_claim server timing', async () => {
    body.provider_subscriptions.push({
      ...body.provider_subscriptions[0],
      id: 'vacant',
      seats: [],
      plan_label: 'Team purchase',
    });
    const root = await mount();
    expect(cards(root)).to.have.length(6);
    fetch.resetHistory();
    body.provider_subscriptions = [];
    const input = root.querySelector<HTMLInputElement>('input[type=search]')!;
    for (const value of ['T', 'Te', 'Team']) {
      input.value = value;
      input.dispatchEvent(new Event('input'));
      await new Promise((resolve) => window.setTimeout(resolve, 5));
    }
    await waitUntil(() => cards(root).length === 1);
    const pages = fetch
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/seats?'));
    expect(pages).to.have.length(1);
    expect(pages[0]).to.include('q=Team').and.include('include_overview=false');
    expect(text(cards(root)[0])).to.include('Team purchase');
    expect(text(root)).to.include('5 subscriptions');
    input.value = 'missing';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => text(root).includes('No matching seats'));
  });

  for (const frame of ['New', 'Classic']) {
    it(
      frame +
        ' protects five groups / fails_when duplicate seat or login / no_claim pagination',
      async () => {
        const roots = cards(await mount(frame === 'New'));
        expect(roots).to.have.length(5);
        expect(
          roots.flatMap((r) => [...r.querySelectorAll('[data-seat]')])
        ).to.have.length(6);
        const ids = roots.flatMap((r) =>
          [...r.querySelectorAll('details [data-login]')].map((el) =>
            el.getAttribute('data-login')
          )
        );
        expect(ids).to.have.length(7);
        expect(new Set(ids).size).to.equal(7);
        expect(text(roots[0]))
          .to.include('2 logins')
          .and.include('These logins belong to the same provider account');
        expect(roots[0].querySelectorAll('[data-window]')).to.have.length(4);
        expect(roots[0].querySelector('[data-merge-seat]')).to.exist;
      }
    );
    it(
      frame +
        ' protects totals / fails_when currencies merged / no_claim conversion',
      async () => {
        const root = await mount(frame === 'New');
        expect(text(root))
          .to.include('5 subscriptions')
          .and.include('6 seats')
          .and.include('60.00')
          .and.include('EUR')
          .and.include('1 needs a price');
        expect(text(cards(root)[1])).to.include('Price needed');
      }
    );
    it(
      frame +
        ' protects viewer / fails_when mutation control shown / no_claim API authorization',
      async () => {
        writable = false;
        const root = await mount(frame === 'New');
        expect(root.querySelector('[data-add]')).not.to.exist;
        for (const card of cards(root))
          expect(card.querySelector('button,sl-button')).not.to.exist;
      }
    );
    it(
      frame +
        ' protects parent hint / fails_when empty hint omitted / no_claim membership proof',
      async () => {
        body.provider_subscriptions = [];
        body.subscriptions = [];
        body.overview = {
          active: 0,
          seats: 0,
          unpriced: 0,
          monthly: { USD: '0', EUR: '0' },
          parent: { name: 'Example', count: 3 },
        };
        const root = await mount(frame === 'New');
        expect(text(root))
          .to.include('No subscriptions yet')
          .and.include('Example has 3.');
        const open = sinon.spy();
        window.addEventListener('open-account-switcher', open, { once: true });
        root.querySelector<HTMLElement>('.switch')!.click();
        expect(open.calledOnce).to.be.true;
      }
    );
    it(
      frame +
        ' protects empty state / fails_when parent exposed without hint / no_claim other frames',
      async () => {
        body.provider_subscriptions = [];
        body.subscriptions = [];
        const root = await mount(frame === 'New');
        expect(root.querySelector('.switch')).not.to.exist;
        expect(button(root, 'Add subscription')).to.exist;
      }
    );
  }
  it('protects remaining / fails_when reset has bar or stale lacks age / no_claim freshness computation', async () => {
    const [card] = cards(await mount());
    expect(card.querySelectorAll('[role=meter]')).to.have.length(3);
    expect(card.querySelector('[data-window=reset] [role=meter]')).not.to.exist;
    expect(text(card))
      .to.include('62% left')
      .and.include('No reading since.')
      .and.include('Stale · read')
      .and.include('Gateway headers');
    expect(
      card.querySelector('[data-window=current]')!.getAttribute('title')
    ).to.include('38% used');
  });
  it('protects hand-back / fails_when remove sends a request / no_claim device execution', async () => {
    const [card] = cards(await mount());
    expect(
      card.querySelector('[data-login=extra] sl-badge')?.textContent?.trim()
    ).to.equal('Stale');
    const before = fetch.callCount;
    button(card.querySelector('[data-login=extra]')!, 'Remove').click();
    await waitUntil(() => !!card.querySelector('dialog[open]'));
    expect(text(card)).to.include(
      'preloop agents offboard claude-code --remove-model yes'
    );
    expect(fetch.callCount).to.equal(before);
  });
  it('protects unresolved identity / fails_when reason hidden / no_claim provider retry', async () => {
    const roots = cards(await mount());
    expect(roots[2].querySelector('sl-badge')!.title).to.equal(
      'Waiting on provider'
    );
    expect(text(roots[2])).to.include('Identity not resolved');
    expect(text(roots[0])).to.include('+1 more');
  });
  it('protects collapsed coverage / fails_when missing source / no_claim upstream', async () => {
    const root = await mount();
    expect(root.querySelector('details.provider-notes')?.hasAttribute('open'))
      .to.be.false;
    expect(text(root))
      .to.include('What Preloop can see')
      .and.include('No quota API');
  });
  it('protects price PATCH / fails_when stale summary / no_claim persistence', async () => {
    const root = await mount();
    button(cards(root)[1], 'Set price').click();
    const form = await dialog(root);
    field(form, 'price', '45');
    update = () => {
      body.provider_subscriptions[1].monthly_cost = '45';
      body.overview.monthly.USD = '105';
    };
    await save(form);
    await waitUntil(() => text(root).includes('105.00'));
    expect(writes[0].method).to.equal('PATCH');
    expect(writes[0].data.price_amount).to.equal('45');
    expect(text(cards(root)[1])).to.include('45.00');
  });
  it('protects Cursor add / fails_when list becomes manual or quota invented / no_claim catalog accuracy', async () => {
    const root = await mount();
    button(root, 'Add subscription').click();
    const form = await dialog(root);
    field(form, 'provider', 'cursor');
    await waitUntil(
      () => form.querySelector<HTMLInputElement>('[name=price]')!.value === '20'
    );
    update = () => {
      body.provider_subscriptions.push({
        ...body.provider_subscriptions[0],
        id: 'cursor',
        provider: 'cursor',
        provider_label: 'Cursor',
        seats: [
          {
            ...body.provider_subscriptions[0].seats[0],
            id: 'cursor-seat',
            windows: [],
            login_ids: [],
          },
        ],
      });
    };
    await save(form);
    await waitUntil(() => cards(root).length === 6);
    expect(writes[0].method).to.equal('POST');
    expect(writes[0].data).to.include({
      provider: 'cursor',
      plan_key: 'cursor_pro',
      price_amount: null,
    });
    expect(text(cards(root)[5])).to.include('Not available from Cursor');
  });
  it('protects list reset / fails_when manual price retained / no_claim future list', async () => {
    body.provider_subscriptions[0].price = {
      ...price,
      source: 'manual',
      amount: '44',
    };
    const root = await mount();
    button(cards(root)[0], 'Edit').click();
    const form = await dialog(root);
    button(form, 'Use list price').click();
    await save(form);
    expect(writes[0].data.price_amount).to.equal(null);
  });
  it('protects end / fails_when missing end date / no_claim accrual', async () => {
    const root = await mount();
    button(cards(root)[0], 'Edit').click();
    const form = await dialog(root);
    form.querySelector<HTMLInputElement>('[name=ending]')!.click();
    await waitUntil(() => !!form.querySelector('[name=end]'));
    field(form, 'end', '2026-10-10');
    await save(form);
    expect(writes[0].data.ended_on).to.equal('2026-10-10');
  });
  it('protects seat assignment / fails_when wrong path or person / no_claim billing', async () => {
    const root = await mount();
    button(cards(root)[0], 'Assign person').click();
    const form = await dialog(root);
    field(form, 'member', member.id);
    await save(form);
    expect(writes[0].url).to.match(/plan0\/seats\/s0$/);
    expect(writes[0].data.assigned_user_id).to.equal(member.id);
  });
  it('protects seat creation / fails_when tier or price lost / no_claim billing', async () => {
    body.provider_subscriptions[0].price = { ...price, basis: 'per_seat' };
    const root = await mount();
    button(cards(root)[0], 'Add seat').click();
    const form = await dialog(root);
    field(form, 'tier', 'standard');
    field(form, 'price', '12');
    await save(form);
    expect(writes[0].method).to.equal('POST');
    expect(writes[0].data).to.include({
      seat_tier: 'standard',
      price_amount: '12',
    });
  });
  it('protects manual removal / fails_when mutation before confirmation / no_claim credential removal', async () => {
    body.provider_subscriptions[0].seats[0].login_ids = [];
    const root = await mount();
    button(cards(root)[0], 'Assign person').click();
    const form = await dialog(root);
    button(form, 'Remove seat').click();
    expect(writes).to.have.length(0);
    await save(form);
    expect(writes[0].method).to.equal('DELETE');
  });
});
