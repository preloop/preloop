import { html, fixture, expect, waitUntil } from '@open-wc/testing';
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
      quota: null,
    }));
    const first = {
      id: 'alpha',
      email: 'seat@example.com',
      assigned_user: null,
      identity_source: 'provider_profile',
      login_ids: ['one', 'three'],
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
            first,
            { ...first, id: 'beta', email: null, login_ids: ['two'] },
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
      ],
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
    expect(text(el)).to.contain('seat@example.com');
    expect(text(el)).to.contain('2 seats');
    expect(text(el)).to.contain('Unassigned');
    expect(text(el)).to.contain('Plan not known');
    const unresolved = root.querySelector('[data-group="placeholder"] th')!;
    expect(unresolved.textContent).to.contain('Identity not resolved');
    expect(unresolved.getAttribute('title')).to.contain('lookup failed');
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
