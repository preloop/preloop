import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import type { ConnectionSetupPage } from './connection-setup-page';
import type { ServerInventory } from './server-inventory';
import './server-inventory';

const views = ['view_tools', 'view_mcp_servers'];
const owner = [...views, 'manage_own_mcp_servers'];
const setup = '/console/tools?setup=mcp&setup_service=documents';
const diagnostic =
  'Sign-in not completed. Dynamic registration (DCR) rejected the callback URL.';
const failed = {
  id: 'documents',
  name: 'Documents',
  auth_type: 'oauth',
  status: 'error',
  connection_mode: 'shared',
};
const summary = {
  ...failed,
  shared: false,
  sign_in_issue: 'callback',
  can_retry_own_sign_in: true,
  tools: 0,
  no_rule: null,
};
const service = {
  ...failed,
  account_id: 'account',
  owner_user_id: 'member',
  connection_state: 'disconnected',
  last_error: diagnostic,
};
const retry = (root: ParentNode): HTMLAnchorElement | null =>
  root.querySelector('a[aria-label^="Retry discovery"]');

describe('Shared discovery sign-in for a server owner', () => {
  let session: ConsoleSession;
  let row: Record<string, unknown>;
  let server: Record<string, unknown>;
  let profile: Record<string, unknown>;
  let access: { assignments: never[]; can_manage: boolean } | null;
  let pending: Promise<void> | undefined;
  let reads: string[];
  let unexpected: boolean;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
    session = {
      enabled: true,
      permissions: [...owner],
      cache: new ConsoleReadCache({
        account: 'account',
        person: 'person',
        effectivePerson: 'member',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
    row = { ...summary };
    server = { ...service };
    profile = {
      id: 'member',
      person_id: 'person',
      account_id: 'account',
      permissions: [...owner],
    };
    access = { assignments: [], can_manage: false };
    pending = undefined;
    reads = [];
    unexpected = false;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname.replace(/^\/api\/v1/, '');
      if (
        row.transport === 'runner' &&
        path === '/mcp-servers/documents/scan' &&
        init?.method === 'POST'
      )
        return Response.json(
          {
            detail:
              'Cannot list tools on Laptop. Sign in to the local app or set an access token with --ask-token, then rescan.',
          },
          { status: 502 }
        );
      if ((init?.method ?? 'GET') !== 'GET') {
        unexpected = true;
        throw new Error('Unexpected write');
      }
      if (url.href.startsWith('data:image/svg+xml,'))
        return new Response(decodeURIComponent(url.href.split(',')[1]));
      // The page's own list of asked servers, not a read per row.
      if (path === '/server-requests') return Response.json({ items: [] });
      reads.push(path);
      if (path === '/mcp-servers/inventory') {
        const p = url.searchParams;
        const items = p.has('tools') ? [] : [row];
        if (p.has('count'))
          return Response.json({
            total: items.length,
            matched: items.length,
            tools: 0,
            no_rule: 0,
            can_manage: false,
          });
        await pending;
        return Response.json({ items, nextCursor: null });
      }
      if (path === '/auth/users/me') return Response.json(profile);
      if (path === '/mcp-servers') return Response.json([server]);
      if (path === '/tool-sets/mine') return Response.json(access);
      if (path === '/tools/summary' || path === '/tool-sets')
        return Response.json([]);
      unexpected = true;
      throw new Error('Unexpected read');
    });
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    expect(unexpected).to.be.false;
  });

  async function detail(): Promise<ServerInventory> {
    const page = await fixture<ServerInventory>(html`
      <server-inventory
        .session=${session}
        .address=${location.origin + '/console/tools?server=documents'}
      ></server-inventory>
    `);
    await waitUntil(
      () =>
        page.shadowRoot!.querySelector('h1')?.textContent?.trim() ===
        'Documents'
    );
    return page;
  }

  it('keeps the local diagnostic when checking a cached inventory again', async () => {
    session.permissions = [...views, 'manage_mcp_servers'];
    row = {
      ...summary,
      transport: 'runner',
      runner_owner: true,
      runner_name: 'Laptop',
      unreachable: true,
      sign_in_issue: null,
      status: 'active',
      auth_type: 'none',
      tools: 1,
    };
    const page = await detail();
    const root = page.shadowRoot!;
    root.querySelector<HTMLElement>('[data-unreachable] sl-button')!.click();
    await waitUntil(() => !!root.textContent?.includes('--ask-token'));
    expect(root.textContent).to.contain('Sign in to the local app');
  });

  it('links the failed server to setup without offering server changes', async () => {
    const page = await detail();
    const root = page.shadowRoot!;
    expect(root.textContent).to.contain(diagnostic);
    expect(retry(root)?.getAttribute('href')).to.equal(setup);
    for (const action of ['edit', 'toggle', 'delete', 'disconnect', 'scan'])
      expect(root.querySelector('sl-menu-item[value=' + action + ']')).to.be
        .null;
    expect(reads.every((path) => path === '/mcp-servers/inventory')).to.be.true;
  });

  it('offers the same link on the expanded inventory row', async () => {
    const page = await fixture<ServerInventory>(html`
      <server-inventory
        .session=${session}
        .address=${location.origin + '/console/tools'}
      ></server-inventory>
    `);
    const list = (): ShadowRoot | null | undefined =>
      page.shadowRoot!.querySelector('tool-directory-list')?.shadowRoot;
    await waitUntil(() => list()?.querySelector('.action button'));
    list()!.querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!retry(list()!));
    expect(retry(list()!)?.getAttribute('href')).to.equal(setup);
    expect(list()!.textContent).not.to.contain('Edit server');
    expect(reads.every((path) => path === '/mcp-servers/inventory')).to.be.true;
  });

  it('withholds cached authority through refresh and owner withdrawal', async () => {
    const page = await detail();
    const root = page.shadowRoot!;
    expect(retry(root)).to.exist;
    let release!: () => void;
    pending = new Promise((resolve) => (release = resolve));
    row.can_retry_own_sign_in = false;
    row.name = 'Updated';
    page.refresh();
    await page.updateComplete;
    expect(retry(root)).to.be.null;
    release();
    await waitUntil(
      () => root.querySelector('h1')?.textContent?.trim() === 'Updated'
    );
    expect(retry(root)).to.be.null;
  });

  it('requires both the current role and an explicit, writable shared-mode capability', async () => {
    for (const change of [
      { can_retry_own_sign_in: undefined },
      { can_retry_own_sign_in: false },
      { connection_mode: 'per_member' },
      { connection_mode: undefined },
      { read_only: true },
      { shared: true },
      { status: 'disabled' },
    ]) {
      row = { ...summary, ...change };
      const page = await detail();
      expect(retry(page.shadowRoot!)).to.be.null;
      page.remove();
      session.cache.invalidate();
    }
    session.permissions = views;
    row = summary;
    expect(retry((await detail()).shadowRoot!)).to.be.null;
  });

  async function guide(): Promise<ConnectionSetupPage> {
    const page = await fixture<ConnectionSetupPage>(html`
      <connection-setup-page
        .session=${session}
        .address=${setup}
      ></connection-setup-page>
    `);
    await waitUntil(
      () => !!page.shadowRoot!.querySelector('mcp-connection-setup')
    );
    return page;
  }

  async function refresh(page: ConnectionSetupPage): Promise<void> {
    await page['read']();
    await page.updateComplete;
    await page.shadowRoot!.querySelector('mcp-connection-setup')
      ?.updateComplete;
  }

  function buttons(page: ConnectionSetupPage): string[] {
    const body = page.shadowRoot!.querySelector(
      'mcp-connection-setup'
    )!.shadowRoot!;
    return [...body.querySelectorAll('sl-button')].map((b) =>
      b.textContent!.trim()
    );
  }

  it('aligns the setup control and its guard without enabling edits or scans', async () => {
    const page = await guide();
    expect(buttons(page)).to.include('Retry');
    expect(page['canChangeDiscovery']('documents', 'edit_mcp_servers')).to.be
      .true;
    expect(page['canChangeDiscovery']('documents', 'manage_mcp_servers')).to.be
      .false;
    expect(buttons(page)).not.to.include('Edit connection');
    session.cache.dispose();
    await page.updateComplete;
    expect(page['canChangeDiscovery']('documents', 'edit_mcp_servers')).to.be
      .false;
  });

  it('distinguishes starting sign-in from refreshing connected discovery', async () => {
    server = { ...service, status: 'active', last_error: null };
    const page = await guide();
    expect(buttons(page)).to.include('Start discovery sign-in');
    server.connection_state = 'connected';
    await refresh(page);
    expect(buttons(page)).not.to.include('Start discovery sign-in');
    expect(buttons(page)).not.to.include('Refresh discovery');
    expect(page['canChangeDiscovery']('documents', 'edit_mcp_servers')).to.be
      .false;
  });

  it('keeps an editor’s per-member discovery separate from personal sign-in', async () => {
    session.permissions = [...views, 'edit_mcp_servers'];
    profile.permissions = session.permissions;
    server = {
      ...service,
      owner_user_id: 'peer',
      connection_mode: 'per_member',
      member_connection_state: 'disconnected',
    };
    const page = await guide();
    expect(buttons(page)).to.include('Sign in');
    expect(buttons(page)).not.to.include('Retry');
    access = { assignments: [], can_manage: true };
    await refresh(page);
    await waitUntil(() => buttons(page).includes('Retry'));
    expect(buttons(page)).to.include('Edit connection');
    expect(page['canChangeDiscovery']('documents', 'edit_mcp_servers')).to.be
      .true;
  });

  it('withdraws setup eligibility on a fresh owner or grant change', async () => {
    const page = await guide();
    for (const change of [
      { owner_user_id: 'peer' },
      { owner_user_id: null },
      { account_id: 'other' },
      { connection_mode: 'per_member', member_connection_state: null },
      { connection_mode: undefined },
      { connection_state: undefined },
      { is_shared: true },
      { read_only: true },
      { status: 'disabled' },
    ]) {
      server = { ...service, ...change };
      await refresh(page);
      expect(buttons(page)).not.to.include('Retry');
      expect(page['canChangeDiscovery']('documents', 'edit_mcp_servers')).to.be
        .false;
    }
    server = service;
    profile.person_id = 'other';
    await refresh(page);
    expect(buttons(page)).not.to.include('Retry');
    profile.person_id = 'person';
    profile.permissions = undefined;
    await refresh(page);
    expect(buttons(page)).not.to.include('Retry');
    profile.permissions = views;
    await refresh(page);
    expect(buttons(page)).not.to.include('Retry');
    profile.permissions = owner;
    session.permissions = views;
    await refresh(page);
    expect(buttons(page)).not.to.include('Retry');
    session.permissions = owner;
    access = null;
    await refresh(page);
    expect(buttons(page)).not.to.include('Retry');
  });
});
