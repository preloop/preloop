import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';

import '../../../components/view-header.ts';
import { invalidateApiCaches } from '../../../api';
import './subscriptions-view';
import { windowTone, type SubscriptionsView } from './subscriptions-view';

const PROVIDERS = [
  {
    provider: 'anthropic',
    label: 'Claude',
    tracked: true,
    subscriptions: 1,
    note: 'From gateway headers.',
  },
  {
    provider: 'cursor',
    label: 'Cursor',
    tracked: false,
    subscriptions: 0,
    note: 'Cursor publishes no API for it.',
  },
];

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('SubscriptionsView', () => {
  let fetchStub: sinon.SinonStub;

  function text(el: SubscriptionsView): string {
    return (el.shadowRoot?.textContent ?? '').replace(/\s+/g, ' ').trim();
  }

  function stub(body: unknown) {
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/account/subscriptions')) return json(body);
      return json({ detail: 'unhandled' }, 500);
    });
  }

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });

  afterEach(() => {
    fetchStub?.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('distinguishes unavailable subscriptions from an empty account on retry', async () => {
    let unavailable = true;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      if (!String(input).includes('/account/subscriptions') || unavailable)
        return json({}, 503);
      return json({ subscriptions: [], providers: [] });
    });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(() =>
      text(el).includes('Provider subscriptions unavailable')
    );
    expect(text(el)).not.to.include('No subscription logins');
    unavailable = false;
    el.shadowRoot!.querySelector<HTMLElement>('sl-alert sl-button')!.click();
    await waitUntil(() => text(el).includes('No subscription logins'));
    expect(text(el)).not.to.include('Provider subscriptions unavailable');
  });

  it('shows each window with percent used and the source', async () => {
    stub({
      subscriptions: [
        {
          id: 's1',
          provider: 'anthropic',
          provider_label: 'Claude',
          plan: null,
          credential_status: 'active',
          owners: [{ id: 'u1', name: 'Jane Doe' }],
          models: [{ id: 'm1', name: 'Claude Code Opus' }],
          agents: [
            {
              id: 'a1',
              name: 'Claude Code',
              hostname: 'laptop.example.com',
              owner: { id: 'u1', name: 'Jane Doe' },
              last_seen_at: null,
            },
          ],
          quota: {
            source: 'gateway_headers',
            status: 'allowed_warning',
            windows: [
              {
                key: '7d',
                label: 'Weekly',
                used_percent: 83,
                resets_at: new Date(Date.now() + 86400000).toISOString(),
                window_minutes: 10080,
                status: 'allowed_warning',
              },
            ],
            details: {},
            observed_at: new Date().toISOString(),
            last_model_name: 'Claude Code Opus',
            last_user_name: 'Jane Doe',
            last_agent_name: null,
          },
          created_at: null,
        },
      ],
      providers: PROVIDERS,
    });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(() => text(el).includes('Weekly'));
    const copy = text(el);
    expect(copy).to.contain('83% used');
    expect(copy).to.contain('Gateway headers');
    expect(copy).to.contain('Jane Doe');
    expect(copy).to.contain('laptop.example.com');
    expect(copy).to.contain('Plan not reported');
    const meter = el.shadowRoot!.querySelector('[role="meter"]')!;
    expect(meter.classList.contains('warning')).to.be.true;
    expect(copy).to.contain('Cursor publishes no API');
  });

  it('says why a login has no quota yet and when there are none', async () => {
    stub({
      subscriptions: [
        {
          id: 's2',
          provider: 'openai-codex',
          provider_label: 'ChatGPT / Codex',
          plan: null,
          credential_status: 'active',
          owners: [],
          models: [{ id: 'm2', name: 'Codex CLI' }],
          agents: [],
          quota: null,
          created_at: null,
        },
      ],
      providers: PROVIDERS,
    });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(() => text(el).includes('ChatGPT'));
    expect(text(el)).to.contain('No quota reported yet');
    expect(text(el)).to.contain('No enrolled agent');
  });

  it('renders the empty account state', async () => {
    stub({ subscriptions: [], providers: PROVIDERS });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(() => text(el).includes('No subscription logins yet'));
    expect(text(el)).to.contain('What each provider reports');
  });

  it('links a note to the exact import it names', async () => {
    stub({
      subscriptions: [],
      providers: [
        ...PROVIDERS,
        {
          provider: 'github-copilot',
          label: 'GitHub Copilot',
          tracked: false,
          subscriptions: 0,
          note: 'Connect the Copilot usage import.',
          href: '/console/spend/imports',
          href_label: 'Connect the Copilot import',
        },
      ],
    });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(() => text(el).includes('GitHub Copilot'));
    const links = [...el.shadowRoot!.querySelectorAll('dd a')];
    expect(links.map((a) => a.textContent!.trim())).to.deep.equal([
      'Connect the Copilot import',
    ]);
    expect(links[0].getAttribute('href')).to.equal('/console/spend/imports');
  });

  it('groups logins and spans the Owner cell for each seat', async () => {
    // protects: grouped rows and seat ownership / fails_when: owners repeat
    // or a pending login disappears / no_claim: provider lookup or quota.
    const rows = ['one', 'two', 'three', 'pending'].map((id) => ({
      id,
      provider_label: 'Claude',
      models: [],
      agents: [],
      owners: [],
      credential_status: 'active',
      idle_days: id === 'pending' ? 14 : null,
      is_idle: id === 'pending',
      quota:
        id === 'one'
          ? {
              windows: [
                {
                  key: '5h',
                  label: '5-hour',
                  state: 'reset',
                  used_percent: 85,
                  resets_at: '2026-02-01T10:00:00Z',
                },
              ],
              observed_at: '2026-02-01T09:00:00Z',
              source: 'gateway_headers',
            }
          : null,
    }));
    const first = {
      id: 'alpha',
      email: 'seat@example.com',
      assigned_user: null,
      identity_source: 'provider_profile',
      login_ids: ['three', 'one'],
    };
    stub({
      subscriptions: rows,
      providers: [],
      provider_subscriptions: [
        {
          id: 'team',
          provider_label: 'Claude',
          plan_label: null,
          seats: [
            { ...first, id: 'beta', email: null, login_ids: ['two'] },
            first,
          ],
        },
        {
          id: 'placeholder',
          provider_label: 'Claude',
          plan_label: null,
          unresolved_reason: 'The identity lookup failed.',
          seats: [
            {
              ...first,
              id: 'unknown',
              email: null,
              identity_source: 'none',
              login_ids: ['pending'],
            },
          ],
        },
      ].reverse(),
    });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(() => text(el).includes('No enrolled agent'));
    const root = el.shadowRoot!;
    expect(
      [...root.querySelectorAll('tr[data-subscription]')].map((r) =>
        r.getAttribute('data-subscription')
      )
    ).to.deep.equal(['one', 'three', 'two', 'pending']);
    expect(root.querySelectorAll('td.owner').length).to.equal(3);
    expect(root.querySelector('td.owner')?.getAttribute('rowspan')).to.equal(
      '2'
    );
    const viewport = { width: window.innerWidth, height: window.innerHeight };
    try {
      await setViewport({ width: 390, height: 820 });
      const labels = (id: string): string[] =>
        Array.from(
          root.querySelectorAll(`[data-subscription="${id}"] td`),
          (cell) => getComputedStyle(cell, '::before').content
        );
      expect(labels('one')).to.deep.equal([
        'none',
        '"Used by"',
        '"Owner"',
        '"Quota windows"',
        '"Last updated"',
      ]);
      expect(labels('three')).to.deep.equal([
        'none',
        '"Used by"',
        '"Quota windows"',
        '"Last updated"',
      ]);
    } finally {
      await setViewport(viewport);
    }
    expect(text(el)).to.contain('seat@example.com');
    expect(text(el)).to.contain('2 seats');
    expect(text(el)).to.contain('Unassigned');
    expect(text(el)).to.contain('Plan not known');
    expect(text(el)).to.contain('No traffic for 14 days');
    expect(text(el)).to.match(/Reset on .+2026.*No reading since\./);
    const unresolved = root.querySelector('[data-group="placeholder"] th')!;
    expect(unresolved.textContent).to.contain('Identity not resolved');
    expect(unresolved.getAttribute('title')).to.contain('lookup failed');
  });

  for (const confirm of [false, true]) {
    it(`previews affected routes and ${confirm ? 'confirms' : 'cancels'} a merge`, async () => {
      // protects: explicit preview and confirmation / fails_when: cancel writes or
      // confirmation omits the reviewed survivor / no_claim: database changes.
      const writes: Record<string, unknown>[] = [];
      const login = {
        id: 'login-a',
        name: 'Notebook login',
        models: [],
        agents: [],
      };
      const data = {
        provider_subscriptions: [
          {
            id: 'group',
            provider_label: 'Claude',
            plan_label: 'Team',
            seats: [
              {
                id: 'seat',
                identity_source: 'provider_profile',
                login_ids: ['login-a', 'login-b'],
              },
            ],
          },
        ],
        subscriptions: ['login-a', 'login-b'].map((id) => ({
          id,
          models: [],
          agents: [],
          owners: [],
          credential_status: 'active',
        })),
        providers: [],
      };
      fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
        const url = input.toString();
        if (url.endsWith('/auth/users/me'))
          return json({ permissions: ['manage_agents', 'manage_budgets'] });
        if (url.endsWith('/merge-logins')) {
          writes.push(JSON.parse(String(init?.body)));
          return json({
            keep_login_id: login.id,
            keep: login,
            revision: 'reviewed',
            retire: [
              {
                id: 'login-b',
                name: 'Desktop login',
                models: [{ id: 'm', name: 'Desktop model' }],
                agents: [{ id: 'a', name: 'Desktop agent' }],
              },
            ],
          });
        }
        return json(data);
      });
      const el = await fixture<SubscriptionsView>(
        html`<subscriptions-view></subscriptions-view>`
      );
      await waitUntil(
        () => !!el.shadowRoot!.querySelector('[data-merge-seat]')
      );
      (
        el.shadowRoot!.querySelector('[data-merge-seat]') as HTMLElement
      ).click();
      await waitUntil(() => text(el).includes('Desktop model'));
      expect(text(el)).to.contain('Desktop agent');
      expect(writes).to.deep.equal([{ dry_run: true }]);
      (
        el.shadowRoot!.querySelector(
          confirm ? '[data-merge-apply]' : '[data-merge-cancel]'
        ) as HTMLElement
      ).click();
      await waitUntil(() => !el.shadowRoot!.querySelector('sl-dialog[open]'));
      expect(writes).to.deep.equal(
        confirm
          ? [
              { dry_run: true },
              {
                dry_run: false,
                keep_login_id: 'login-a',
                preview_revision: 'reviewed',
              },
            ]
          : [{ dry_run: true }]
      );
    });
  }

  // protects: forwarded seats / fails_when: no stored login hides the quota / no_claim: live headers.
  it('renders forwarded seat windows when the account has no logins', async () => {
    stub({
      subscriptions: [],
      provider_subscriptions: [
        {
          id: 'team',
          provider_label: 'Claude',
          seats: [
            {
              id: 'seat-a',
              login_ids: [],
              identity_source: 'provider_profile',
              assigned_user: null,
              windows: [
                {
                  key: '7d',
                  label: 'Weekly',
                  used_percent: 61,
                  state: 'current',
                  observed_at: '2026-12-01T10:00:00Z',
                  source: 'gateway_headers',
                },
              ],
            },
          ],
        },
      ],
      providers: PROVIDERS,
    });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(() => text(el).includes('Cursor publishes'));
    const row = el.shadowRoot!.querySelector('[data-seat="seat-a"]');
    expect(row?.textContent).to.contain('61% used');
    expect(row?.textContent).to.contain('Gateway headers');
    expect(
      row?.querySelector('[role="meter"]')?.getAttribute('aria-valuenow')
    ).to.equal('61');
    expect(text(el)).not.to.contain('No subscription logins yet');
  });

  // protects: org-route seats / fails_when: an enrolled seat without traffic is hidden / no_claim: its quota.
  it('marks a Claude organization seat with no usage routed', async () => {
    stub({
      subscriptions: [],
      provider_subscriptions: [
        {
          id: 'claude-org:conn',
          provider_label: 'Claude',
          plan_label: 'Example Team',
          seats: [
            {
              id: 'claude-org-device:dev',
              email: 'jane.doe@example.com',
              login_ids: [],
              identity_source: 'claimed',
              assigned_user: { id: 'u1', name: 'Jane Doe' },
              source: 'claude_org',
              usage_status: 'no_usage_routed',
              device_count: 2,
            },
          ],
        },
      ],
      providers: PROVIDERS,
    });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(() => text(el).includes('Cursor publishes'));
    const row = el.shadowRoot!.querySelector(
      '[data-seat="claude-org-device:dev"]'
    );
    expect(row?.querySelector('[data-no-usage-routed]')).to.exist;
    expect(row?.textContent).to.contain('2 enrolled devices');
    expect(row?.textContent).to.contain('Jane Doe');
    expect(row?.textContent).not.to.contain('No quota reported yet');
  });

  async function renderQuotaFixture(
    windows: Record<string, unknown>[],
    idleDays: number | null = null,
    isIdle = false
  ): Promise<SubscriptionsView> {
    stub({
      subscriptions: [
        {
          id: 'login',
          provider_label: 'Claude',
          credential_status: 'active',
          agents: [],
          models: [],
          owners: [],
          idle_days: idleDays,
          is_idle: isIdle,
          quota: windows.length
            ? {
                windows,
                observed_at: new Date().toISOString(),
                source: 'gateway_headers',
              }
            : null,
        },
      ],
      providers: PROVIDERS,
    });
    const el = await fixture<SubscriptionsView>(
      html`<subscriptions-view></subscriptions-view>`
    );
    await waitUntil(
      () => !!el.shadowRoot?.querySelector('[data-subscription]')
    );
    return el;
  }

  it('keeps current window provenance beside the meter even for the latest source', async () => {
    const el = await renderQuotaFixture([
      {
        key: '5h',
        label: '5-hour',
        state: 'current',
        source: 'gateway_headers',
        used_percent: 28,
        observed_at: new Date(Date.now() - 120000).toISOString(),
      },
    ]);
    expect(
      el.shadowRoot!.querySelector('.window')!.textContent?.replace(/\s+/g, ' ')
    ).to.include('Read 2m ago · Gateway headers');
    expect(
      el.shadowRoot!.querySelector('view-header')!.getAttribute('description')
    ).to.include('Preloop subscription under Plan');
  });

  // protects: independent window freshness / fails_when: old scoped data looks current / no_claim: live source.
  it('shows when recent and stale windows were read and names their individual sources', async () => {
    const now = Date.now();
    const el = await renderQuotaFixture([
      {
        key: '5h',
        label: '5-hour',
        state: 'recent',
        source: 'provider_api',
        used_percent: 40,
        observed_at: new Date(now - 2 * 3600000).toISOString(),
      },
      {
        key: '7d',
        label: 'Weekly',
        state: 'stale',
        source: 'device',
        used_percent: 61,
        observed_at: new Date(now - 2 * 86400000).toISOString(),
      },
      {
        key: '7d_oi',
        label: 'Weekly (some models)',
        state: 'current',
        source: 'derived',
        used_percent: 10,
        observed_at: new Date(now).toISOString(),
      },
    ]);
    const recent = el.shadowRoot!.querySelector('[data-window="5h"]')!;
    const stale = el.shadowRoot!.querySelector('[data-window="7d"]')!;
    const current = el.shadowRoot!.querySelector('[data-window="7d_oi"]')!;
    expect(recent.textContent?.replace(/\s+/g, ' ')).to.include(
      'Read 2h ago · Provider API'
    );
    expect(stale.textContent?.replace(/\s+/g, ' ')).to.include(
      'Stale · read 2d ago · Device'
    );
    expect(current.textContent?.replace(/\s+/g, ' ')).to.include(
      'Read just now · Derived'
    );
  });

  // protects=reset copy; fails_when=old percentage or meter shown; no_claim=provider time.
  it('shows the reset date without the old meter or percentage', async () => {
    const el = await renderQuotaFixture([
      {
        key: '5h',
        label: '5-hour',
        state: 'reset',
        used_percent: 85,
        resets_at: '2026-02-01T10:00:00Z',
      },
    ]);
    expect(text(el)).to.match(/Reset on .+2026.*No reading since\./);
    expect(text(el)).not.to.include('%');
    expect(el.shadowRoot!.querySelector('[role="meter"]')).to.be.null;
  });

  // protects=idle login signal; fails_when=neutral badge absent or pending copy shown; no_claim=last refresh.
  it('marks an unread login idle at fourteen whole days', async () => {
    const el = await renderQuotaFixture([], 14, true);
    const badge = el.shadowRoot!.querySelector('[data-subscription] sl-badge');
    expect(badge?.textContent?.trim()).to.equal('No traffic for 14 days');
    expect(badge?.getAttribute('variant')).to.equal('neutral');
    expect(text(el)).not.to.include('No quota reported yet');
  });

  // protects=server idle decision; fails_when=badge uses a separate cutoff; no_claim=server policy.
  it('uses the idle classification returned by the API', async () => {
    const el = await renderQuotaFixture([], 14, false);
    expect(text(el)).not.to.include('No traffic for');
    expect(text(el)).to.include('No quota reported yet');
  });

  // protects=raw key on hover; fails_when=only the label survives; no_claim=models in scope.
  it('keeps the provider key in the scoped window tooltip', async () => {
    const el = await renderQuotaFixture([
      {
        key: '7d_oi',
        label: 'Weekly (some models)',
        state: 'current',
        used_percent: 31,
        resets_at: null,
      },
    ]);
    expect(
      el.shadowRoot!.querySelector('[title="7d_oi"]')?.textContent?.trim()
    ).to.equal('Weekly (some models)');
  });

  it('tones windows by status and use', () => {
    const base = {
      key: '5h',
      label: '5-hour',
      resets_at: null,
      window_minutes: 300,
    };
    expect(
      windowTone({ ...base, used_percent: 10, status: 'allowed' })
    ).to.equal('neutral');
    expect(windowTone({ ...base, used_percent: 85, status: null })).to.equal(
      'warning'
    );
    expect(
      windowTone({ ...base, used_percent: 40, status: 'rejected' })
    ).to.equal('danger');
  });
});
