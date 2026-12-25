import '../hierarchy/shared-resource-view';
import '../notification-preferences-view';
import '../support-conversation-view';
import './appearance-view';
import './profile-view';
import type { SharedResourceView } from '../hierarchy/shared-resource-view';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';
import { loadShoelaceTokens } from '../../../utils/test-shoelace-theme';
import { invalidateApiCaches } from '../../../api';
import { consolePage } from '../../../components/console-page';
import {
  navigationFoot,
  navigationTree,
  type NavAccess,
} from '../../../components/console-navigation';
import { findGroups, pageResults } from '../../../components/console-launchers';
import { ConsoleReadCache } from '../../../console-read-cache';
import { setConsoleSession } from '../../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../../utils/console-preferences';
import {
  resetKillSwitchStore,
  setKillSwitchStatus,
} from '../../../services/kill-switch-store';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import '../../../components/issue-key';
import type { IssueKey } from '../../../components/issue-key';
import './emergency-view';
import './security-view';
import './api-keys-view';
import './api-key-view';
import type { ApiKeysView } from './api-keys-view';
import { keyFacts } from './key-facts';
import type { ApiKey } from '../../../types';

function access(admin: boolean): NavAccess {
  return {
    can: () => admin,
    feature: () => admin,
    capability: () => admin,
    superuser: false,
    ciSetup: false,
    fleetAllowed: false,
  };
}

function response(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

describe('Settings in the new console', () => {
  let cache: ConsoleReadCache;
  beforeEach(() => {
    invalidateApiCaches();
    resetKillSwitchStore();
    localStorage.setItem('accessToken', 'synthetic');
    setNewConsoleForTest(true);
    cache = new ConsoleReadCache({
      person: 'member',
      effectivePerson: 'member',
      account: 'account',
      scope: 'account',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
  });
  afterEach(() => {
    setConsoleSession(null);
    resetConfirmDialogForTests();
    resetKillSwitchStore();
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    sinon.restore();
    invalidateApiCaches();
  });

  it('orders all three groups and resolves a member to Personal', () => {
    const page = (name: string) =>
      consolePage('/console/settings/' + name, '', access(true));
    expect(page('personal').tabs.map((tab) => tab.label)).to.eql([
      'Account',
      'Integrations',
      'Personal',
    ]);
    expect(page('account').sections?.map((item) => item.label)).to.eql([
      'Account',
      'Plan',
      'Subscriptions',
      'Claude organization',
      'Sub-accounts',
      'Single sign-on',
    ]);
    expect(page('integrations').sections?.map((item) => item.label)).to.eql([
      'API keys',
      'Webhooks',
      'Chat',
      'Inference hooks',
    ]);
    expect(page('personal').sections?.map((item) => item.label)).to.eql([
      'Profile',
      'My access',
      'Security',
      'Appearance',
      'Notifications',
    ]);
    expect(page('personal').section).to.equal(undefined);
    expect(
      navigationFoot(access(false)).find((item) => item.id === 'settings')?.href
    ).to.equal('/console/settings/personal');
    expect(
      consolePage(
        '/console/settings/integrations',
        '',
        access(false)
      ).sections?.map((item) => item.label)
    ).to.eql(['API keys']);
  });

  it('describes My access without loading grants on the Personal landing', async () => {
    const original = location.href;
    try {
      history.replaceState(null, '', '/console/settings/personal');
      const fetch = sinon
        .stub(window, 'fetch')
        .callsFake(async () => response({}));
      const page = consolePage(location.pathname, '', access(false));
      const host = await fixture(
        html`<div .pageNavigation=${page}><profile-view></profile-view></div>`
      );
      const row = host
        .querySelector('profile-view')!
        .shadowRoot!.querySelector(
          'a[href="/console/settings/personal/access"]'
        )!;
      expect(row.textContent).to.contain(
        'Roles, teams, permissions and caller rules'
      );
      expect(row.querySelector('sl-badge')?.textContent).to.contain(
        'Read only'
      );
      expect(row.querySelector('sl-skeleton')).not.to.exist;
      expect(fetch.calledWithMatch(sinon.match(/users\/me\/access/))).to.be
        .false;
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('returns the Security summary first even with a similarly named agent', () => {
    const member = access(false);
    const pages = pageResults(
      navigationTree(member),
      navigationFoot(member),
      member
    );
    const groups = findGroups(
      ' Ｓecurity ',
      pages,
      [],
      [
        {
          kind: 'object',
          id: 'agent:1',
          label: 'Security',
          icon: 'robot',
          detail: 'Agent',
          href: '/console/agents/1',
        },
      ]
    );
    expect(groups[0].results[0].href).to.equal(
      '/console/settings/personal/security'
    );
    expect(groups[0].results.map((result) => result.href)).to.eql([
      '/console/settings/personal/security',
      '/console/agents/1',
    ]);
    expect(
      groups
        .flatMap((group) => group.results)
        .filter((row) => row.href === '/console/settings/personal/security')
    ).to.have.length(1);
  });

  it('keeps three independent security facts when devices fail and SSO is restricted', async () => {
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('api-keys/count')) return response({ active: 4 });
      if (url.includes('/mfa/status')) return response({ totp_enabled: false });
      if (url.includes('/users/me') || url.includes('/auth/me'))
        return response({ permissions: [], account_id: 'account' });
      return response({}, 503);
    });
    const el = await fixture(html`<security-view></security-view>`);
    const summary = () =>
      el.shadowRoot?.querySelector('[aria-label="Security summary"]');
    await waitUntil(() => summary()?.textContent?.includes('4 active'));
    expect(summary()?.textContent).to.contain('Second factor');
    expect(summary()?.textContent).to.contain('Single sign-on');
    expect(summary()?.querySelector('a[href*="api-keys"]')).to.exist;
    expect(summary()?.querySelector('a[href*="second-factor"]')).to.exist;
  });

  it('says Browser sign-in needed for a session that is not a browser sign-in', async () => {
    localStorage.setItem('accessToken', 'synthetic-access');
    localStorage.setItem('refreshToken', 'synthetic-refresh');
    const calls: string[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      calls.push(url);
      if (url.includes('api-keys/count')) return response({ active: 2 });
      if (url.includes('/mfa/status'))
        return response(
          {
            detail: {
              code: 'console_session_required',
              message:
                'Sign in to the console in a browser to manage your second factor.',
            },
          },
          403
        );
      if (url.includes('/users/me') || url.includes('/auth/me'))
        return response({ permissions: [], account_id: 'account' });
      return response({}, 503);
    });
    const el = await fixture(html`<security-view></security-view>`);
    const root = el.shadowRoot!;
    const summary = () => root.querySelector('[aria-label="Security summary"]');
    await waitUntil(() =>
      summary()?.textContent?.includes('Browser sign-in needed')
    );
    await waitUntil(() => summary()?.textContent?.includes('2 active'));
    // The row is not a link; the other two rows still show their states.
    expect(summary()?.querySelector('a[href*="second-factor"]')).to.equal(null);
    expect(summary()?.querySelector('a[href*="api-keys"]')).to.exist;
    await waitUntil(() => summary()?.textContent?.includes('Restricted'));
    // The second factor card shows one sentence and no controls.
    const card = root.querySelector('mfa-card')!;
    await waitUntil(() =>
      card.shadowRoot?.textContent?.includes(
        'Sign in to the console in a browser to change your second factor.'
      )
    );
    expect(card.shadowRoot!.querySelectorAll('sl-button')).to.have.length(0);
    // The person stays signed in: no refresh was tried.
    expect(calls.some((url) => url.includes('/refresh'))).to.equal(false);
    expect(localStorage.getItem('accessToken')).to.equal('synthetic-access');
    expect(window.location.pathname).not.to.contain('login');
    localStorage.removeItem('accessToken');
    localStorage.removeItem('refreshToken');
  });

  it('shows sign-on as Unavailable without a link when the plugin is off', async () => {
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('api-keys/count')) return response({ active: 1 });
      if (url.includes('/mfa/status')) return response({ totp_enabled: true });
      if (url.includes('/features'))
        return response({ plugins: [], features: { enterprise_sso: false } });
      if (url.includes('/users/me') || url.includes('/auth/me'))
        return response({
          permissions: ['manage_account'],
          account_id: 'account',
        });
      return response({}, 503);
    });
    const el = await fixture(html`<security-view></security-view>`);
    const summary = () =>
      el.shadowRoot?.querySelector('[aria-label="Security summary"]');
    await waitUntil(() => summary()?.textContent?.includes('Unavailable'));
    await waitUntil(() => summary()?.textContent?.includes('1 active'));
    expect(summary()?.querySelector('a[href*="tab=sso"]')).to.equal(null);
    expect(summary()?.querySelector('a[href*="second-factor"]')).to.exist;
    expect(summary()?.querySelector('a[href*="api-keys"]')).to.exist;
  });

  it('keeps column and density preferences on the windowed inventory', async () => {
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/inventory/count'))
        return response({ matched: 1, total: 1 });
      if (url.includes('/inventory?'))
        return response([
          {
            id: 'key',
            name: 'Example key',
            created_at: '2026-01-01T00:00:00Z',
          },
        ]);
      return response([]);
    });
    const view = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(
      () =>
        !!root
          .querySelector('api-key-inventory-list')
          ?.shadowRoot?.textContent?.includes('Example key')
    );
    const picker = root.querySelector('column-picker')!;
    const list = root.querySelector('api-key-inventory-list')!;
    const rowHeight = () =>
      list.shadowRoot!.querySelector('tr.data')!.getBoundingClientRect().height;
    const comfortable = rowHeight();
    picker.dispatchEvent(
      new CustomEvent('column-toggle', {
        detail: { id: 'expires', visible: false },
      })
    );
    picker.dispatchEvent(
      new CustomEvent('density-change', { detail: { density: 'compact' } })
    );
    await waitUntil(() => list.hasAttribute('compact'));
    expect(rowHeight()).to.be.lessThan(comfortable);
    expect(list.shadowRoot!.textContent).not.to.contain('Expires');
    expect(list.shadowRoot!.textContent).to.contain('Recent usage');
    picker.dispatchEvent(new CustomEvent('columns-reset'));
    await waitUntil(() => !!list.shadowRoot!.textContent?.includes('Expires'));
    view.table.setDensity('comfortable');
  });

  it('keeps Select all keys, row boxes and Show all on the windowed inventory', async () => {
    const urls: string[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      urls.push(url);
      if (url.includes('/inventory/count'))
        return response({ matched: 2, total: 2 });
      if (url.includes('/inventory?'))
        return response([
          { id: 'k1', name: 'First key', created_at: '2026-01-01T00:00:00Z' },
          { id: 'k2', name: 'Second key', created_at: '2026-01-02T00:00:00Z' },
        ]);
      return response([]);
    });
    const view = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    const root = view.shadowRoot!;
    const list = () => root.querySelector('api-key-inventory-list')!;
    await waitUntil(() =>
      list()?.shadowRoot?.textContent?.includes('Second key')
    );
    const boxes = () => [
      ...list().shadowRoot!.querySelectorAll<HTMLInputElement>(
        '[data-key-pick] input'
      ),
    ];
    expect(boxes().map((b) => b.getAttribute('aria-label'))).to.deep.equal([
      'Select First key',
      'Select Second key',
    ]);
    boxes()[0].click();
    await view.updateComplete;
    expect(view.selection.count).to.equal(1);
    const all = root.querySelector<HTMLInputElement>('[data-select-all]')!;
    expect(all.closest('label')!.textContent).to.contain('Select all keys');
    all.click();
    await view.updateComplete;
    expect(view.selection.count).to.equal(2);
    expect(root.textContent).to.contain('Revoke selected');
    const reads = urls.length;
    const show = root.querySelector<HTMLButtonElement>(
      '[data-show-all] button'
    )!;
    expect(show.textContent!.trim()).to.equal('Show all');
    show.click();
    await waitUntil(() => urls.length > reads);
    expect(urls.slice(reads).some((u) => u.includes('state=all'))).to.be.true;
  });

  it('limits key selection to loaded active rows across pages and filters', async () => {
    const keys = Array.from({ length: 51 }, (_, i) => ({
      id: 'key-' + i,
      name: 'Example key ' + i,
      created_at: '2026-01-01T00:00:00Z',
    }));
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/inventory/count'))
        return response({ matched: 51, total: 52 });
      if (!url.pathname.endsWith('/inventory')) return response([]);
      if (url.searchParams.get('state') === 'all')
        return response([
          keys[0],
          { ...keys[1], activity_status: 'revoked' },
          { ...keys[2], expires_at: '2000-01-01T00:00:00Z' },
        ]);
      if (url.searchParams.get('offset') === '50')
        return response(keys.slice(50));
      const first = response(keys.slice(0, 50));
      first.headers.set('X-Next-Cursor', '50');
      return first;
    });
    const view = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    const root = view.shadowRoot!;
    const all = () =>
      root.querySelector<HTMLInputElement>('[data-select-all]')!;
    await waitUntil(() => !!all());
    expect(all().labels![0].textContent!.trim()).to.equal(
      'Select all loaded keys'
    );
    const viewport = { width: window.innerWidth, height: window.innerHeight };
    try {
      await loadShoelaceTokens();
      await setViewport({ width: 390, height: 844 });
      const search =
        root.querySelector<HTMLInputElement>('input[type=search]')!;
      const state = root.querySelector('select')!;
      const toolbar = search.closest('.settings-controls')!;
      const box = search.getBoundingClientRect();
      expect(box.width).to.be.greaterThan(150);
      expect(state.getBoundingClientRect().top).to.equal(box.top);
      expect(all().labels![0].getBoundingClientRect().top).to.be.at.least(
        box.bottom
      );
      expect(toolbar.scrollWidth).to.equal(toolbar.clientWidth);
    } finally {
      await setViewport(viewport);
    }
    all().click();
    await view.updateComplete;
    expect(view.selection.count).to.equal(50);
    root
      .querySelector('api-key-inventory-list')!
      .dispatchEvent(new Event('load-more'));
    await waitUntil(() => view.selection.order.length === 51);
    expect(view.selection.count).to.equal(50);
    expect(all().indeterminate).to.be.true;
    root.querySelector<HTMLButtonElement>('[data-show-all] button')!.click();
    await waitUntil(() => view.selection.order.length === 1);
    expect(view.selection.count).to.equal(0);
    expect(all().labels![0].textContent!.trim()).to.equal(
      'Select all loaded active keys'
    );
    all().click();
    expect(view.selection.selectedIds).to.deep.equal(['key-0']);
  });

  it('drops key material and historical device credentials before caching', () => {
    const fact = keyFacts({
      id: 'id',
      key: 'sensitive',
      key_prefix: 'Ab3dEf6hIj9k',
      scopes: [{ device_token: 'private' }, 'mcp:read'],
      runtime_principal_name: 'restricted',
    } as unknown as ApiKey);
    expect(fact.scopes).to.eql(['mcp:read']);
    // The server calls the start of a key safe to show.
    expect(fact.key_prefix).to.equal('Ab3dEf6hIj9k');
    expect(JSON.stringify(fact)).not.to.match(/sensitive|private|restricted/);
  });

  it('separates review and one-time disclosure, then clears the dialog on scope loss', async () => {
    const requests: string[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (!String(input).includes('api-keys/')) return response({});
      requests.push(String(input).split('/').pop()!);
      expect(init?.cache).to.equal('no-store');
      const body = JSON.parse(String(init?.body));
      expect(body.access).to.equal('read');
      expect(body.days).to.equal(30);
      if (requests.length === 1) return response({ handle: 'reviewed' });
      expect(body.handle).to.equal('reviewed');
      return response({ key: 'synthetic-secret', id: 'id' });
    });
    const el = await fixture<IssueKey>(html`<issue-key></issue-key>`);
    el.show();
    await el.updateComplete;
    const root = el.shadowRoot!;
    const name = root.querySelector('sl-input')!;
    name.value = 'Reader';
    name.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    const submit = () =>
      root
        .querySelector<HTMLElement>('sl-button[slot=footer][variant=primary]')!
        .click();
    submit();
    await waitUntil(
      () =>
        root.textContent?.includes('Review these limits') ||
        !!root.querySelector('[role=alert]')
    );
    expect(root.querySelector('[role=alert]')?.textContent).to.be.undefined;
    expect(root.textContent).not.to.contain('synthetic-secret');
    submit();
    await waitUntil(() => root.textContent?.includes('synthetic-secret'));
    expect(requests).to.eql(['review', 'reveal']);
    expect(location.href).not.to.contain('synthetic-secret');
    cache.dispose();
    await el.updateComplete;
    expect(root.textContent).not.to.contain('synthetic-secret');
    expect(root.querySelector('sl-copy-button')).not.to.exist;
  });

  it('previews 30-day example calls for the reviewed caller before a tool key is issued', async () => {
    const samples: unknown[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/effective-access/samples')) {
        samples.push(JSON.parse(String(init?.body)));
        return response({
          samples: [
            {
              tool_id: 'server/list_items',
              tool_name: 'list_items',
              server_name: 'Example server',
              reason: 'recent',
              read_only: true,
              preview: {
                outcome: 'allowed',
                scope: 'proposed',
                controlling: null,
                stages: [],
                assignments: [],
                credential: { upstream: { mode: 'none', auth_type: 'none' } },
                approval_route: null,
                unknowns: [],
                signin: [],
                if_signed_in: null,
              },
            },
          ],
        });
      }
      if (url.includes('api-keys/')) throw new Error('no key may be issued');
      return response([]);
    });
    const el = await fixture<IssueKey>(html`<issue-key></issue-key>`);
    el.show();
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(root.querySelector('what-this-allows')).not.to.exist;
    const scope = root.querySelector<HTMLSelectElement>(
      'sl-select[label=Access]'
    )!;
    scope.value = 'write';
    scope.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    const block = root.querySelector('what-this-allows');
    expect(block).to.exist;
    await waitUntil(() => samples.length === 1);
    expect(samples[0]).to.eql({
      subject: { kind: 'member', id: 'member' },
      key_binding: true,
    });
    await waitUntil(
      () =>
        !!block!.shadowRoot?.querySelector('li[data-tool="server/list_items"]')
    );
    expect(block!.shadowRoot!.textContent).not.to.contain('Test a call');
    expect(block!.shadowRoot!.textContent).to.contain('Proposed');
    el.sets = [
      {
        id: 'limited',
        enabled: true,
        name: 'Limited',
        slug: 'limited',
        description: '',
        members: [],
        include_builtins: false,
        bound_callers: [],
      },
    ];
    await el.updateComplete;
    const set = root.querySelector<HTMLSelectElement>(
      'sl-select[label="Tool set"]'
    )!;
    set.value = 'limited';
    set.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => samples.length === 2);
    expect(samples[1]).to.eql({
      subject: { kind: 'member', id: 'member' },
      tool_set_id: 'limited',
      assign: true,
      key_binding: true,
    });
    scope.value = 'read';
    scope.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(root.querySelector('what-this-allows')).not.to.exist;
    expect(root.textContent).to.contain('Read access covers discovery only.');
    expect(samples).to.have.length(2);
  });

  it('discards a saved result returned for a proposed key', async () => {
    sinon.stub(window, 'fetch').callsFake(async () =>
      response({
        samples: [
          {
            tool_id: 'server/list_items',
            preview: { scope: 'saved', outcome: 'allowed' },
          },
        ],
      })
    );
    const el = await fixture<IssueKey>(html`<issue-key></issue-key>`);
    el.show();
    await el.updateComplete;
    const scope = el.shadowRoot!.querySelector<HTMLSelectElement>(
      'sl-select[label=Access]'
    )!;
    scope.value = 'write';
    scope.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    const block = el.shadowRoot!.querySelector('what-this-allows')!.shadowRoot!;
    await waitUntil(() => !!block.querySelector('[role=alert]'));
    expect(block.querySelector('li[data-tool]')).to.equal(null);
    cache.dispose();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('what-this-allows')).to.equal(null);
  });

  it('returns focus to Create API key after Escape', async () => {
    sinon.stub(window, 'fetch').callsFake(async () => response([]));
    // The opener sits in a shadow root, as on the API keys page.
    const host = await fixture<HTMLDivElement>(html`<div></div>`);
    const shadow = host.attachShadow({ mode: 'open' });
    shadow.innerHTML =
      '<button id="opener">Create API key</button><issue-key></issue-key>';
    const opener = shadow.querySelector<HTMLButtonElement>('#opener')!;
    const el = shadow.querySelector<IssueKey>('issue-key')!;
    opener.focus();
    el.show();
    await el.updateComplete;
    const dialog = el.shadowRoot!.querySelector('sl-dialog')!;
    await waitUntil(() => dialog.hasAttribute('open'));
    // Focus moves into the dialog, as it does for a person.
    el.shadowRoot!.querySelector<HTMLElement>('sl-input')!.focus();
    await waitUntil(() => shadow.activeElement !== opener);
    dialog.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
    );
    (dialog as unknown as { hide(): Promise<void> }).hide();
    await waitUntil(() => shadow.activeElement === opener, '', {
      timeout: 3000,
    });
  });

  it('uses the issued key alone for saved examples and drops them on access loss', async () => {
    const calls: unknown[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = String(input);
      if (path.endsWith('/api-keys/sample'))
        return response({
          id: 'sample',
          name: 'Tool calls',
          created_at: '2026-01-02T03:04:05Z',
          scopes: ['mcp:read', 'mcp:write'],
          tool_set_id: 'limited',
        });
      if (path.endsWith('/sample/governance')) return response({ config: {} });
      if (path.includes('/budget/directory'))
        return response({ items: [], matched: 0, total: 0, next_cursor: null });
      if (path.includes('/gateway-usage/summary')) return response(null);
      if (path.endsWith('/effective-access/samples')) {
        calls.push(JSON.parse(String(init?.body)));
        return response({ samples: [] });
      }
      if (path.endsWith('/features')) return response({ features: {} });
      return response([]);
    });
    const el = await fixture(
      html`<api-key-view
        .location=${{ params: { keyId: 'sample' } }}
      ></api-key-view>`
    );
    await waitUntil(() => calls.length > 0);
    expect(calls).to.eql([{ subject: { kind: 'key', id: 'sample' } }]);
    const block = el.shadowRoot!.querySelector('what-this-allows')!;
    await waitUntil(
      () => !!block.shadowRoot?.querySelector('effective-access-preview')
    );
    expect(block.shadowRoot!.textContent).to.contain('Uses the saved settings');
    cache.dispose();
    await waitUntil(() => !el.shadowRoot!.querySelector('what-this-allows'));
  });

  for (const [label, scopes, admin, status, samples] of [
    ['personal', [], true, 'Check tool rules', true],
    ['wildcard', ['*'], true, 'Check tool rules', true],
    [
      'wildcard with discovery',
      ['*', 'mcp:read'],
      true,
      'Check tool rules',
      true,
    ],
    ['write only', ['mcp:write'], true, 'Check tool rules', true],
    ['discovery', ['mcp:read'], true, 'Discovery only', false],
    ['unrelated scope', ['flow:trigger'], true, 'Blocked', false],
    [
      'legacy metadata',
      [{ device_token: 'private' }],
      true,
      'Check tool rules',
      true,
    ],
    ['non-admin', [], false, 'Check tool rules', false],
    ['expired', ['*'], true, 'Blocked', false],
    ['revoked', [], true, 'Blocked', false],
  ] as const) {
    it(`explains tool calls and gates examples for a ${label} key`, async () => {
      setConsoleSession({
        enabled: true,
        permissions: admin ? ['manage_account'] : [],
        cache,
      });
      const calls: unknown[] = [];
      sinon.stub(window, 'fetch').callsFake(async (input, init) => {
        const path = String(input);
        if (path.endsWith('/api-keys/example'))
          return response({
            id: 'example',
            name: 'Example key',
            created_at: '2026-01-02T03:04:05Z',
            activity_status: label === 'revoked' ? 'revoked' : 'active_now',
            expires_at: label === 'expired' ? '2026-02-01T00:00:00Z' : null,
            scopes,
          });
        if (path.endsWith('/example/governance'))
          return response({ config: {} });
        if (path.includes('/budget/'))
          return response({
            items: [],
            matched: 0,
            total: 0,
            next_cursor: null,
          });
        if (path.includes('/gateway-usage/summary')) return response(null);
        if (path.endsWith('/effective-access/samples')) {
          calls.push(JSON.parse(String(init?.body)));
          return response({ samples: [] });
        }
        if (path.endsWith('/features')) return response({ features: {} });
        return response([]);
      });
      const el = await fixture(
        html`<api-key-view
          .location=${{ params: { keyId: 'example' } }}
        ></api-key-view>`
      );
      const root = el.shadowRoot!;
      await waitUntil(
        () => calls.length || !!root.querySelector('[data-no-examples]')
      );
      const facts = [...root.querySelectorAll('.settings-row')].find(
        (row) => row.querySelector('strong')?.textContent === 'Tool calls'
      );
      expect(facts?.querySelector('span')?.textContent?.trim()).to.equal(
        status
      );
      expect(calls).to.deep.equal(
        samples ? [{ subject: { kind: 'key', id: 'example' } }] : []
      );
      expect(!!root.querySelector('what-this-allows')).to.equal(samples);
      if (!admin) expect(root.textContent).to.contain('account admins');
      if (samples) expect(root.textContent).not.to.contain('no tool access');
    });
  }

  it('explains missing examples, an unused observer and an unset budget on a key', async () => {
    const reads: string[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const path = String(input);
      reads.push(path);
      if (path.endsWith('/api-keys/plain'))
        return response({
          id: 'plain',
          name: 'Read only',
          created_at: '2026-01-02T03:04:05Z',
          scopes: ['mcp:read'],
        });
      if (path.endsWith('/plain/governance')) return response({ config: {} });
      if (path.includes('/budget/page'))
        return response({ items: [], next_cursor: null });
      if (path.includes('/budget/count'))
        return response({ matched: 0, total: 0 });
      if (path.includes('/gateway-usage/summary'))
        return response({ usage_by_session: [] });
      if (path.endsWith('/features')) return response({ features: {} });
      return response([]);
    });
    const el = await fixture(
      html`<api-key-view
        .location=${{ params: { keyId: 'plain' } }}
      ></api-key-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-no-examples]'));
    expect(root.querySelector('[data-no-examples]')!.textContent).to.contain(
      'this key has no tool access'
    );
    expect(reads.some((r) => r.endsWith('/effective-access/samples'))).to.be
      .false;
    await waitUntil(() => !!root.querySelector('[data-observer-empty]'));
    expect(root.querySelector('preloop-session-observer')).to.equal(null);
    const budgets = () =>
      root
        .querySelector('budget-policy-editor')
        ?.shadowRoot?.querySelector('budgets-view')?.shadowRoot?.textContent ??
      '';
    await waitUntil(() => budgets().includes('No budget is set here.'), '', {
      timeout: 3000,
    });
    expect(budgets()).not.to.contain('No budgets match these filters');
  });

  it('shows pending stops, starts with no selection and resumes only the reviewed gateway', async () => {
    const activated_at = '2026-01-02T03:04:05Z';
    let areas = ['gateway', 'tools', 'flows'];
    const requests: Record<string, unknown>[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (String(input).endsWith('/kill-switch/preview')) {
        return response({
          can_test_tools: false,
          samples: [
            {
              label: 'Model request',
              reason: 'gateway',
              before: 'blocked',
              preview: {
                scope: 'proposed',
                outcome: 'indeterminate',
                unknowns: [],
              },
            },
          ],
        });
      }
      if (String(input).endsWith('/deactivate')) {
        requests.push(JSON.parse(String(init?.body)));
        areas = ['tools', 'flows'];
      }
      return response({
        account_name: 'Example account',
        account_id: 'account',
        active: true,
        scopes: areas.map((scope) => ({
          scope,
          activated_at,
          stop_requested: 3,
          stop_confirmed: 2,
        })),
      });
    });
    const el = await fixture(html`<emergency-view></emergency-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => root.textContent?.includes('1 pending'));
    const controls = root.querySelectorAll('sl-checkbox');
    expect(controls.length).to.equal(3);
    expect([...controls].every((item) => !item.checked)).to.be.true;
    controls[0].dispatchEvent(new Event('sl-change'));
    await waitUntil(
      () => !!root.querySelector('sl-button[variant=primary]:not([disabled])')
    );
    root.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid=confirm-dialog-confirm]'
        );
    await waitUntil(() => !!confirm());
    expect(requests).to.have.length(0);
    confirm()!.click();
    await waitUntil(() => requests.length === 1);
    expect(requests[0]).to.deep.include({
      scopes: ['gateway'],
      expected_account_id: 'account',
      expected_activation: { gateway: activated_at },
    });
    await waitUntil(() => root.querySelectorAll('sl-checkbox').length === 2);
  });

  /** Three stopped areas and a comparison that answers as told. */
  function stoppedAccount(preview: () => Promise<Response>) {
    let areas = ['gateway', 'tools', 'flows'];
    const requests: { scopes: string[] }[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (String(input).endsWith('/kill-switch/preview')) return preview();
      if (String(input).endsWith('/deactivate')) {
        const body = JSON.parse(String(init?.body));
        requests.push(body);
        areas = areas.filter((area) => !body.scopes.includes(area));
      }
      return response({
        account_name: 'Example account',
        account_id: 'account',
        active: areas.length > 0,
        scopes: areas.map((scope) => ({
          scope,
          activated_at: '2026-01-02T03:04:05Z',
        })),
      });
    });
    return requests;
  }

  const recoveryDialog = () =>
    document.querySelector('confirm-dialog')?.shadowRoot;

  for (const [state, preview, words] of [
    [
      'fail',
      async () => response({}, 503),
      'example requests could not be compared',
    ],
    [
      'never answer',
      () => new Promise<Response>(() => undefined),
      'example requests are still being compared',
    ],
  ] as const) {
    it(`resumes a chosen area when the examples ${state}, saying what was not checked`, async () => {
      const requests = stoppedAccount(preview);
      const el = await fixture(html`<emergency-view></emergency-view>`);
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelectorAll('sl-checkbox').length === 3);
      root
        .querySelectorAll('sl-checkbox')[1]
        .dispatchEvent(new Event('sl-change'));
      await waitUntil(() =>
        root.querySelector('[data-unchecked]')?.textContent?.includes(words)
      );
      const resume = root.querySelector<HTMLElement>('[data-resume=selected]')!;
      expect(resume.hasAttribute('disabled')).to.equal(false);
      resume.click();
      await waitUntil(() =>
        Boolean(recoveryDialog()?.querySelector('sl-dialog[open]'))
      );
      expect(recoveryDialog()!.textContent).to.contain('Not checked:');
      expect(recoveryDialog()!.textContent).to.contain('Tools');
      expect(requests).to.have.length(0);
      recoveryDialog()!
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
        .click();
      await waitUntil(() => requests.length === 1);
      expect(requests[0].scopes).to.deep.equal(['tools']);
    });
  }

  it('resumes everything in one confirmed step and names what was not checked', async () => {
    const requests = stoppedAccount(async () => response({}, 503));
    const el = await fixture(html`<emergency-view></emergency-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => Boolean(root.querySelector('[data-resume=all]')));
    root.querySelector<HTMLElement>('[data-resume=all]')!.click();
    await waitUntil(() =>
      Boolean(recoveryDialog()?.querySelector('sl-dialog[open]'))
    );
    const asked = recoveryDialog()!.textContent!;
    for (const part of [
      'Not checked:',
      'Model gateway',
      'Tools',
      'Flow starts',
    ])
      expect(asked).to.contain(part);
    expect(asked).not.to.contain('Other stopped areas remain blocked');
    recoveryDialog()!
      .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
      .click();
    await waitUntil(() => requests.length === 1);
    expect(requests[0]).to.deep.include({
      scopes: ['gateway', 'tools', 'flows'],
      expected_account_id: 'account',
    });
    await waitUntil(() => root.textContent!.includes('All areas resumed.'));
  });

  it('offers no resume to someone who may not manage the stop', async () => {
    setConsoleSession({ enabled: true, permissions: ['view_cost'], cache });
    stoppedAccount(async () => response({}, 503));
    const el = await fixture(html`<emergency-view></emergency-view>`);
    await waitUntil(() => el.shadowRoot?.textContent?.includes('grant access'));
    expect(Boolean(el.shadowRoot!.querySelector('[data-resume]'))).to.equal(
      false
    );
  });

  it('returns keyboard focus to Stop everything after cancellation', async () => {
    setKillSwitchStatus({ active: false, scopes: [] });
    const el = await fixture(html`<emergency-view></emergency-view>`);
    const trigger = el.shadowRoot!.querySelector('sl-button')!;
    trigger.focus();
    trigger.click();
    const dialog = () => document.querySelector('confirm-dialog')?.shadowRoot;
    await waitUntil(() => !!dialog()?.querySelector('sl-dialog[open]'));
    const cancel = dialog()!.querySelector<HTMLElement>('.cancel')!;
    await waitUntil(() => dialog()?.activeElement === cancel);
    cancel.click();
    await waitUntil(() => el.shadowRoot!.activeElement === trigger);
  });

  it('clears recovery choices when a different stop replaces the first', async () => {
    sinon.stub(window, 'fetch').callsFake(async () => response({}, 503));
    const status = (operation_id: string) => ({
      account_id: 'account',
      active: true,
      scopes: [
        {
          scope: 'tools' as const,
          operation_id,
          activated_at: '2026-01-02T03:04:05Z',
          activated_by_username: null,
          activated_by_user_id: null,
          reason: null,
        },
      ],
    });
    setKillSwitchStatus(status('first'));
    const el = await fixture(html`<emergency-view></emergency-view>`);
    const checkbox = el.shadowRoot!.querySelector('sl-checkbox')!;
    checkbox.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => checkbox.checked);
    setKillSwitchStatus(status('second'));
    await waitUntil(() => !checkbox.checked);
  });

  it('clears an open shared resource when the grant scope is disposed', async () => {
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/auth/users/me'))
        return response({ account_id: 'account' });
      if (url.includes('/shared-resources/flow/sample'))
        return response({
          id: 'sample',
          kind: 'flow',
          name: 'Review route',
          shared_from: { account_id: 'parent', account_name: 'Parent' },
        });
      return response({}, 404);
    });
    const el = await fixture<SharedResourceView>(
      html`<shared-resource-view></shared-resource-view>`
    );
    el.onBeforeEnter({ params: { kind: 'flow', resourceId: 'sample' } });
    await waitUntil(() => el.shadowRoot?.textContent?.includes('Review route'));
    cache.dispose();
    await el.updateComplete;
    expect(el.shadowRoot?.textContent).not.to.contain('Review route');
    expect(el.shadowRoot?.textContent).to.contain('no longer shared');
  });

  it('never retries uncertain delivery and hides a transcript after a lost grant', async () => {
    let allowed = true;
    sinon.stub(window, 'fetch').callsFake(async () =>
      allowed
        ? response({
            page: 'Workspace',
            status: 'open',
            messages: [
              { role: 'Member', sequence: 1, text: 'Private message' },
            ],
            delivery_jobs: [{ id: 'one', status: 'uncertain' }],
          })
        : response({}, 403)
    );
    const el = await fixture(
      html`<support-conversation-view></support-conversation-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.textContent?.includes('Private message'));
    const click = (label: string) =>
      [...root.querySelectorAll('sl-button')]
        .find((button) => button.textContent?.trim() === label)!
        .click();
    click('Delivery');
    await waitUntil(() => root.textContent?.includes('uncertain'));
    expect(root.textContent).not.to.include('Retry delivery');
    click('Messages');
    allowed = false;
    click('Refresh');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).not.to.include('Private message');
  });

  it('keeps notification edits pending and saves only the changed channel without a device token', async () => {
    const writes: unknown[] = [];
    const data = {
      id: 'prefs',
      enable_email: true,
      enable_mobile_push: false,
      preferred_channel: 'email',
      mobile_device_tokens: [
        {
          token: 'private-device',
          platform: 'ios',
          registered_at: '2026-01-02T03:04:05Z',
        },
      ],
    };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (String(input).endsWith('/features'))
        return response({ features: {} });
      if (init?.method === 'PUT') {
        writes.push(JSON.parse(String(init.body)));
        return response({ ...data, enable_email: false });
      }
      return response(data);
    });
    const el = await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-switch'));
    const channel = root.querySelector('sl-switch')!;
    channel.checked = false;
    channel.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => root.textContent?.includes('Changes pending'));
    expect(writes).to.have.length(0);
    expect(root.textContent).not.to.include('private-device');
    root.querySelector<HTMLElement>('sl-button[slot=main-column]')!.click();
    await waitUntil(() => root.textContent?.includes('Notifications saved'));
    expect(writes).to.eql([{ enable_email: false }]);
  });

  it('offers no stop controls after permission loss', async () => {
    setConsoleSession({ enabled: true, permissions: ['view_cost'], cache });
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => response({ active: false, scopes: [] }));
    const el = await fixture(html`<emergency-view></emergency-view>`);
    await waitUntil(() => el.shadowRoot?.textContent?.includes('grant access'));
    expect(el.shadowRoot?.querySelector('sl-button')).not.to.exist;
  });
});
