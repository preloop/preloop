import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import { resetConfirmDialogForTests } from './confirm-dialog';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import '../views/authed/tools-view';
import type { ToolsView } from '../views/authed/tools-view';
import { rememberSetup, SETUP_RESUME } from './connection-setup-page';

const original = location.href;
const setup = '/console/tools?setup=mcp&setup_service=documents';
const diagnostic = 'Sign-in not completed. Client metadata document (CIMD).';
const pending = {
  id: 'documents',
  name: 'Documents',
  shared: false,
  status: 'error',
  auth_type: 'oauth',
  connection_mode: 'shared',
  sign_in_issue: 'cimd',
  tools: 0,
  no_rule: null,
  last_scan_at: null,
};
const retry = (root: ParentNode): HTMLAnchorElement | null =>
  root.querySelector('a[href*="setup_service="]');

describe('Provider sign-in in the server inventory', () => {
  let session: ConsoleSession;
  let view: ToolsView;
  let servers: Record<string, unknown>[];
  let tools: Record<string, unknown>[];
  let canManage: boolean | undefined;
  let lastError: string;
  let requests: string[];
  let denied: boolean;
  let countFailed: boolean;
  let self: string | null;
  let discovery: string;
  const host = (): ShadowRoot =>
    view.shadowRoot!.querySelector('server-inventory')!.shadowRoot!;
  const list = (): ShadowRoot =>
    host().querySelector('tool-directory-list')!.shadowRoot!;
  const setupBody = (): ShadowRoot | null | undefined =>
    view
      .shadowRoot!.querySelector('connection-setup-page')
      ?.shadowRoot?.querySelector('mcp-connection-setup')?.shadowRoot;
  const open = async (path = '/console/tools'): Promise<void> => {
    view?.remove();
    history.replaceState(null, '', path);
    view = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await view.updateComplete;
  };
  const detail = async (): Promise<void> => {
    await open('/console/tools?server=documents');
    await waitUntil(
      () => host().querySelector('h1')?.textContent?.trim() === 'Documents'
    );
  };

  beforeEach(() => {
    session = {
      enabled: true,
      permissions: [
        'view_tools',
        'view_mcp_servers',
        'edit_mcp_servers',
        'manage_mcp_servers',
      ],
      cache: new ConsoleReadCache({
        person: 'operator',
        effectivePerson: 'operator',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'test');
    servers = [pending];
    tools = [];
    canManage = true;
    lastError = diagnostic;
    denied = countFailed = false;
    self = 'disconnected';
    discovery = 'connected';
    requests = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const path = url.pathname.replace(/^\/api\/v1/, '');
      const p = url.searchParams;
      const method =
        init?.method || (input instanceof Request ? input.method : 'GET');
      // The page's own list of asked servers, not a read per row.
      if (method === 'GET' && path === '/server-requests')
        return Response.json({ items: [] });
      if (
        method !== 'GET' ||
        (url.protocol !== 'data:' && path !== '/console/me')
      )
        requests.push(method + ' ' + path);
      if (method !== 'GET') throw new Error('Unexpected write');
      if (path === '/mcp-servers/documents/catalog-entry')
        return Response.json({
          url: 'https://example.com/mcp',
          bearer_auth_note: 'API key',
          starter_rules: [],
        });
      if (path === '/mcp-servers/documents')
        return Response.json({
          ...servers[0],
          url: 'https://example.com/mcp',
          connection_state: discovery,
          member_connection_state: self,
        });
      if (path === '/upstream-connections') {
        if (p.get('server_id') !== 'documents')
          throw new Error('Unexpected member lookup');
        return Response.json(
          self
            ? [
                {
                  server_id: 'documents',
                  name: 'Documents',
                  auth_type: 'oauth',
                  state: self,
                  can_administer: false,
                  assignments: [],
                },
              ]
            : []
        );
      }
      if (path === '/mcp-servers/inventory') {
        if (countFailed && p.has('count'))
          return Response.json({}, { status: 503 });
        if (denied) return Response.json({}, { status: 403 });
        const items = p.has('tools') ? tools : servers;
        return Response.json(
          p.has('count')
            ? {
                matched: items.length,
                total: items.length,
                can_manage: canManage,
                no_rule: 7,
                tools: 12,
              }
            : { items, nextCursor: null }
        );
      }
      if (path === '/mcp-servers')
        return Response.json([
          {
            id: pending.id,
            name: pending.name,
            auth_type: 'oauth',
            status: 'error',
            connection_mode: servers[0].connection_mode,
            connection_state: 'connecting',
            last_error: lastError,
          },
        ]);
      if (path === '/auth/users/me')
        return Response.json({
          id: 'operator',
          account_id: 'account',
          permissions: session.permissions,
        });
      if (path === '/tool-sets/mine')
        return Response.json({ assignments: [], can_manage: canManage });
      if (path === '/tool-sets' && !canManage)
        return Response.json({}, { status: 403 });
      return Response.json([]);
    });
  });
  afterEach(async () => {
    resetConfirmDialogForTests();
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    invalidateUserProfileCache();
    sessionStorage.removeItem(SETUP_RESUME);
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', original);
    await setViewport({ width: 1280, height: 800 });
  });

  const healthy = {
    ...pending,
    connection_mode: 'per_member',
    status: 'active',
    last_scan_at: '2026-01-01T00:00:00Z',
    sign_in_issue: null,
    personal_state: 'disconnected',
  };

  it('shows only catalog marks identified by the inventory', async () => {
    servers = [
      { ...healthy, catalog_id: 'github' },
      { ...healthy, id: 'other', name: 'GitHub', catalog_id: '../other' },
    ];
    await open();
    await waitUntil(() => list().querySelector('tr[data-id] .name a'));
    const marks = list().querySelectorAll('.name a img');
    expect(marks).to.have.length(1);
    expect(marks[0].getAttribute('src')).to.equal('/images/servers/github.svg');
  });

  for (const mode of ['shared', 'per_member']) {
    it(`reviews the current ${mode} server before disabling and stops on an older writer`, async () => {
      servers = [
        { ...healthy, connection_mode: mode, grant_revision: 'current' },
      ];
      const stub = window.fetch as sinon.SinonStub;
      const preview = stub.withArgs(
        '/api/v1/upstream-connections/documents/mode-change'
      );
      preview.callsFake(async () =>
        Response.json({
          callers: [],
          grants: 2,
          assignments: 1,
          pending: 0,
          review: 'a'.repeat(64),
        })
      );
      const write = stub.withArgs('/api/v1/mcp-servers/documents/reviewed');
      write.resolves(new Response(null, { status: 404 }));
      await detail();
      await waitUntil(() => host().querySelector('sl-menu-item[value=toggle]'));
      host()
        .querySelector('sl-menu')!
        .dispatchEvent(
          new CustomEvent('sl-select', {
            detail: { item: { value: 'toggle' } },
          })
        );
      const text = await answerConfirmDialog(true);
      await waitUntil(() =>
        host().textContent?.includes('Check the refreshed server')
      );
      expect(write.calledOnce).to.be.true;
      expect(write.firstCall.args[1]).to.include({
        method: 'PUT',
        redirect: 'error',
      });
      const expected = {
        status: 'disabled',
        expected_grant_revision: 'current',
      };
      if (mode === 'per_member') {
        expect(text).to.contain('2 individual connections');
        Object.assign(expected, { expected_connection_review: 'a'.repeat(64) });
      } else expect(preview.called).to.be.false;
      expect(JSON.parse(write.firstCall.args[1].body)).to.deep.equal(expected);
      expect(requests.every((r) => r.startsWith('GET '))).to.be.true;
    });
  }

  for (const changed of [false, true]) {
    it(`rechecks edit access before enabling a saved server (changed: ${changed})`, async () => {
      servers = [{ ...healthy, status: 'disabled', grant_revision: 'current' }];
      const write = (window.fetch as sinon.SinonStub).withArgs(
        '/api/v1/mcp-servers/documents/reviewed'
      );
      write.callsFake(async () => {
        servers = [{ ...healthy, grant_revision: 'updated' }];
        return Response.json(servers[0]);
      });
      await detail();
      await waitUntil(() => host().querySelector('sl-menu-item[value=toggle]'));
      host()
        .querySelector('sl-menu')!
        .dispatchEvent(
          new CustomEvent('sl-select', {
            detail: { item: { value: 'toggle' } },
          })
        );
      await waitUntil(
        () =>
          !!document
            .querySelector('confirm-dialog')
            ?.shadowRoot?.querySelector('sl-dialog[open]')
      );
      if (changed) session.permissions = ['view_tools', 'view_mcp_servers'];
      expect(await answerConfirmDialog(true)).to.contain('Enable server');
      await waitUntil(
        () => !view.shadowRoot!.querySelector('server-inventory')!['pending']
      );
      if (changed) expect(write.called).to.be.false;
      else {
        expect(write.calledOnce).to.be.true;
        expect(JSON.parse(write.firstCall.args[1].body)).to.deep.equal({
          status: 'active',
          expected_grant_revision: 'current',
        });
        await waitUntil(() =>
          host()
            .querySelector('sl-menu-item[value=toggle]')
            ?.textContent?.includes('Disable')
        );
      }
      expect(
        requests.every(
          (r) => r.startsWith('GET ') && !r.endsWith('mode-change')
        )
      ).to.be.true;
    });
  }

  it('settles pending inventory in one page read and sanitizes before caching', async () => {
    servers = [{ ...healthy, personal_state: 'connecting' }];
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      await open();
      await clock.tickAsync(150);
      expect(list().textContent).to.contain('Sign-in in progress');
      const count = requests.length;
      servers = [
        {
          ...healthy,
          personal_state: 'reconnect_required',
          personal_sign_in_error: 'untrusted detail',
        },
      ];
      await clock.tickAsync(30000);
      for (
        let i = 0;
        i < 12 && !list().textContent?.includes('Sign-in not completed');
        i++
      )
        await clock.tickAsync(10);
      expect(list().textContent).to.contain('Sign-in not completed');
      expect(list().textContent).to.contain('Retry');
      expect(list().textContent).not.to.contain('untrusted detail');
      expect(
        (host().host as any).list.pager.rows[0].personal_sign_in_error
      ).to.equal('authorization_failed');
      expect(
        requests.slice(count).filter((x) => x.includes('inventory'))
      ).to.have.length(2);
      const after = requests.length;
      await clock.tickAsync(60000);
      expect(requests).to.have.length(after);
      expect(requests.some((r) => r.includes('upstream-connections'))).to.be
        .false;
    } finally {
      clock.restore();
    }
  });

  it('keeps personal expiry distinct from a failed discovery and from a disabled server', async () => {
    servers = [
      {
        ...pending,
        connection_mode: 'per_member',
        personal_state: 'reconnect_required',
        personal_sign_in_error: 'expired',
      },
      {
        ...healthy,
        id: 'off',
        status: 'disabled',
        personal_state: 'reconnect_required',
        personal_sign_in_error: 'expired',
      },
    ];
    await open();
    await waitUntil(() => !!list().querySelector('[data-id="off"]'));
    expect(
      list().querySelector('[data-id="documents"]')?.textContent
    ).to.contain('Request expired');
    expect(list().querySelector('[data-id="off"]')?.textContent).not.to.contain(
      'Request expired'
    );
    await detail();
    await waitUntil(() => !!retry(host()));
    expect(host().textContent).to.contain('Request expired');
  });

  it('keeps personal sign-in distinct from health on every closed row without per-card reads', async () => {
    servers = [
      healthy,
      { ...healthy, id: 'other', personal_state: 'connected' },
      { ...healthy, id: 'expired', personal_state: 'reconnect_required' },
      { ...healthy, id: 'pending', personal_state: 'connecting' },
      { ...healthy, id: 'shared', shared: true },
      { ...healthy, id: 'off', status: 'disabled' },
      { ...healthy, id: 'unknown', personal_state: null },
      { ...healthy, id: 'legacy', personal_state: 'unrecognized' },
    ];
    await open();
    const row = (id: string): Element | null =>
      list().querySelector('[data-id="' + id + '"]');
    await waitUntil(() => row('legacy'));
    expect(row('documents')!.textContent).to.include('Not connected');
    expect(
      row('documents')!.querySelector('.personal a')!.getAttribute('href')
    ).to.equal('/console/tools?server=documents&section=connections');
    expect(row('other')!.textContent).to.include('Connected');
    expect(row('expired')!.textContent)
      .to.include('Needs sign-in')
      .and.include('Reconnect');
    expect(row('pending')!.textContent).to.include('Sign-in in progress');
    for (const id of ['shared', 'off', 'unknown', 'legacy']) {
      expect(row(id)!.querySelector('.personal a')).to.be.null;
      expect(row(id)!.textContent).not.to.include('Not connected');
    }
    expect(requests).to.deep.equal([
      'GET /mcp-servers/inventory',
      'GET /mcp-servers/inventory',
    ]);
  });

  it('ignores unknown return hints and reads the current personal state', async () => {
    servers = [{ ...healthy, personal_state: 'connected' }];
    self = 'connected';
    await open('/console/tools?connect=documents&result=unknown_detail');
    await waitUntil(() =>
      host()
        .querySelector('upstream-connections')
        ?.shadowRoot?.textContent?.includes('Connected')
    );
    expect(location.search).to.equal('?connect=documents');
    expect(host().textContent).not.to.contain('did not finish');
    expect(host().textContent).not.to.contain('unknown_detail');
    expect(requests.every((r) => r.startsWith('GET '))).true;
  });

  it('uses the self read after a service return and refreshes the header after a change', async () => {
    servers = [{ ...healthy, personal_state: 'connecting' }];
    self = 'reconnect_required';
    await open('/console/tools?connect=documents&result=connected&keep=yes');
    const panel = (): ShadowRoot | null | undefined =>
      host().querySelector('upstream-connections')?.shadowRoot;
    await waitUntil(() => panel()?.textContent?.includes('Needs sign-in'));
    expect(location.search).to.equal('?connect=documents&keep=yes');
    expect(host().textContent).to.include('service assignment');
    expect(host().querySelector('.page-state')!.textContent).to.include(
      'Needs sign-in'
    );
    expect(panel()!.querySelector('sl-button')!.textContent).to.include(
      'Reconnect'
    );
    expect(host().textContent).to.include('Disconnect discovery');
    self = 'connected';
    servers = [{ ...healthy, personal_state: self }];
    panel()!.host.dispatchEvent(
      new CustomEvent('member-connections-changed', {
        bubbles: true,
        composed: true,
        detail: [{ server_id: 'documents', state: self }],
      })
    );
    await waitUntil(() =>
      host().querySelector('.personal')?.textContent?.includes('Connected')
    );
    self = null;
    panel()!.host.dispatchEvent(
      new CustomEvent('member-connections-changed', {
        bubbles: true,
        composed: true,
        detail: [],
      })
    );
    await waitUntil(() => panel()?.textContent?.includes('unavailable'));
    expect(host().querySelector('.personal')?.textContent).to.include(
      'Status unavailable'
    );
    expect(panel()!.querySelector('sl-button')).to.be.null;
    expect(requests.every((r) => r.startsWith('GET '))).true;
  });

  it('withholds discovery from a non-manager even without RBAC and after a failed count', async () => {
    servers = [healthy];
    session.permissions = null;
    canManage = false;
    await open('/console/tools?connect=documents');
    await waitUntil(() =>
      host()
        .querySelector('upstream-connections')
        ?.shadowRoot?.querySelector('sl-button')
    );
    const controls =
      'sl-menu-item:is([value=scan],[value=edit],[value=toggle],[value=disconnect])';
    expect(host().querySelector(controls)).to.be.null;
    canManage = true;
    discovery = 'connecting';
    session.permissions = [
      'view_tools',
      'view_mcp_servers',
      'edit_mcp_servers',
    ];
    await open('/console/tools?connect=documents');
    await waitUntil(() =>
      host().textContent?.includes('Cancel discovery sign-in')
    );
    expect(host().querySelector('sl-menu-item[value=scan]')).to.be.null;
    countFailed = true;
    await open('/console/tools?connect=documents');
    await waitUntil(() =>
      host()
        .querySelector('upstream-connections')
        ?.shadowRoot?.querySelector('sl-button')
    );
    expect(host().querySelector(controls)).to.be.null;
    expect(requests.every((r) => r.startsWith('GET '))).true;
  });

  for (const receipt of [false, true]) {
    it(
      'updates only pending provider facts in the New ' +
        (receipt ? 'receipt' : 'editor'),
      async () => {
        servers = [healthy];
        self = 'connecting';
        const clock = sinon.useFakeTimers({
          toFake: ['setTimeout', 'clearTimeout'],
        });
        try {
          const el = await fixture<HTMLElement>(
            html`<connect-server
              .resume=${receipt ? 'documents' : ''}
              .server=${receipt ? undefined : { ...healthy, member_connection_state: 'connecting', connection_state: 'connected', url: 'https://example.com/mcp' }}
            ></connect-server>`
          );
          const panel = () =>
            el.shadowRoot!.querySelector('upstream-connections')?.shadowRoot;
          await clock.tickAsync(150);
          expect(panel()?.textContent).to.contain('Sign-in in progress');
          if (!receipt) (el as any).serverName = 'Unfinished edit';
          const start = requests.length;
          self = 'reconnect_required';
          servers = [{ ...healthy, member_sign_in_error: 'expired' }];
          await clock.tickAsync(30000);
          for (
            let i = 0;
            i < 15 && !panel()?.textContent?.includes('Retry');
            i++
          )
            await clock.tickAsync(10);
          expect(panel()?.textContent).to.contain('Request expired');
          if (!receipt)
            expect((el as any).serverName).to.equal('Unfinished edit');
          await clock.tickAsync(60000);
          expect(requests.slice(start)).to.deep.equal([
            'GET /auth/users/me',
            'GET /mcp-servers/documents',
          ]);
        } finally {
          clock.restore();
        }
      }
    );
  }

  it('shows both saved identities in edit without starting discovery or a grant', async () => {
    servers = [healthy];
    await open('/console/tools?connect=documents');
    await waitUntil(() => host().querySelector('sl-menu-item[value=edit]'));
    host()
      .querySelector('sl-menu')!
      .dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: { value: 'edit' } } })
      );
    const form = (): ShadowRoot | null | undefined =>
      host().querySelector('connect-server')?.shadowRoot;
    await waitUntil(() => form()?.textContent?.includes('Reconnect discovery'));
    const summary = (): ShadowRoot | null | undefined =>
      form()?.querySelector('upstream-connections')?.shadowRoot;
    expect(summary()?.textContent).to.include('Not connected');
    self = 'connected';
    summary()!.host.dispatchEvent(
      new CustomEvent('member-connections-changed', {
        bubbles: true,
        composed: true,
        detail: [],
      })
    );
    await waitUntil(() => summary()?.textContent?.includes('Connected'));
    expect(form()!.querySelector('sl-input[name=url]')).to.exist;
    expect(requests.every((r) => r.startsWith('GET '))).true;
  });

  it('checks API key recovery against the saved server and current role', async () => {
    servers = [healthy];
    const failed =
      '/console/tools#server=documents&api_key=1&setup_mcp=error&stage=discovery&reason=dns';
    const action = () =>
      host().querySelector<HTMLElement>('[role=status] sl-button');
    await open(failed);
    view.onAfterEnter();
    await waitUntil(() => action());
    expect(host().textContent).to.include('could not resolve');
    expect(host().querySelector('connect-server')).to.be.null;
    action()!.click();
    await waitUntil(() => host().querySelector('connect-server')?.useApiKey);
    canManage = false;
    await open(failed);
    await waitUntil(() => list().querySelector('[data-id=documents]'));
    expect(action()).to.be.null;
    expect(requests.every((r) => r.startsWith('GET '))).true;
  });

  it('consumes server-first failures and an unmarked discovery callback without replay', async () => {
    await open(
      '/console/tools?keep=yes#server=documents&setup_mcp=error&stage=discovery&reason=untrusted&tool=read'
    );
    expect(location.search + location.hash).to.equal('?keep=yes#tool=read');
    expect(host().textContent).not.to.include('untrusted');
    expect(
      host().querySelector('[role=status] a')?.getAttribute('href')
    ).to.equal('/console/tools?server=documents');
    await open('/console/tools#setup_mcp=discovery');
    expect(location.hash).to.equal('');
    expect(host().textContent).to.include('Discovery connection saved');
    expect(host().querySelector('connect-server')).to.be.null;
    await open('/console/tools#setup_mcp=success');
    expect(host().querySelector('connect-server')).to.be.null;
    expect(requests.every((r) => r.startsWith('GET '))).true;
  });

  it('distinguishes abandoned discovery, failed scans and missing or untrusted fields in a closed page', async () => {
    servers.push(
      {
        ...pending,
        id: 'scan',
        sign_in_issue: null,
        last_scan_at: '2026-01-01T00:00:00Z',
      },
      { ...pending, id: 'disabled', status: 'disabled' },
      { id: 'older', name: 'Older', status: 'error', auth_type: 'oauth' },
      {
        ...pending,
        id: 'unknown',
        status: 'unknown',
        last_scan_at: '2026-01-01T00:00:00Z',
      },
      { ...pending, id: 'bearer', auth_type: 'bearer' },
      {
        ...pending,
        id: 'unexpected',
        sign_in_issue: 'constructor',
        last_error: 'Untrusted text',
      },
      {
        ...pending,
        id: 'connected',
        status: 'active',
        last_scan_at: '2026-01-01T00:00:00Z',
      }
    );
    await open();
    await waitUntil(() => !!host().querySelector('.uncovered'));
    const states = [
      ...list().querySelectorAll('tr[data-id] .fact:nth-child(2) sl-badge'),
    ];
    expect(states.map((item) => item.textContent?.trim())).to.deep.equal([
      'Sign-in needed',
      'Scan failed',
      'Disabled',
      'Scan failed',
      'Unknown',
      'Scan failed',
      'Scan failed',
      'Connected',
    ]);
    expect(states[0].getAttribute('variant')).to.equal('warning');
    expect(list().textContent).not.to.contain('Untrusted text');
    expect(host().querySelector('.uncovered')!.textContent).to.contain('7');
    expect(requests).to.deep.equal(Array(2).fill('GET /mcp-servers/inventory'));
  });

  for (const width of [390, 820, 1280, 1440]) {
    it(
      'reopens the saved server and reaches setup by keyboard at ' + width,
      async () => {
        await setViewport({ width, height: 844 });
        await open();
        await waitUntil(() => !!list().querySelector('tr[data-id]'));
        const trigger =
          list().querySelector<HTMLButtonElement>('.action button')!;
        trigger.focus();
        await sendKeys({ press: 'Enter' });
        await waitUntil(() => !!list().querySelector('.details'));
        expect(list().querySelector('.details')!.textContent).to.contain(
          diagnostic
        );
        const link = retry(list())!;
        expect(link.getAttribute('href')).to.equal(setup);
        expect(link.textContent?.trim()).to.equal('Retry');
        expect(
          list().querySelector('.fact sl-badge')!.getBoundingClientRect().right
        ).to.be.at.most(trigger.getBoundingClientRect().left);
        expect(document.documentElement.scrollWidth).to.be.at.most(width);
        if (width === 390)
          expect(link.getBoundingClientRect().height).to.be.at.least(44);
        await sendKeys({ press: 'Tab' });
        expect(list().activeElement).to.equal(link);
        const navigate = sinon.spy((event: Event): void => {
          event.preventDefault();
          history.pushState(null, '', link.href);
          window.dispatchEvent(new PopStateEvent('popstate'));
        });
        link.addEventListener('click', navigate);
        await sendKeys({ press: 'Enter' });
        expect(navigate.calledOnce).to.be.true;
        await waitUntil(() => setupBody()?.textContent?.includes(diagnostic));
        expect(location.pathname + location.search).to.equal(setup);
        const action = [...setupBody()!.querySelectorAll('sl-button')].find(
          (button) => button.textContent?.trim() === 'Retry'
        );
        expect(action).to.exist;
        if (width === 390)
          expect(action!.getBoundingClientRect().height).to.be.at.least(44);
        expect(
          requests.every(
            (path) => path.startsWith('GET ') && !path.includes('/oauth/')
          )
        ).to.be.true;
        requests = [];
        await detail();
        expect(host().querySelector('.page-state')!.textContent).to.contain(
          diagnostic
        );
        expect(retry(host())!.getAttribute('href')).to.equal(setup);
        expect(host().textContent).not.to.contain('Scan this server');
        expect(host().textContent).not.to.contain('0 of 0 tools');
        expect(requests.every((path) => path === 'GET /mcp-servers/inventory'))
          .to.be.true;
      }
    );
  }

  it('retains the last scan and its tools without confusing a missing personal sign-in with discovery', async () => {
    const lastScan = '2026-01-01T00:00:00Z';
    const server = {
      ...pending,
      connection_mode: 'per_member',
      personal_state: 'disconnected',
      last_scan_at: lastScan,
      tools: 1,
    };
    servers = [server];
    tools = [
      {
        id: 'route',
        name: 'read',
        source_id: pending.id,
        coverage: 'unknown',
        is_enabled: true,
      },
    ];
    await detail();
    await waitUntil(() => !!list().querySelector('[data-id="route"]'));
    expect(host().querySelector('time')?.dateTime).to.equal(lastScan);
    expect(host().textContent).to.contain('Not connected');
    expect(retry(host())).to.exist;
    servers = [{ ...server, status: 'active', sign_in_issue: null }];
    await detail();
    await waitUntil(
      () =>
        !retry(host()) &&
        host()
          .querySelector('.page-state')
          ?.textContent?.includes('Server · Active')
    );
    expect(host().querySelector('.page-state')!.textContent).to.contain(
      'Server · Active'
    );
    expect(host().textContent).to.contain('Not connected');
    expect(list().querySelector('[data-id="route"]')).to.exist;
  });

  it('keeps discovery separate from the member and requires fresh account access', async () => {
    servers = [
      {
        ...pending,
        connection_mode: 'per_member',
        personal_state: 'connected',
        sign_in_issue: 'dcr',
      },
    ];
    canManage = undefined;
    await detail();
    expect(host().textContent).to.contain('Dynamic registration (DCR).');
    expect(host().textContent).to.contain('Connected');
    expect(retry(host())).to.be.null;
    canManage = true;
    await detail();
    await waitUntil(() => !!retry(host()));
    canManage = false;
    await detail();
    await waitUntil(() => !retry(host()));
    expect(host().querySelector('a[href*="section=connections"]')).to.exist;
    expect(requests.every((path) => path === 'GET /mcp-servers/inventory')).to
      .be.true;
  });

  it('withholds recovery for a reader, shared or read-only server and drops a revoked snapshot', async () => {
    session.permissions = ['view_tools', 'view_mcp_servers'];
    await detail();
    expect(host().textContent).to.contain(diagnostic);
    expect(retry(host())).to.be.null;
    session.permissions.push('edit_mcp_servers');
    for (const flags of [{ shared: true }, { read_only: true }]) {
      servers = [{ ...pending, ...flags }];
      await detail();
      await waitUntil(() => !retry(host()));
    }
    denied = true;
    await detail();
    await waitUntil(() => session.cache.disposed);
    expect(view.shadowRoot!.querySelector('server-inventory')).to.be.null;
  });

  it('refreshes after a callback and preserves a later scan failure', async () => {
    await open(
      '/console/tools#setup_mcp=error&server=documents&reason=Untrusted'
    );
    expect(
      host().querySelector('[role=status] a')?.getAttribute('href')
    ).to.equal('/console/tools?server=documents');
    expect(host().textContent).not.to.contain('Untrusted');
    await open('/console/tools?server=documents#setup_mcp=success');
    await waitUntil(() => !!retry(host()));
    expect(retry(host())).to.exist;
    servers = [
      {
        ...pending,
        status: 'active',
        sign_in_issue: null,
        last_scan_at: '2026-01-01T00:00:00Z',
      },
    ];
    await open('/console/tools?server=documents#setup_mcp=success');
    await waitUntil(() =>
      host().querySelector('.page-state')?.textContent?.includes('Connected')
    );
    expect(retry(host())).to.be.null;
    servers = [{ ...pending, sign_in_issue: null, last_error: 'Untrusted' }];
    await detail();
    await waitUntil(() =>
      host().querySelector('.page-state')?.textContent?.includes('Scan failed')
    );
    expect(host().textContent).not.to.contain('Untrusted');
    expect(retry(host())).to.be.null;
    expect(host().querySelector('sl-menu-item[value=scan]')).to.exist;
    expect(requests.every((path) => path === 'GET /mcp-servers/inventory')).to
      .be.true;
  });

  it('returns to the same setup service with safe diagnostics and no automatic authorization', async () => {
    rememberSetup('discovery:documents', session);
    await open(
      '/console/tools#setup_mcp=error&server=documents&reason=Untrusted'
    );
    await waitUntil(() => setupBody()?.textContent?.includes(diagnostic));
    expect(location.pathname + location.search).to.equal(setup);
    expect(location.hash).to.equal('');
    expect(setupBody()!.querySelector('select')!.value).to.equal('documents');
    expect(setupBody()!.textContent).to.contain('Retry');
    lastError = diagnostic + ' Untrusted text';
    await open(setup);
    await waitUntil(() =>
      setupBody()?.textContent?.includes('Sign-in not completed.')
    );
    expect(setupBody()!.textContent).not.to.contain('Untrusted');
    servers = [{ ...pending, connection_mode: 'per_member' }];
    canManage = false;
    await open(setup);
    await waitUntil(() =>
      setupBody()?.textContent?.includes('Sign-in not completed.')
    );
    expect(setupBody()!.textContent).not.to.contain('Retry');
    expect(
      requests.every(
        (path) => path.startsWith('GET ') && !path.includes('/oauth/')
      )
    ).to.be.true;
  });
});
