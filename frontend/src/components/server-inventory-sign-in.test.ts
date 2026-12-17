import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import '../views/authed/tools-view';
import type { ToolsView } from '../views/authed/tools-view';
import { SETUP_RESUME } from './connection-setup-page';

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
    denied = false;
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
      if (
        method !== 'GET' ||
        (url.protocol !== 'data:' && path !== '/console/me')
      )
        requests.push(method + ' ' + path);
      if (path === '/mcp-servers/inventory') {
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
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    invalidateUserProfileCache();
    sessionStorage.removeItem(SETUP_RESUME);
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', original);
    await setViewport({ width: 1280, height: 800 });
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
        expect(host().querySelector('.state')!.textContent).to.contain(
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
    expect(host().textContent).to.contain('Sign in to make calls');
    expect(retry(host())).to.exist;
    servers = [{ ...server, status: 'active', sign_in_issue: null }];
    await detail();
    await waitUntil(() => !retry(host()));
    expect(host().querySelector('.state')!.textContent).to.contain('Connected');
    expect(host().textContent).to.contain('Sign in to make calls');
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
    expect(host().textContent).to.contain('Signed in');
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
      host().querySelector('.state')?.textContent?.includes('Connected')
    );
    expect(retry(host())).to.be.null;
    servers = [{ ...pending, sign_in_issue: null, last_error: 'Untrusted' }];
    await detail();
    await waitUntil(() =>
      host().querySelector('.state')?.textContent?.includes('Scan failed')
    );
    expect(host().textContent).not.to.contain('Untrusted');
    expect(retry(host())).to.be.null;
    expect(host().querySelector('sl-menu-item[value=scan]')).to.exist;
    expect(requests.every((path) => path === 'GET /mcp-servers/inventory')).to
      .be.true;
  });

  it('returns to the same setup service with safe diagnostics and no automatic authorization', async () => {
    sessionStorage.setItem(SETUP_RESUME, 'discovery:documents');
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
