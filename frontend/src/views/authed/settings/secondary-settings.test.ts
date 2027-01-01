import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import type { LitElement } from 'lit';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../../api';
import { ConsoleReadCache } from '../../../console-read-cache';
import {
  markHistoryTraversal,
  setConsoleSession,
} from '../../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../../utils/console-preferences';
import './chat-connections-view';
import './webhooks-view';
import './inference-hooks-view';
import './subscriptions-view';
import './claude-organization-view';
import './plan-view';
import '../hierarchy/subaccounts-view';
import '../support-conversation-view';
import '../notification-preferences-view';
import '../../../components/sso-settings';

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

function scope(
  account: string,
  permissions: string[] | null = null
): ConsoleReadCache {
  const cache = new ConsoleReadCache({
    account,
    scope: account,
    person: 'member',
    effectivePerson: 'member',
    accessRevision: 'one',
  });
  setConsoleSession({ enabled: true, permissions, cache });
  return cache;
}

function windowRoot(root: ShadowRoot, index = 0): ShadowRoot | undefined {
  return (
    root.querySelectorAll('settings-window')[index]?.shadowRoot ?? undefined
  );
}

function click(root: ShadowRoot, selector: string, label: string): void {
  const button = [...root.querySelectorAll<HTMLElement>(selector)].find(
    (item) => item.textContent?.trim() === label
  );
  expect(button, label).to.exist;
  button!.click();
}

function page(query: URLSearchParams, count = 57): number[] {
  const offset = Number(query.get('cursor') || '0');
  return Array.from(
    { length: Math.min(count - offset, 50) },
    (_, i) => i + offset + 1
  );
}

function later(): {
  promise: Promise<Response>;
  finish: (r: Response) => void;
} {
  let finish!: (r: Response) => void;
  const promise = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  return { promise, finish };
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 30));
const workspace = (id: number) => ({
  id: String(id),
  name: 'Workspace ' + id,
  workspace_id: 'Room ' + id,
  provider: 'discord',
  linked: false,
  enabled: true,
  ingress_url: '/chat/ingress/' + id,
  external_user_id: null,
});
const hookId = '00000000-0000-4000-8000-000000000001';
const hook = {
  integration_id: hookId,
  expected_tenant_id: 'Example tenant',
  policy_snapshot_id: hookId,
  enabled: false,
  declared_rollout: 'shadow',
  unknown_event_action: 'deny',
  evaluation_budget_ms: 1000,
  coverage_state: 'unverified',
  vendor_settings_state: 'declared',
  pilot_state: 'pending',
};

describe('Secondary Settings lists', () => {
  let cache: ConsoleReadCache;
  let requests: URL[];
  let serve: (url: URL) => Response | Promise<Response>;
  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'synthetic');
    setNewConsoleForTest(true);
    cache = scope('one');
    requests = [];
    serve = () => json([], 404);
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      expect(init?.method ?? 'GET').to.equal('GET');
      const url = new URL(String(input), location.origin);
      requests.push(url);
      return serve(url);
    });
  });
  afterEach(() => {
    markHistoryTraversal(false);
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    sinon.restore();
    invalidateApiCaches();
  });

  it('shows chat storage and channel audience beside the account choices', async () => {
    serve = ({ searchParams: q }) =>
      q.has('count_only')
        ? json({ matched: 1, total: 1 })
        : json({
            connections: [workspace(1)],
            can_manage: true,
            approval_content: { direct_messages: false, channels: true },
          });
    const root = (
      await fixture(html`<chat-connections-view></chat-connections-view>`)
    ).shadowRoot!;
    await waitUntil(() => root.querySelectorAll('sl-switch').length === 2);
    expect(root.textContent).to.contain('chat provider stores');
    expect(root.textContent).to.contain('Everyone in a channel');
    expect(
      [...root.querySelectorAll<HTMLInputElement>('sl-switch')].map(
        (el) => el.checked
      )
    ).to.deep.equal([false, true]);
  });

  it('continues past 100 workspaces and scopes paged receipts to the expanded workspace', async () => {
    serve = ({ pathname, searchParams: q }) => {
      const receipts = pathname.includes('/deliveries');
      const total = receipts ? 57 : 104;
      if (q.has('count_only')) return json({ matched: total, total });
      expect(q.get('limit')).to.equal('50');
      if (receipts)
        return json({
          deliveries: page(q).map((i) => ({
            id: String(i),
            status: i > 50 ? 'uncertain' : 'failed',
            created_at: '2026-01-01T00:00:00Z',
          })),
        });
      return json({
        can_manage: false,
        connections: page(q, total).map(workspace),
      });
    };
    const root = (
      await fixture(html`<chat-connections-view></chat-connections-view>`)
    ).shadowRoot!;
    await waitUntil(() => !!windowRoot(root)?.querySelector('summary'));
    for (const n of [50, 100]) {
      click(windowRoot(root)!, 'button', 'Load more');
      await waitUntil(() =>
        root.textContent?.includes(Math.min(n + 50, 104) + ' of 104')
      );
    }
    await waitUntil(() =>
      windowRoot(root)?.textContent?.includes('Workspace 104')
    );
    expect(windowRoot(root)!.querySelectorAll('summary').length).to.be.lessThan(
      30
    );
    expect(root.textContent).not.to.contain('Connect chat');
    windowRoot(root)!
      .querySelector<HTMLElement>('[data-id="104"] summary')!
      .click();
    await waitUntil(
      () => !!windowRoot(root)?.querySelector('[data-action=deliveries]')
    );
    click(windowRoot(root)!, 'sl-button', 'My delivery history');
    await waitUntil(
      () => !!windowRoot(windowRoot(root)!)?.querySelector('.more')
    );
    click(windowRoot(windowRoot(root)!)!, 'button', 'Load more');
    await waitUntil(() =>
      windowRoot(windowRoot(root)!)?.textContent?.includes('unconfirmed')
    );
    expect(
      requests.some(
        (r) =>
          r.pathname.endsWith('/104/deliveries') &&
          r.searchParams.get('cursor') === '50'
      )
    ).to.equal(true);
    scope('two');
    await tick();
    expect(windowRoot(root)).to.equal(undefined);
  });

  it('says on the closed row when a workspace does not work', async () => {
    const failed = { last_failed_at: '2026-01-02T00:00:00Z' };
    const rows = [
      { worker_ready: true },
      { worker_ready: false },
      { worker_ready: true, approval_delivery: failed },
      {
        worker_ready: true,
        approval_delivery: {
          ...failed,
          last_delivered_at: '2026-01-03T00:00:00Z',
        },
      },
      { worker_ready: false, enabled: false },
    ].map((row, i) => ({ ...workspace(i + 1), enabled: true, ...row }));
    serve = ({ searchParams: q }) =>
      q.has('count_only')
        ? json({ matched: 5, total: 5 })
        : json({ connections: rows, can_manage: false });
    const root = (
      await fixture(html`<chat-connections-view></chat-connections-view>`)
    ).shadowRoot!;
    await waitUntil(
      () => windowRoot(root)?.querySelectorAll('summary').length === 5
    );
    const words = [...windowRoot(root)!.querySelectorAll('summary')].map(
      (row) => row.querySelector('sl-badge')!.textContent!.trim()
    );
    expect(words).to.eql([
      'Enabled',
      'Waiting for worker',
      'Delivery failed',
      'Enabled',
      'Disabled',
    ]);
  });

  it('says on the closed row how full the fullest window is', async () => {
    const quota = (used_percent: number | null, state = 'current') => ({
      key: String(used_percent),
      label: used_percent === 85 ? 'Weekly' : '5 hours',
      used_percent,
      state,
      observed_at: '2026-01-01T00:00:00Z',
      source: 'gateway_headers',
    });
    const seats = [
      [quota(40), quota(85), quota(99, 'reset')],
      [quota(30, 'stale')],
      [quota(null)],
    ].map((windows, i) => ({
      id: String(i),
      email: `member-${i}@example.com`,
      identity_source: 'provider_profile',
      login_ids: [],
      windows,
    }));
    serve = ({ pathname }) =>
      pathname.endsWith('/count')
        ? json({ matched: 3, total: 3 })
        : json({
            provider_subscriptions: [
              { provider: 'anthropic', provider_label: 'Claude', seats },
            ],
            providers: [],
            subscriptions: [],
          });
    const root = (
      await fixture(html`<subscriptions-view></subscriptions-view>`)
    ).shadowRoot!;
    await waitUntil(
      () => windowRoot(root)?.querySelectorAll('summary').length === 3
    );
    const words = [...windowRoot(root)!.querySelectorAll('summary')].map(
      (row) =>
        row.querySelector('.fullest')?.textContent!.replace(/\s+/g, ' ').trim()
    );
    expect(words).to.eql([
      'Weekly: 85% used',
      '5 hours: 30% used · stale',
      undefined,
    ]);
    expect(windowRoot(root)!.querySelector('.fullest.warning')).to.exist;
  });

  it('rejects reversed searches, keeps a labelled hit on failure and discards it on denial', async () => {
    const slow = later();
    let status = 200;
    serve = ({ searchParams: q }) => {
      if (q.has('count_only')) return json({ matched: 1, total: 57 });
      if (q.get('q') === 'older') return slow.promise;
      return json(
        { connections: [workspace(q.get('q') ? 2 : 1)], can_manage: false },
        status
      );
    };
    const root = (
      await fixture(html`<chat-connections-view></chat-connections-view>`)
    ).shadowRoot!;
    await waitUntil(() => !!windowRoot(root)?.querySelector('summary'));
    const search = root.querySelector('input')!;
    for (const text of ['older', 'recent']) {
      search.value = text;
      search.dispatchEvent(new Event('input'));
      await tick();
    }
    slow.finish(json({ connections: [workspace(3)], can_manage: true }));
    await tick();
    expect(windowRoot(root)!.textContent).to.contain('Workspace 2');
    expect(root.textContent).not.to.include('Connect chat');
    status = 503;
    click(root, 'sl-button', 'Refresh');
    await waitUntil(() => root.textContent?.includes('Last checked'));
    expect(windowRoot(root)!.textContent).to.include('Workspace 2');
    status = 200;
    click(root, 'sl-button', 'Retry');
    await waitUntil(() => !root.querySelector('[role=alert]'));
    status = 403;
    click(root, 'sl-button', 'Refresh');
    await waitUntil(() => cache.disposed);
    await tick();
    expect(windowRoot(root)).to.equal(undefined);
  });

  it('draws the delivery history once the endpoints above have their height', async () => {
    const endpoints = Promise.withResolvers<void>();
    serve = async ({ pathname, searchParams: q }) => {
      if (pathname.endsWith('catalogue')) return json({ event_types: [] });
      if (pathname.endsWith('endpoints')) await endpoints.promise;
      return q.has('count_only') ? json({ matched: 0, total: 0 }) : json([]);
    };
    const root = (await fixture(html`<webhooks-view></webhooks-view>`))
      .shadowRoot!;
    await waitUntil(() => requests.some((r) => /endpoints/.test(r.pathname)));
    await tick();
    expect(root.textContent).not.to.contain('Delivery history');
    endpoints.resolve();
    await waitUntil(() => root.textContent?.includes('Delivery history'));
  });

  it('keeps older webhook failures independent of the global feed and never caches the target path', async () => {
    serve = ({ pathname, searchParams: q }) => {
      if (pathname.endsWith('catalogue')) return json({ event_types: [] });
      if (pathname.endsWith('endpoints'))
        return q.has('count_only')
          ? json({ matched: 1, total: 1 })
          : json([
              {
                id: 'endpoint',
                url: 'https://example.com/hidden-path',
                event_types: ['approval.created'],
                active: true,
                source: 'account',
              },
            ]);
      const own = q.get('endpoint_id') === 'endpoint';
      if (q.has('count_only'))
        return json({ matched: own ? 57 : 1, total: own ? 57 : 1 });
      return json(
        page(q, own ? 57 : 1).map((i) => ({
          id: String(i),
          event_id: 'event-' + i,
          event_type: 'Event ' + i,
          endpoint_id: own ? 'endpoint' : 'other',
          attempt_count: 3,
          status: i > 50 ? 'dead' : 'uncertain',
          occurred_at: '2026-01-01T00:00:00Z',
        }))
      );
    };
    const root = (await fixture(html`<webhooks-view></webhooks-view>`))
      .shadowRoot!;
    await waitUntil(() => !!windowRoot(root)?.querySelector('summary'));
    expect(
      JSON.stringify(
        cache.peek({ resource: 'webhooks', cursor: null, filters: { q: '' } })
      )
    ).not.to.include('hidden-path');
    windowRoot(root)!.querySelector('summary')!.click();
    await waitUntil(
      () => !!windowRoot(windowRoot(root)!)?.querySelector('.more')
    );
    expect(windowRoot(windowRoot(root)!)!.textContent).not.to.contain('Replay');
    click(windowRoot(windowRoot(root)!)!, 'button', 'Load more');
    const history = windowRoot(windowRoot(root)!)!;
    await waitUntil(() => history.textContent?.includes('Event 51'));
    const scroller = history.querySelector('tbody')!;
    scroller.scrollTop = scroller.scrollHeight;
    scroller.dispatchEvent(new Event('scroll'));
    await waitUntil(() => history.textContent?.includes('Event 57'));
    expect(windowRoot(windowRoot(root)!)!.textContent).to.contain('Replay');
    scope('two', ['view_policies']);
    await tick();
    expect(windowRoot(root)).not.to.exist;
    const viewer = (await fixture(html`<webhooks-view></webhooks-view>`))
      .shadowRoot!;
    await waitUntil(() => !!windowRoot(viewer)?.querySelector('summary'));
    windowRoot(viewer)!.querySelector('summary')!.click();
    await tick();
    expect(windowRoot(viewer)!.textContent).not.to.contain('Send test');
    expect(viewer.querySelector('sl-button[slot=main-column]')).not.to.exist;
  });

  it('keeps every login of the last seat and drops a denied refresh', async () => {
    let denied = false;
    serve = ({ pathname, searchParams: q }) => {
      if (pathname.endsWith('/me'))
        return json({ permissions: ['manage_agents', 'manage_budgets'] });
      if (denied) return json({}, 403);
      if (pathname.endsWith('/count')) return json({ matched: 57, total: 57 });
      return json({
        provider_subscriptions: [
          {
            provider: 'anthropic',
            provider_label: 'Claude',
            seats: page(q).map((i) => ({
              id: String(i),
              email: null,
              identity_source: 'provider_profile',
              assigned_user: { name: 'Seat ' + i },
              login_ids: i === 57 ? ['login1', 'login2'] : [],
            })),
          },
        ],
        providers: [],
        subscriptions: ['login1', 'login2'].map((id) => ({
          id,
          owners: [],
          models: [],
          agents: Array.from({ length: 6 }, (_, i) => ({
            name: 'Device ' + i,
          })),
          credential_status: 'active',
        })),
      });
    };
    const root = (
      await fixture(html`<subscriptions-view></subscriptions-view>`)
    ).shadowRoot!;
    await waitUntil(() => !!windowRoot(root)?.querySelector('.more'));
    click(windowRoot(root)!, 'button', 'Load more');
    await waitUntil(() => !!windowRoot(root)?.querySelector('[data-id="57"]'));
    windowRoot(root)!
      .querySelector<HTMLElement>('[data-id="57"] summary')!
      .click();
    await waitUntil(() => windowRoot(root)?.textContent?.includes('Device 5'));
    expect(windowRoot(root)!.querySelector('[data-merge-seat]')).to.exist;
    denied = true;
    const input = root.querySelector('input')!;
    input.value = 'changed';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => cache.disposed);
    await tick();
    expect(windowRoot(root)).not.to.exist;
  });

  for (const paged of [true, false]) {
    it(
      'shows complete private history with ' +
        (paged ? 'a continuation' : 'the legacy response') +
        ' and clears it on a lost grant',
      async () => {
        let denied = false;
        serve = ({ searchParams: q }) => {
          if (denied) return json({}, 403);
          if (q.has('count_only'))
            return json({ messages: 57, delivery_jobs: 57 });
          const values = paged
            ? page(q)
            : Array.from({ length: 57 }, (_, i) => i + 1);
          return json({
            page: 'Sample',
            status: 'operator',
            messages: values.map((i) => ({
              sequence: i,
              role: 'Operator',
              text: 'Note ' + i,
            })),
            delivery_jobs: values.map((i) => ({
              id: String(i),
              status: i === 57 ? 'failed' : 'uncertain',
            })),
            ...(paged ? { next_cursor: q.has('cursor') ? null : '50' } : {}),
          });
        };
        const root = (
          await fixture(
            html`<support-conversation-view></support-conversation-view>`
          )
        ).shadowRoot!;
        await waitUntil(() => !!windowRoot(root)?.querySelector('article'));
        if (paged) click(windowRoot(root)!, 'button', 'Load more');
        else {
          const body = windowRoot(root)!.querySelector('tbody')!;
          body.scrollTop = body.scrollHeight;
          body.dispatchEvent(new Event('scroll'));
        }
        await waitUntil(() =>
          windowRoot(root)?.textContent?.includes('Note 57')
        );
        expect(requests.some((r) => r.searchParams.has('count_only'))).to.equal(
          paged
        );
        click(root, 'sl-button', 'Delivery');
        await waitUntil(() => !!windowRoot(root)?.querySelector('sl-button'));
        expect(windowRoot(root)!.querySelectorAll('sl-button')).to.have.length(
          1
        );
        denied = true;
        click(root, 'sl-button', 'Refresh');
        await waitUntil(() => !!root.querySelector('[role=alert]'));
        expect(windowRoot(root)).not.to.exist;
      }
    );
  }

  it('requires both hook capabilities and management access, and does not infer coverage from declared rollout', async () => {
    let available = false,
      directory = false,
      allowed = false;
    serve = ({ pathname, searchParams: q }) => {
      if (pathname.endsWith('/features'))
        return json({
          features: {
            anthropic_inference_hooks: available,
            anthropic_inference_hooks_list: directory,
          },
        });
      if (pathname.endsWith('/me'))
        return json({ permissions: allowed ? ['manage_policies'] : [] });
      if (pathname.endsWith('/health')) return json({}, 503);
      if (pathname.endsWith('/' + hookId)) return json(hook);
      return q.has('count_only')
        ? json({ matched: 1, total: 1 })
        : json({ items: [hook] });
    };
    const mount = async () => {
      invalidateApiCaches();
      const el = await fixture(
        html`<inference-hooks-view></inference-hooks-view>`
      );
      await tick();
      return el.shadowRoot!;
    };
    expect((await mount()).querySelector('input')).not.to.exist;
    available = true;
    expect((await mount()).querySelector('permission-denied')).to.exist;
    allowed = true;
    expect((await mount()).querySelector('[name=integration-id]')).to.exist;
    expect(
      requests.some((r) => r.pathname.includes('inference-hooks'))
    ).to.equal(false);
    directory = true;
    const root = await mount();
    await waitUntil(() => !!windowRoot(root)?.querySelector('button'));
    click(windowRoot(root)!, 'button', 'Example tenant');
    await waitUntil(() =>
      root.textContent?.includes('Health could not be read')
    );
    expect(root.textContent).to.include('Coverage unverified');
    scope('next');
    await tick();
    expect(root.querySelector('input')).not.to.exist;
  });

  it('distinguishes a missing hierarchy from a failed read and recovers without stale controls', async () => {
    const denied = later();
    let status = 404;
    serve = ({ pathname }) => {
      if (pathname.endsWith('/me')) return json({ account_id: 'one' });
      if (status === 403) return denied.promise;
      return json(
        { items: [{ id: 'one-child', name: 'Branch workspace', tags: {} }] },
        status
      );
    };
    const hidden = (await fixture(html`<subaccounts-view></subaccounts-view>`))
      .shadowRoot!;
    await waitUntil(() => !!hidden.querySelector('.off-state'));
    expect(hidden.querySelector('#new-name')).not.to.exist;
    status = 503;
    const view = await fixture<LitElement>(
      html`<subaccounts-view></subaccounts-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('#new-name')).not.to.exist;
    status = 403;
    click(root, 'sl-button', 'Retry');
    await view.updateComplete;
    // The 503 alert must be gone before waiting for the retry's result.
    expect(root.querySelector('[role=alert]')).not.to.exist;
    denied.finish(json({}, 403));
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(cache.disposed).to.be.false;
    expect(windowRoot(root)).not.to.exist;
    expect(root.querySelector('#new-name')).not.to.exist;
    status = 200;
    click(root, 'sl-button', 'Retry');
    await waitUntil(() =>
      windowRoot(root)?.textContent?.includes('Branch workspace')
    );
    click(root, 'sl-button', 'Add sub-account');
    await view.updateComplete;
    expect(root.querySelector('#new-name')).to.exist;
    scope('next');
    await view.updateComplete;
    expect(cache.disposed).to.be.true;
    expect(windowRoot(root)).not.to.exist;
    expect(root.querySelector('#new-name')).not.to.exist;
    expect(root.textContent).to.contain('Unavailable in this scope');
    expect(root.textContent).not.to.contain('Retry');
  });

  it('windows the hierarchy response and keeps all row controls reachable by tag', async () => {
    const rows = Array.from({ length: 250 }, (_, i) => ({
      id: 'child-' + i,
      name: 'Workspace ' + i,
      tags: { region: i === 249 ? 'north' : 'south' },
    }));
    serve = ({ pathname }) =>
      pathname.endsWith('/me')
        ? json({ account_id: 'one' })
        : json({ items: rows });
    const mount = async () =>
      (await fixture(html`<subaccounts-view></subaccounts-view>`)).shadowRoot!;
    const root = await mount();
    await waitUntil(() => !!windowRoot(root)?.querySelector('summary'));
    expect(windowRoot(root)!.querySelectorAll('summary').length).to.be.lessThan(
      30
    );
    const input = root.querySelector<HTMLInputElement>('input[type=search]')!;
    input.value = 'region=north';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() =>
      windowRoot(root)?.textContent?.includes('Workspace 249')
    );
    expect(windowRoot(root)!.querySelectorAll('summary')).to.have.length(1);
    windowRoot(root)!.querySelector('summary')!.click();
    for (const action of ['Open', 'Edit', 'Detach', 'Delete'])
      expect(windowRoot(root)!.textContent).to.include(action);
    click(windowRoot(root)!, 'sl-button', 'Edit');
    await tick();
    expect(
      root.querySelector<HTMLInputElement>('#tags-child-249')?.value
    ).to.equal('region=north');
    click(root, 'sl-button', 'Cancel');
    await tick();
    expect(root.querySelector('#tags-child-249')).not.to.exist;
    const pending = later();
    serve = ({ pathname }) =>
      pathname.endsWith('/me') ? json({ account_id: 'one' }) : pending.promise;
    const back = await mount();
    await waitUntil(() => !!windowRoot(back)?.querySelector('summary'));
    expect(back.querySelector('sl-button:not([disabled])')).not.to.exist;
    pending.finish(json({}, 403));
    await waitUntil(() => !!back.querySelector('[role=alert]'));
    expect(windowRoot(back)).not.to.exist;
  });

  it('does not fetch SSO configuration without the feature and admin access, and restores incomplete reads', async () => {
    let enabled = false,
      allowed = false,
      status = 503;
    serve = ({ pathname }) => {
      if (pathname.endsWith('/features'))
        return json({ features: { enterprise_sso: enabled } });
      if (pathname.endsWith('/me'))
        return json({
          account_id: 'one',
          is_account_owner: allowed,
          permissions: [],
        });
      if (pathname.endsWith('/policy')) return json({ enforce: false }, status);
      return json([]);
    };
    const mount = async () => {
      invalidateApiCaches();
      const root = (await fixture(html`<sso-settings></sso-settings>`))
        .shadowRoot!;
      await waitUntil(() => !root.querySelector('sl-skeleton'));
      return root;
    };
    expect((await mount()).textContent).to.contain('See plans');
    enabled = true;
    expect((await mount()).textContent).to.contain('Only account owners');
    expect(requests.some((r) => r.pathname.includes('/sso/'))).to.equal(false);
    allowed = true;
    const root = await mount();
    expect(root.textContent).to.contain('could not be loaded');
    status = 200;
    click(root, 'sl-button', 'Refresh settings');
    await waitUntil(() => root.textContent?.includes('Optional sign-in'));
    scope('next');
    await tick();
    expect(root.textContent).not.to.contain('Optional sign-in');
    expect(root.querySelector('sl-input')).not.to.exist;
  });

  it('restores a read-only subscription after a failed billing read and clears it on a scope change', async () => {
    let enabled = false,
      status = 503;
    const plan = { name: 'Workspace plan', id: 'team', features: {} };
    serve = ({ pathname }) => {
      if (pathname.endsWith('/features'))
        return json({ features: { billing: enabled } });
      if (pathname.endsWith('/plan-change-options'))
        return json(
          {
            plans: [],
            can_manage_billing: false,
            current_plan: plan,
            current_subscription: null,
          },
          status
        );
      if (pathname.endsWith('/summary'))
        return json(
          {
            subscription: null,
            plan,
            trial: { is_trialing: false },
            hosted_models: {
              models: [],
              current_usage_usd: 0,
              remaining_limit_usd: 0,
            },
            seats: {
              active_users: 1,
              included_users: 1,
              over_included: false,
              seat_addon: null,
            },
          },
          status
        );
      return json({ pricing: { plans: [] } });
    };
    const off = (await fixture(html`<plan-view></plan-view>`)).shadowRoot!;
    await waitUntil(() => !off.querySelector('sl-skeleton'));
    expect(requests.some((r) => r.pathname.includes('/billing/'))).to.equal(
      false
    );
    enabled = true;
    invalidateApiCaches();
    const root = (await fixture(html`<plan-view></plan-view>`)).shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-testid=plan-error]'));
    expect(root.querySelector('billing-subscription-details')).not.to.exist;
    status = 200;
    click(root, 'sl-button', 'Retry');
    await waitUntil(() => root.textContent?.includes('Workspace plan'));
    expect(
      (
        root.querySelector('billing-subscription-details') as HTMLElement & {
          canManageBilling: boolean;
        }
      ).canManageBilling
    ).to.equal(false);
    scope('next');
    await tick();
    expect(root.textContent).not.to.contain('Workspace plan');
    expect(root.querySelector('billing-subscription-details')).not.to.exist;
  });

  it('keeps individual setup reachable, then pages managed seats beyond 200 and handles a late count', async () => {
    let status = 403;
    const delayed = later();
    serve = ({ pathname, searchParams: q }) => {
      if (pathname.endsWith('/features')) return json({ features: {} });
      if (pathname.endsWith('/claude-org-connections'))
        return json(
          [
            {
              id: 'organization',
              name: 'Managed workspace',
              enabled: true,
              auto_invite: false,
              allowed_email_domains: [],
              claude_organization_uuid: hookId,
            },
          ],
          status
        );
      if (pathname.endsWith('/managed-settings'))
        return json({
          tool_governance_settings: {},
          managed_settings: {},
          hooks_block: {},
          notes: [],
        });
      if (pathname.endsWith('/seats')) {
        if (q.has('count_only')) return delayed.promise;
        return json(
          page(q, 207).map((i) => ({
            id: String(i).padStart(64, '0'),
            email: i === 206 ? 'seat@example.com' : null,
            identity_state: 'verified',
            linked_user_id: i === 206 ? null : 'member-' + i,
            first_seen_at: '2026-01-01T00:00:00Z',
            last_seen_at: '2026-01-01T00:00:00Z',
          }))
        );
      }
      return json([]);
    };
    const denied = (
      await fixture(html`<claude-organization-view></claude-organization-view>`)
    ).shadowRoot!;
    await waitUntil(() => !!denied.querySelector('[data-state=denied] a'));
    expect(requests.some((r) => r.pathname.endsWith('/seats'))).to.equal(false);
    status = 503;
    const root = (
      await fixture(html`<claude-organization-view></claude-organization-view>`)
    ).shadowRoot!;
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    status = 200;
    click(root, 'sl-button', 'Retry');
    await waitUntil(() => !!root.querySelector('claude-org-seats'));
    const seats = root.querySelector('claude-org-seats')!.shadowRoot!;
    await waitUntil(() => !!windowRoot(seats)?.querySelector('.more'));
    delayed.finish(json({ matched: 207, total: 207 }));
    await waitUntil(() => seats.textContent?.includes('50 of 207'));
    for (const n of [100, 150, 200, 207]) {
      click(windowRoot(seats)!, 'button', 'Load more');
      await waitUntil(() => seats.textContent?.includes(n + ' of 207'));
    }
    await waitUntil(
      () => !!windowRoot(seats)?.querySelector('a[href$="member-207"]')
    );
    const invite = windowRoot(seats)!.querySelector('sl-button');
    expect(invite?.textContent?.trim()).to.equal('Invite');
    expect(invite?.disabled).to.equal(false);
    expect(seats.querySelector('sl-switch')!.checked).to.equal(false);
    expect(
      requests.filter((r) => r.pathname.endsWith('/seat-invitations'))
    ).to.have.length(1);
    scope('next');
    await tick();
    expect(root.textContent).not.to.contain('Managed workspace');
    expect(root.querySelector('claude-org-seats')).not.to.exist;
  });

  it('filters notification destinations on the server and keeps email when chat disappears', async () => {
    let status = 200;
    serve = ({ pathname, searchParams: q }) => {
      if (pathname.endsWith('/features'))
        return json({ features: { chat_connections: true } });
      if (pathname.endsWith('/chat/connections')) {
        expect(q.get('visibility')).to.equal('notifications');
        if (q.has('count_only'))
          return json({ matched: 57, total: 57 }, status);
        return json(
          {
            connections: page(q).map((i) => ({
              ...workspace(i),
              linked: true,
            })),
          },
          status
        );
      }
      return json({
        enable_email: true,
        mobile_device_tokens: [],
        preferred_channels: ['email'],
      });
    };
    const root = (
      await fixture(
        html`<notification-preferences-view></notification-preferences-view>`
      )
    ).shadowRoot!;
    await waitUntil(() => !!windowRoot(root)?.querySelector('.more'));
    click(windowRoot(root)!, 'button', 'Load more');
    await waitUntil(() =>
      windowRoot(root)?.textContent?.includes('Workspace 57')
    );
    status = 404;
    click(windowRoot(root)!, 'sl-button', 'Refresh delivery status');
    await waitUntil(() => !windowRoot(root));
    expect(root.textContent).to.contain('Email');
    scope('next');
    await tick();
    expect(root.querySelector('settings-window')).not.to.exist;
  });

  it('ignores a late private transcript after switching accounts', async () => {
    const slow = later();
    serve = () => slow.promise;
    const root = (
      await fixture(
        html`<support-conversation-view></support-conversation-view>`
      )
    ).shadowRoot!;
    await waitUntil(() => requests.length === 1);
    scope('next');
    slow.finish(
      json({
        page: 'Former workspace',
        messages: [{ sequence: 1, text: 'Previous message' }],
        delivery_jobs: [],
      })
    );
    await tick();
    expect(root.textContent).not.to.contain('Previous message');
    expect(root.querySelector('sl-button')).not.to.exist;
    expect(root.querySelector('[role=alert]')).to.exist;
  });

  for (const [view, route] of [
    [html`<subaccounts-view></subaccounts-view>`, '/subaccounts'],
    [html`<sso-settings></sso-settings>`, '/sso/policy'],
    [html`<plan-view></plan-view>`, '/billing/plan-change-options'],
    [
      html`<claude-organization-view></claude-organization-view>`,
      '/claude-org-connections',
    ],
  ] as const) {
    it('discards the previous account response for ' + route, async () => {
      const slow = later();
      serve = ({ pathname }) => {
        if (pathname.endsWith('/features'))
          return json({ features: { enterprise_sso: true, billing: true } });
        if (pathname.endsWith('/me'))
          return json({ account_id: 'one', is_account_owner: true });
        if (pathname.endsWith(route)) return slow.promise;
        return json(null);
      };
      const root = (await fixture(view)).shadowRoot!;
      await waitUntil(() => requests.some((r) => r.pathname.endsWith(route)));
      const count = requests.length;
      scope('next');
      const old = {
        name: 'Former workspace',
        id: 'old',
        tags: {},
        allowed_email_domains: [],
      };
      slow.finish(
        json(
          route.endsWith('/subaccounts')
            ? { items: [old] }
            : route.endsWith('/policy')
              ? { enforce: true }
              : route.includes('/billing/')
                ? { current_plan: old, plans: [] }
                : [old]
        )
      );
      await tick();
      expect(root.textContent).not.to.contain('Former workspace');
      expect(root.textContent).not.to.contain('Required on verified domains');
      expect(requests).to.have.length(count);
    });
  }

  it('only loads authorized setup choices after expansion and reaches eligible agents past two pages', async () => {
    serve = ({ pathname, searchParams: q }) => {
      if (q.has('count_only')) return json({ matched: 1, total: 1 });
      if (pathname.endsWith('/connections'))
        return json({
          can_manage: true,
          connections: [{ ...workspace(1), provider: 'slack' }],
        });
      if (pathname.endsWith('/lookup'))
        return json([{ id: 'flow', name: 'Review', chat_alias: 'review' }]);
      if (pathname.endsWith('/presets'))
        return json([{ id: 'relay', slug: 'ask-agent', name: 'Ask an agent' }]);
      if (pathname.endsWith('/agents')) {
        const from = Number(q.get('offset') ?? 0);
        const items = Array.from(
          { length: Math.min(50, 101 - from) },
          (_, i) => ({
            id: 'device-' + (from + i + 1),
            control_enabled: from + i === 100,
            control_capabilities: ['send_text_prompt'],
          })
        );
        return json({ items, total: 101 });
      }
      return json([], 404);
    };
    const root = (
      await fixture(html`<chat-connections-view></chat-connections-view>`)
    ).shadowRoot!;
    await waitUntil(() => !!windowRoot(root)?.querySelector('summary'));
    expect(requests.some((r) => r.pathname.endsWith('/agents'))).to.be.false;
    const table = windowRoot(root)!;
    table.querySelector('summary')!.click();
    await waitUntil(() => table.textContent?.includes('Load more agents'));
    expect(table.querySelector('[data-field=default-flow]')).to.exist;
    for (const n of [50, 100]) {
      click(table, 'sl-button', 'Load more agents');
      await waitUntil(() =>
        requests.some((r) => r.searchParams.get('offset') === String(n))
      );
      await tick();
    }
    expect(table.textContent).to.contain('device-101');
    expect(table.textContent).not.to.contain('Load more agents');
    expect(table.querySelector('sl-option[value="device-1"]')).not.to.exist;
  });

  it('shows provider coverage even with no seats and no manage permission', async () => {
    serve = ({ pathname }) => {
      if (pathname.endsWith('/me')) return json({ permissions: ['view_cost'] });
      if (pathname.endsWith('/count')) return json({ matched: 0, total: 0 });
      return json({
        subscriptions: [],
        provider_subscriptions: [],
        providers: [
          {
            label: 'Provider',
            tracked: false,
            note: 'No routed usage available.',
          },
        ],
      });
    };
    const root = (
      await fixture(html`<subscriptions-view></subscriptions-view>`)
    ).shadowRoot!;
    await waitUntil(() =>
      root.textContent?.includes('No routed usage available.')
    );
    expect(root.textContent).to.contain('No subscription logins yet');
    expect(root.querySelector('[data-merge-seat]')).not.to.exist;
  });

  it('ignores a late continuation after a lost operator grant and recovers a transient error', async () => {
    let status = 503;
    const delayed = later();
    serve = ({ searchParams: q }) => {
      if (q.has('count_only')) return json({ messages: 55, delivery_jobs: 0 });
      if (q.has('cursor')) return delayed.promise;
      return json(
        {
          page: 'Workspace',
          messages: [{ sequence: 1, text: 'First note' }],
          delivery_jobs: [],
          next_cursor: 'continue',
        },
        status
      );
    };
    const root = (
      await fixture(
        html`<support-conversation-view></support-conversation-view>`
      )
    ).shadowRoot!;
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    status = 200;
    click(root, 'sl-button', 'Retry');
    await waitUntil(() => !!windowRoot(root)?.querySelector('.more'));
    click(windowRoot(root)!, 'button', 'Load more');
    await waitUntil(() => requests.some((r) => r.searchParams.has('cursor')));
    scope('next');
    delayed.finish(
      json({
        messages: [{ sequence: 2, text: 'Late note' }],
        delivery_jobs: [],
        next_cursor: null,
      })
    );
    await tick();
    expect(windowRoot(root)).not.to.exist;
    expect(root.querySelector('sl-button')).not.to.exist;
  });

  it('keeps paged hook lookup available when the optional directory goes away and drops late health', async () => {
    const slow = later();
    let status = 404;
    serve = ({ pathname, searchParams: q }) => {
      if (pathname.endsWith('/features'))
        return json({
          features: {
            anthropic_inference_hooks: true,
            anthropic_inference_hooks_list: true,
          },
        });
      if (pathname.endsWith('/me'))
        return json({ permissions: ['manage_policies'] });
      if (pathname.endsWith('/health')) return slow.promise;
      if (pathname.endsWith('/' + hookId)) return json(hook);
      if (q.has('count_only')) return json({ matched: 57, total: 57 }, status);
      const cursor = q.get('cursor')?.slice(-3);
      return json(
        {
          items: page(new URLSearchParams({ cursor: cursor || '0' })).map(
            (i) => ({
              ...hook,
              integration_id: hookId.slice(0, -3) + String(i).padStart(3, '0'),
              expected_tenant_id: 'Tenant ' + i,
            })
          ),
        },
        status
      );
    };
    const fallback = (
      await fixture(html`<inference-hooks-view></inference-hooks-view>`)
    ).shadowRoot!;
    await waitUntil(
      () =>
        !!fallback.querySelector('[name=integration-id]') &&
        !windowRoot(fallback)
    );
    status = 200;
    const root = (
      await fixture(html`<inference-hooks-view></inference-hooks-view>`)
    ).shadowRoot!;
    await waitUntil(() => !!windowRoot(root)?.querySelector('.more'));
    click(windowRoot(root)!, 'button', 'Load more');
    await waitUntil(() => windowRoot(root)?.textContent?.includes('Tenant 51'));
    expect(
      requests.some((r) => r.searchParams.get('cursor')?.endsWith('050'))
    ).to.equal(true);
    const input = root.querySelector<HTMLInputElement>(
      '[name=integration-id]'
    )!;
    input.value = hookId;
    click(root, 'button', 'Load integration');
    await waitUntil(() => requests.some((r) => r.pathname.endsWith('/health')));
    scope('next');
    slow.finish(json({ integration_id: hookId, callback_count: 73 }));
    await tick();
    expect(root.querySelector('[aria-labelledby=health-title]')).not.to.exist;
    expect(root.querySelector('input')).not.to.exist;
  });

  it('restores a keyboard anchor on Back from a scoped hit while the refresh is pending', async () => {
    const slow = later();
    let pending = false;
    serve = ({ searchParams: q }) => {
      if (q.has('count_only')) return json({ matched: 57, total: 57 });
      return pending
        ? slow.promise
        : json({ connections: page(q).map(workspace), can_manage: false });
    };
    const view = html`<chat-connections-view></chat-connections-view>`;
    const first = await fixture(view);
    await waitUntil(
      () => !!windowRoot(first.shadowRoot!)?.querySelector('.more')
    );
    click(windowRoot(first.shadowRoot!)!, 'button', 'Load more');
    await waitUntil(
      () =>
        windowRoot(first.shadowRoot!)
          ?.activeElement?.closest('[data-id]')
          ?.getAttribute('data-id') === '51'
    );
    pending = true;
    first.remove();
    markHistoryTraversal(true);
    const back = await fixture(view);
    await waitUntil(
      () =>
        windowRoot(back.shadowRoot!)
          ?.activeElement?.closest('[data-id]')
          ?.getAttribute('data-id') === '51'
    );
    slow.finish(json({}, 503));
    await waitUntil(() =>
      back.shadowRoot?.textContent?.includes('Last checked')
    );
    expect(windowRoot(back.shadowRoot!)?.textContent).to.contain(
      'Workspace 51'
    );
  });
});
