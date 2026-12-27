import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, emulateMedia, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import '../views/authed/tools-view';
import type { ConnectionsView } from '../views/authed/connections-view';
import type { ToolsView } from '../views/authed/tools-view';
import type { ToolDirectoryList } from './tool-directory';
import type { ConnectServer } from './connect-server';
import './tool-set-directory';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';

const server = {
  id: 's0',
  name: 'Documents',
  status: 'active',
  tool_prefix: 'docs',
  auth_type: 'none',
  tools: 296,
  no_rule: 15,
  last_scan_at: '2026-01-01T00:00:00Z',
  connection_mode: 'shared',
};
const servers = Array.from({ length: 7 }, (_, i) => ({
  ...server,
  id: 's' + i,
  name: 'Documents ' + i,
}));
const tools = Array.from({ length: 296 }, (_, i) => ({
  id: 'route' + i,
  name: 'docs_read_' + i,
  source_id: 's0',
  upstream_name: 'read_' + i,
  source_name: 'Documents',
  coverage: 'no_rules',
  is_enabled: true,
  read_hint: i === 0,
  code_executor: i === 1,
}));
const summary = {
  matched: 7,
  total: 7,
  tools: 400,
  no_rule: 101,
  can_manage: true,
};
const emptyPage = { items: [], nextCursor: null };
const reviewedCreate = '/mcp-servers/reviewed/create';
const created = {
  ...server,
  account_id: 'account',
  owner_user_id: 'operator',
  url: 'https://example.com/mcp',
  transport: 'http-streaming',
  grant_revision: 'initial',
  tool_prefix: null,
  status: 'error',
  last_scan_at: null,
};
const response = (body: unknown, status = 200): Response =>
  Response.json(body, { status });
const original = location.href;
function click(root: ShadowRoot, selector: string): void {
  const element = root.querySelector<HTMLElement>(selector);
  expect(element, selector).to.exist;
  element!.click();
}
function value(root: ShadowRoot, name: string, text: string): void {
  const input = root.querySelector<HTMLInputElement>('[name="' + name + '"]')!;
  input.value = text;
  input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
}

describe('Console server inventory', () => {
  let session: ConsoleSession;
  let reads: URL[];
  let writes: string[];
  let create: () => Promise<Response>;
  let createRequest: RequestInit | undefined;
  let failCount: boolean;
  let available: boolean;
  let deny: boolean;
  let assignments: boolean;
  let failProjection: boolean;
  let override: string | null;
  let view: ToolsView;
  let scanned: boolean;
  let reviewBody: Record<string, unknown> | undefined;
  const host = (): ShadowRoot =>
    view.shadowRoot!.querySelector('server-inventory')!.shadowRoot!;
  const list = (root: ShadowRoot): ToolDirectoryList =>
    root.querySelector('tool-directory-list')!;
  const start = async (path = ''): Promise<void> => {
    history.replaceState(null, '', '/console/tools' + path);
    view = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await view.updateComplete;
  };

  beforeEach(() => {
    session = {
      enabled: true,
      permissions: [
        'view_mcp_servers',
        'view_tools',
        'manage_tools',
        'manage_policies',
        'view_approvals',
        'create_mcp_servers',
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
    reads = [];
    writes = [];
    create = async () => response(created, 201);
    createRequest = undefined;
    failCount = false;
    available = true;
    deny = false;
    assignments = false;
    failProjection = false;
    override = null;
    scanned = false;
    reviewBody = undefined;
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const path = url.pathname.replace(/^\/api\/v1/, '');
      const p = url.searchParams;
      if (init?.method && init.method !== 'GET') writes.push(path);
      else reads.push(url);
      if (path === '/mcp-servers/inventory') {
        if (deny) return response({}, 403);
        if (p.has('count')) {
          if (failCount) return response({}, 503);
          if (p.has('tools'))
            return response({
              matched: scanned ? 0 : 296,
              total: scanned ? 0 : 296,
              no_rule: 0,
            });
          return response({ ...summary, rules_available: available });
        }
        if (p.has('tools')) {
          const start = Number(p.get('cursor') || 0);
          return response({
            items: scanned ? [] : tools.slice(start, start + 50),
            nextCursor:
              !scanned && start + 50 < 296 ? String(start + 50) : null,
          });
        }
        return response({
          items: p.has('server_id') ? [server] : servers,
          nextCursor: null,
        });
      }
      if (path === '/tool-configurations/config' && init?.method === 'PUT') {
        override = JSON.parse(String(init.body)).justification_mode;
        return response({ id: 'config', justification_mode: override });
      }
      if (path.startsWith('/mcp-servers/inventory/'))
        return response({
          ...tools[0],
          config_id: 'config',
          justification_mode: override,
          input_schema: { type: 'object' },
          access_rules: [],
        });
      if (path === '/mcp-servers' && init?.method !== 'POST')
        return response([
          {
            id: 'outside',
            name: 'Outside filter',
            status: 'active',
            auth_type: 'oauth',
            connection_state: 'connected',
          },
          {
            id: 'expired',
            name: 'Expired login',
            status: 'active',
            auth_type: 'oauth',
            connection_state: 'reconnect_required',
          },
          {
            id: 'shared',
            name: 'Shared server',
            status: 'active',
            is_shared: true,
          },
        ]);
      if (path === '/mcp-servers/check')
        return response({
          can_manage: true,
          sets: [],
          oauth: false,
          required: false,
        });
      if (path === reviewedCreate && !url.search && init?.method === 'POST') {
        createRequest = init;
        return create();
      }
      if (path === '/mcp-servers/s0/scan') {
        scanned = true;
        return response({ tool_count: 0 });
      }
      if (path === '/mcp-servers/s0') return response(server);
      if (assignments && path === '/tool-sets/directory') {
        if (p.has('count')) return response({ matched: 1, total: 1 });
        return response({
          items: p.has('callers')
            ? [
                {
                  id: 'clients:1',
                  subject_id: 'app',
                  kind: 'clients',
                  user_id: '1',
                  tool_set_id: null,
                  name: 'Operator',
                  limits: [
                    { source: 'team', name: 'Read only', label: 'Team' },
                  ],
                },
                ...['users', 'teams', 'agents'].map((kind) => ({
                  id: kind + ':u',
                  kind,
                  subject_id: 'u',
                  name: kind,
                  user_id: null,
                  tool_set_id: kind === 'teams' ? 'selection' : null,
                  limits: [],
                })),
              ]
            : [
                {
                  id: 'selection',
                  name: 'Documents',
                  slug: 'documents',
                  enabled: true,
                  selected: 1,
                  whole: 0,
                  assigned: 0,
                },
              ],
          nextCursor: null,
        });
      }
      if (path === '/tool-sets/mine')
        return response({
          can_manage: !deny,
          assignments: [
            { name: 'Reports', source: 'member', enabled: true },
            {
              name: 'Read only',
              source: 'team',
              label: 'Review',
              enabled: true,
            },
          ],
        });
      if (path === '/tool-sets/projection')
        return failProjection
          ? response({}, 500)
          : response({
              selected: 0,
              held: 0,
              review: 'current',
              blocked: {
                limit: 'Read only',
                server: 'Documents',
                name: 'update',
                reason: 'Read-only',
              },
            });
      if (path === '/effective-access/samples')
        return response({ samples: [] });
      if (path === '/tool-sets/clients/1/app')
        return response({ detail: 'Assignment changed' }, 409);
      if (path === '/tool-sets/directory')
        return response(
          p.has('count')
            ? { total: 0, matched: 0, can_manage: !deny }
            : emptyPage
        );
      if (path === '/tool-sets/review') {
        reviewBody = JSON.parse(String(init?.body));
        return response({
          assigned: 0,
          selected: 1,
          held: 0,
          future: false,
          rules: [],
          review: 'checked',
        });
      }
      if (path === '/tool-sets' && init?.method === 'POST')
        return response({ id: 'selection' });
      if (path === '/tool-sets/selection/selection')
        return response({
          id: 'selection',
          name: 'Documents',
          slug: 'documents',
          enabled: true,
          members: [],
          rules: [],
          revision: 'saved',
          ...reviewBody,
        });
      if (path.startsWith('/tool-sets/selection/')) return response({}, 404);
      return response([]);
    });
  });
  afterEach(async () => {
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', original);
    await emulateMedia({ reducedMotion: 'no-preference' });
    await setViewport({ width: 1280, height: 800 });
  });

  it('says unknown, not 0, for tools of a server that was never scanned', async () => {
    const counts = summary as { no_rule: number; unknown?: number };
    const links = () =>
      [...host().querySelectorAll('.uncovered')].map((link) => [
        link.textContent!.trim(),
        new URL(link.getAttribute('href')!, location.origin).searchParams.get(
          'mcp_rule'
        ),
      ]);
    try {
      Object.assign(counts, { no_rule: 0, unknown: 40 });
      await start();
      await waitUntil(() => links().length);
      expect(links()).to.deep.equal([['Rules unknown · 40', 'unknown']]);
      Object.assign(counts, { no_rule: 3, unknown: 40 });
      await start();
      await waitUntil(() => links().length === 2);
      expect(links()[0]).to.deep.equal(['No rule · 3', 'no_rules']);
    } finally {
      counts.no_rule = 101;
      delete counts.unknown;
    }
  });

  it('keeps seven servers closed, counts independently and reads schemas only on expansion', async () => {
    await start();
    await waitUntil(() => !!host().querySelector('.uncovered'));
    const root = list(host()).shadowRoot!;
    expect(root.querySelectorAll('tr[data-id]')).to.have.length(7);
    expect(
      reads.filter((r) => r.pathname.endsWith('/inventory'))
    ).to.have.length(2);
    expect(reads.some((r) => r.searchParams.has('tools'))).to.equal(false);
    expect(host().querySelector('.count')!.textContent).to.contain('400 tools');
    expect(host().querySelector('.uncovered')!.textContent).to.contain('101');
    expect(host().querySelector('.uncovered')!.getAttribute('href')).to.equal(
      '/console/tools?scope=all&mcp_rule=no_rules'
    );
    expect(root.querySelector('.fact a')?.getAttribute('href')).to.equal(
      '/console/tools?server=s0&mcp_rule=no_rules'
    );
    click(root, '.action button');
    const nested = (): ToolDirectoryList =>
      list(root.querySelector('server-tool-rows')!.shadowRoot!);
    await waitUntil(
      () =>
        !!root.querySelector('server-tool-rows') && nested()?.rows.length === 50
    );
    expect(
      nested().shadowRoot!.querySelectorAll('tr[data-id]').length
    ).to.be.lessThan(50);
    expect(reads.some((r) => r.pathname.includes('/inventory/'))).to.equal(
      false
    );
    click(nested().shadowRoot!, '.action button');
    await waitUntil(() =>
      reads.some((r) => r.pathname.endsWith('/inventory/route0'))
    );
    while (nested().rows.length < 296) {
      const size = nested().rows.length;
      nested().dispatchEvent(new CustomEvent('load-more'));
      await waitUntil(() => nested().rows.length > size);
    }
    expect(new Set(nested().rows.map((row) => row.id)).size).to.equal(296);
    expect(
      nested().shadowRoot!.querySelectorAll('tr[data-id]').length
    ).to.be.lessThan(50);
    expect(
      reads
        .filter((r) => r.searchParams.has('tools'))
        .every((r) => r.searchParams.get('server_id') === 's0')
    ).to.equal(true);
  });

  it('opens the executor simulator from Test a call and binds the upstream route', async () => {
    session.permissions = [...(session.permissions ?? []), 'manage_account'];
    await start('?server=s0');
    await waitUntil(() => !!list(host())?.rows.length);
    host()
      .querySelector('tool-directory-list')!
      .dispatchEvent(
        new CustomEvent('test-call', {
          bubbles: true,
          composed: true,
          detail: {
            ...tools[0],
            name: 'docs_execute',
            upstream_name: 'execute',
            code_executor: true,
            inspection_profile: 'cloudflare',
            shared: false,
          },
        })
      );
    const preview = () =>
      host().querySelector('code-protection-preview') as any;
    await waitUntil(() => !!preview());
    expect(preview().toolId).to.equal('s0/execute');
    expect(preview().profile).to.equal('cloudflare');
    expect(preview().expanded).to.equal(true);
    expect(host().querySelector('effective-access-preview')).to.equal(null);
    expect(writes).to.be.empty;
  });

  it('checks current rule grants after the server tool confirmation', async () => {
    await start('?server=s0');
    await waitUntil(() => !!list(host())?.rows.length);
    const inventory = view.shadowRoot!.querySelector('server-inventory')!;
    inventory.dispatchEvent(
      new CustomEvent('toggle-enabled', {
        detail: {
          tool: { ...tools[0], config_id: 'config' },
          isEnabled: false,
        },
      })
    );
    await waitUntil(() => !!document.querySelector('confirm-dialog'));
    session.permissions = ['view_tools', 'manage_tools', 'view_approvals'];
    await answerConfirmDialog(true);
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(writes).to.be.empty;
  });

  it('keeps tool settings available without linking to an unavailable review', async () => {
    session.permissions = session.permissions!.filter(
      (p) => p !== 'view_approvals'
    );
    await start('?server=s0');
    await waitUntil(() => !!list(host())?.rows.length);
    const root = list(host()).shadowRoot!;
    click(root, '.action button');
    const inspect = () => root.querySelector('inspect-tool')?.shadowRoot;
    const item = () => inspect()?.querySelector('tool-list-item');
    await waitUntil(
      () => !!item()?.shadowRoot?.querySelector('tool-rule-ladder')
    );
    expect(item()!.readOnly).to.equal(false);
    expect(
      item()!.shadowRoot!.querySelector('tool-rule-ladder')!.readOnly
    ).to.equal(true);
    expect(inspect()!.querySelector('[href*="rules/edit"]')).not.to.exist;
    expect(writes).to.be.empty;
  });

  it('keeps inspection without configuration actions for a tools-only manager', async () => {
    session.permissions = session.permissions!.filter(
      (p) => p !== 'manage_policies'
    );
    await start('?server=s0');
    await waitUntil(() => !!list(host())?.rows.length);
    expect(
      host().querySelector(
        'header a[href*="rules/edit"], header sl-button[href*="rules/edit"]'
      )
    ).not.to.exist;
    expect(!!host().querySelector('sl-menu-item[value=import]')).to.be.false;
    const root = list(host()).shadowRoot!;
    click(root, '.action button');
    const inspect = () => root.querySelector('inspect-tool')?.shadowRoot;
    await waitUntil(() => !!inspect()?.querySelector('tool-list-item'));
    expect(inspect()!.querySelector('tool-list-item')!.readOnly).to.equal(true);
    expect(inspect()!.querySelector('[href*="rules/edit"]')).not.to.exist;
    expect(writes).to.be.empty;
  });

  it('reloads a confirmed tool override and reads inheritance after clearing it', async () => {
    await start('?server=s0');
    await waitUntil(() => !!list(host())?.rows.length);
    const root = list(host()).shadowRoot!;
    click(root, '.action button');
    const item = () =>
      root
        .querySelector('inspect-tool')
        ?.shadowRoot?.querySelector('tool-list-item')?.shadowRoot;
    const detailReads = () =>
      reads.filter((url) => url.pathname.endsWith('/inventory/route0')).length;
    const open = async () => {
      await waitUntil(() => !!item()?.querySelector('[label="Tool settings"]'));
      click(item()!, '[label="Tool settings"]');
      await waitUntil(() => !!item()?.querySelector('sl-menu-item'));
      click(item()!, 'sl-menu-item');
      await waitUntil(() => !!item()?.querySelector('sl-radio-group'));
      return item()!.querySelector('sl-radio-group')!;
    };
    for (const [before, after] of [
      ['inherit', 'optional'],
      ['optional', 'inherit'],
    ]) {
      const field = await open();
      expect(field.value).to.equal(before);
      field.value = after;
      field.dispatchEvent(new Event('sl-change'));
      const count = detailReads();
      click(item()!, 'sl-dialog sl-button[variant=primary]');
      await waitUntil(() => detailReads() > count);
    }
    expect((await open()).value).to.equal('inherit');
    expect(override).to.equal(null);
    expect(writes).to.eql([
      '/tool-configurations/config',
      '/tool-configurations/config',
    ]);
  });

  it('retains the page after a failed count and never reports unavailable coverage as zero', async () => {
    failCount = true;
    await start();
    await waitUntil(
      () =>
        !!host().querySelector('[role=alert]') && !!list(host())?.rows.length
    );
    expect(list(host()).rows.length).to.equal(7);
    failCount = false;
    available = false;
    click(host(), '[role=alert] sl-button');
    await waitUntil(() =>
      host().textContent!.includes('coverage is unavailable')
    );
    expect(host().querySelector('.uncovered')).to.equal(null);
    expect(
      reads.filter(
        (r) => !r.searchParams.has('count') && r.pathname.endsWith('/inventory')
      ).length
    ).to.equal(1);
  });

  it('keeps the query and hash when sorting and clears all rows on a revoked scope', async () => {
    await start('?server=s0&mcp_rule=no_rules&keep=yes#anchor');
    await waitUntil(() => !!list(host())?.rows.length);
    expect(
      reads.some((r) => r.searchParams.get('coverage') === 'no_rules')
    ).to.equal(true);
    deny = true;
    list(host()).dispatchEvent(
      new CustomEvent('sort-change', { detail: '-name' })
    );
    await waitUntil(() => session.cache.disposed);
    expect(location.href).to.contain('keep=yes');
    expect(location.hash).to.equal('#anchor');
    expect(view.shadowRoot!.querySelector('server-inventory')).to.equal(null);
  });

  it('reads connected servers independently of filters and mounts one launcher', async () => {
    await start('?dialog=connect&mcp_q=other');
    const launch = new AbortController();
    await view.openConsoleForm({ id: 'server.connect', signal: launch.signal });
    const panel = () =>
      host()
        .querySelector('connect-server')
        ?.shadowRoot?.querySelector('sl-tab-panel[name=connected]');
    await waitUntil(() => panel()?.textContent?.includes('Outside filter'));
    expect(panel()!.querySelectorAll('a')).to.have.length(1);
    expect(host().querySelectorAll('connect-server')).to.have.length(1);
    expect(
      reads.filter((url) => url.pathname.endsWith('/mcp-servers'))
    ).to.have.length(1);
    expect(writes).to.deep.equal([]);
    launch.abort();
    await waitUntil(() => !host().querySelector('connect-server'));
  });

  it('opens the actual dialog on direct entry, returns focus on Escape and respects launch cancellation', async () => {
    await emulateMedia({ reducedMotion: 'reduce' });
    await setViewport({ width: 390, height: 844 });
    await start('?dialog=connect&keep=yes#anchor');
    const dialog = (): Element | null => host().querySelector('connect-server');
    await waitUntil(
      () => !!dialog()?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    await waitUntil(
      () =>
        dialog()
          ?.shadowRoot?.querySelector('sl-dialog')
          ?.shadowRoot?.activeElement?.getAttribute('part') === 'title'
    );
    await sendKeys({ press: 'Escape' });
    await waitUntil(() => !dialog());
    expect(host().activeElement).to.equal(
      host().querySelector('[data-primary]')
    );
    expect(location.search).to.equal('?keep=yes');
    expect(location.hash).to.equal('#anchor');
    const launch = new AbortController();
    await view.openConsoleForm({ id: 'server.connect', signal: launch.signal });
    expect(dialog()).to.exist;
    launch.abort();
    await waitUntil(() => !dialog());
    expect(writes).to.deep.equal([]);
  });

  it('checks a custom address first and retries failed discovery on the saved server including zero tools', async () => {
    await start('?dialog=connect');
    const form = host().querySelector('connect-server')!.shadowRoot!;
    await waitUntil(() => !!form.querySelector('[data-catalog-id=custom]'));
    click(form, '[data-catalog-id=custom]');
    await waitUntil(() => !!form.querySelector('[name=url]'));
    const next = (): void => click(form, 'footer [variant=primary]');
    value(form, 'url', 'file:///invalid');
    next();
    await waitUntil(() => !!form.querySelector('[role=alert]'));
    expect(writes).to.have.length(0);
    value(form, 'url', 'https://example.com/mcp');
    value(form, 'name', 'Documents');
    value(form, 'tool_prefix', '');
    next();
    await waitUntil(() => !!form.querySelector('[name=auth_type]'));
    expect(writes).to.deep.equal(['/mcp-servers/check']);
    next();
    await waitUntil(() => form.textContent!.includes('What this allows'));
    next();
    await waitUntil(() => form.textContent!.includes('discovery unverified'));
    next();
    await waitUntil(() => form.textContent!.includes('0 tools'));
    expect(writes).to.deep.equal([
      '/mcp-servers/check',
      reviewedCreate,
      '/mcp-servers/s0/scan',
    ]);
    expect(form.textContent?.replace(/\s+/g, ' ')).to.contain(
      'No business call has run'
    );
  });

  async function reviewServer(): Promise<ShadowRoot> {
    session.permissions = ['create_mcp_servers'];
    await start('?dialog=connect');
    const form = host().querySelector('connect-server')!.shadowRoot!;
    await waitUntil(() => !!form.querySelector('[data-catalog-id=custom]'));
    click(form, '[data-catalog-id=custom]');
    await waitUntil(() => !!form.querySelector('[name=url]'));
    value(form, 'url', 'https://example.com/mcp');
    value(form, 'name', 'Documents');
    value(form, 'tool_prefix', '');
    const next = (): void => click(form, 'footer [variant=primary]');
    next();
    await waitUntil(() => !!form.querySelector('[name=auth_type]'));
    next();
    await waitUntil(() => form.textContent!.includes('What this allows'));
    return form;
  }

  it('keeps scan permission separate on a create-only launch', async () => {
    const form = await reviewServer();
    const dialog = form.host as ConnectServer;
    const fetchWithAuth = sinon.spy(dialog._api.fetchWithAuth);
    dialog._api = { ...dialog._api, fetchWithAuth };
    click(form, 'footer [variant=primary]');
    await waitUntil(() => form.textContent!.includes('discovery unverified'));
    expect(form.textContent).to.contain('Ask an account admin');
    expect(form.textContent).not.to.contain('Scan tools');
    expect(reads.some((url) => url.pathname.endsWith('/inventory'))).to.be
      .false;
    expect(writes).to.deep.equal(['/mcp-servers/check', reviewedCreate]);
    expect(fetchWithAuth.firstCall.args[1]).to.include({
      noReplay: true,
      retryAuth: false,
    });
    expect(createRequest?.redirect).to.equal('error');
    expect(JSON.parse(String(createRequest?.body))).to.deep.equal({
      name: created.name,
      url: created.url,
      auth_type: 'none',
      auth_config: null,
      connection_mode: 'shared',
      tool_prefix: null,
      transport: 'http-streaming',
    });
  });

  it('stops reviewed creation when permission is withdrawn after review', async () => {
    const form = await reviewServer();
    session.permissions = [];
    click(form, 'footer [variant=primary]');
    await waitUntil(() => form.querySelector('[role=alert]'));
    expect(form.textContent).to.contain('access');
    expect(writes).to.deep.equal(['/mcp-servers/check']);
  });

  it('stops reviewed creation on a late receipt after permission loss', async () => {
    const form = await reviewServer();
    create = async () => {
      session.permissions = [];
      return response(created, 201);
    };
    click(form, 'footer [variant=primary]');
    await waitUntil(() => form.querySelector('[role=alert]'));
    expect(form.textContent).to.include('may have been saved');
    expect(writes).to.deep.equal(['/mcp-servers/check', reviewedCreate]);
  });

  for (const [outcome, reply, advice] of [
    ['older route', () => response({}, 404), 'updated API'],
    ['unsupported method', () => response({}, 405), 'updated API'],
    ['stale prefix', () => response({}, 409), 'name or prefix'],
    ['permission loss', () => response({}, 403), 'access'],
    ['expired session', () => response({}, 401), 'access'],
    ['invalid settings', () => response({}, 422), 'settings'],
    ['interrupted save', () => response({}, 503), 'may have been saved'],
    [
      'empty receipt',
      () => new Response(null, { status: 204 }),
      'may have been saved',
    ],
    [
      'unreadable receipt',
      () => new Response('{', { status: 201 }),
      'may have been saved',
    ],
    [
      'lost reply',
      () => Promise.reject(new TypeError()),
      'may have been saved',
    ],
    [
      'incomplete receipt',
      () => response({ id: server.id }, 201),
      'may have been saved',
    ],
    [
      'wrong prefix',
      () => response({ ...created, tool_prefix: 'other' }, 201),
      'may have been saved',
    ],
    [
      'wrong owner',
      () => response({ ...created, owner_user_id: 'other' }, 201),
      'may have been saved',
    ],
  ] as const) {
    it(
      'stops reviewed creation without fallback or replay on ' + outcome,
      async () => {
        const form = await reviewServer();
        create = async () => reply();
        const submit = form.querySelector<HTMLButtonElement>(
          'footer [variant=primary]'
        )!;
        submit.click();
        submit.click();
        await waitUntil(() => form.querySelector('[role=alert]'));
        expect(form.querySelector('[role=alert]')!.textContent).to.contain(
          advice
        );
        expect(form.textContent).to.include('What this allows');
        expect(submit.disabled).to.equal(true);
        submit.click();
        expect(writes).to.deep.equal(['/mcp-servers/check', reviewedCreate]);
      }
    );
  }

  it('does not open a stale launcher or the classic remembered tab', async () => {
    localStorage.setItem('preloop.tools.tab', 'native');
    try {
      await start();
      const request = new AbortController();
      request.abort();
      await view.openConsoleForm({
        id: 'server.connect',
        signal: request.signal,
      });
      expect(host().querySelector('connect-server')).to.equal(null);
      await waitUntil(() => list(host())?.rows.length === 7);
      expect(reads.some((r) => r.pathname.endsWith('/tools'))).to.be.false;
    } finally {
      localStorage.removeItem('preloop.tools.tab');
    }
  });

  it('keeps the classic frame off the new inventory', async () => {
    setNewConsoleForTest(false);
    await start();
    expect(view.shadowRoot!.querySelector('server-inventory')).to.equal(null);
    expect(view.shadowRoot!.querySelector('view-header')).to.exist;
    expect(reads.some((url) => url.pathname.endsWith('/inventory'))).to.equal(
      false
    );
  });

  it('withholds disallowed forms and tool reads', async () => {
    session.permissions = [];
    await start('?dialog=connect');
    expect(host().querySelector('connect-server')).to.equal(null);
    expect(host().textContent).to.contain('cannot view');
    expect(reads).to.have.length(0);
  });

  it('reviews strict read-only with no built-ins and requires confirmation before saving', async () => {
    await start('/tool-sets?dialog=create');
    const root = view
      .shadowRoot!.querySelector('tool-sets-panel')!
      .shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
    await waitUntil(
      () => !!list(root)?.shadowRoot?.querySelector('.choice input')
    );
    value(root, 'name', 'Read');
    click(list(root).shadowRoot!, '.choice input');
    const next = (): void => click(root, 'footer [variant=primary]');
    next();
    await waitUntil(() => root.textContent!.includes('Strict read-only'));
    next();
    await waitUntil(() => root.textContent!.includes('What this allows'));
    expect(reviewBody).to.deep.include({
      read_only: true,
      include_builtins: false,
      slug: 'read',
    });
    expect(reviewBody?.members).to.deep.equal([
      { mcp_server_id: 's0', tool_name: 'read_0' },
    ]);
    expect(writes).to.deep.equal(['/tool-sets/review']);
    next();
    await waitUntil(() => writes.includes('/tool-sets'));
    expect(writes).to.deep.equal(['/tool-sets/review', '/tool-sets']);
  });

  it('reviews a conditional tool decision and the approval default together', async () => {
    await start('/tool-sets?dialog=create');
    const root = view
      .shadowRoot!.querySelector('tool-sets-panel')!
      .shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
    const choices = () =>
      list(root)?.shadowRoot?.querySelectorAll<HTMLInputElement>(
        '.choice input'
      );
    await waitUntil(() => choices()?.[1]);
    value(root, 'name', 'Changes');
    choices()![1].click();
    const select = () =>
      list(root)?.shadowRoot?.querySelector<HTMLSelectElement>(
        '.choice select'
      );
    await waitUntil(select);
    select()!.value = 'code_no_delete';
    select()!.dispatchEvent(new Event('change'));
    const next = (): void => click(root, 'footer [variant=primary]');
    next();
    await waitUntil(() => root.querySelector('input[name=mode]'));
    [...root.querySelectorAll<HTMLInputElement>('input[name=mode]')]
      .find((r) => r.value === 'approval')!
      .click();
    next();
    await waitUntil(() => !!reviewBody);
    expect(reviewBody).to.deep.include({
      read_only: false,
      approve_changes: true,
    });
    expect(reviewBody?.rules).to.deep.equal([
      {
        mcp_server_id: 's0',
        tool_name: 'read_1',
        decision: 'require_approval',
        preset: 'code_no_delete',
      },
    ]);
    expect(writes).to.deep.equal(['/tool-sets/review']);
  });

  it('does not turn a missing selection into a blank creation form', async () => {
    await start('/tool-sets?set=gone');
    const root = view
      .shadowRoot!.querySelector('tool-sets-panel')!
      .shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
    await waitUntil(() =>
      root.textContent!.includes('Could not load this tool set')
    );
    expect(root.querySelector('sl-input[name=name]')).to.equal(null);
    expect(writes).to.deep.equal([]);
  });

  it('keeps unauthorized set listings out of the editor without losing the frame', async () => {
    deny = true;
    await start('/tool-sets?dialog=create');
    const root = view
      .shadowRoot!.querySelector('tool-sets-panel')!
      .shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
    await waitUntil(() =>
      root.textContent!.includes('cannot manage tool sets')
    );
    expect(root.querySelector('sl-dialog')).to.equal(null);
    const mine = root.querySelector('[aria-label="Your tool sets"]');
    expect(mine?.textContent).to.include('Direct assignment');
    expect(mine?.textContent).to.include('Team Review');
    expect(root.querySelector('[data-create]')).to.equal(null);
    expect(session.cache.disposed).to.equal(false);
  });

  it('requires a current projection and removes the sample after a refused grant', async () => {
    assignments = true;
    failProjection = true;
    await start('/tool-sets');
    const root = view
      .shadowRoot!.querySelector('tool-sets-panel')!
      .shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
    await waitUntil(
      () => !!list(root)?.shadowRoot?.querySelector('.action button')
    );
    click(list(root).shadowRoot!, '.action button');
    await waitUntil(
      () => !!list(root).shadowRoot!.querySelector('.details sl-button')
    );
    const grant = [
      ...list(root).shadowRoot!.querySelectorAll('sl-button'),
    ].find((b) => b.textContent?.includes('Who uses this tool set'))!;
    grant.click();
    const callers = (): ShadowRoot | undefined =>
      root.querySelector('sl-dialog tool-directory-list')?.shadowRoot ??
      undefined;
    await waitUntil(() => !!callers()?.querySelector('.choice sl-button'));
    expect(
      list(root).shadowRoot!.querySelector('a.assign')?.getAttribute('href')
    ).to.equal('/console/people/access?give=&set=selection');
    const links = [...callers()!.querySelectorAll('sl-button[href]')].map(
      (link) => link.getAttribute('href')
    );
    expect(links).to.deep.equal(
      ['users', 'teams', 'agents'].map(
        (kind) =>
          '/console/people/access?give=u&kind=' +
          kind +
          '&set=' +
          (kind === 'teams' ? 'clear' : 'selection')
      )
    );
    click(callers()!, '.choice sl-button');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    const confirm = () =>
      root.querySelector('footer sl-button[variant=primary]')!;
    expect(confirm().disabled).to.equal(true);
    expect(root.querySelector('what-this-allows')).to.equal(null);
    failProjection = false;
    const retry = [...root.querySelectorAll('sl-button')].find((b) =>
      b.textContent?.includes('Check again')
    )!;
    retry.click();
    await waitUntil(
      () => !!root.querySelector('what-this-allows') && !confirm().disabled
    );
    expect(root.textContent).to.contain('refused by Read only');
    confirm().click();
    await waitUntil(() => root.textContent!.includes('Assignment changed'));
    expect(root.querySelector('what-this-allows')).to.equal(null);
    expect(confirm().disabled).to.equal(true);
    expect(writes.filter((p) => p.includes('/clients/1/'))).to.have.length(1);
  });

  it('keeps the Connections alias out of the tools inventory and the classic remembered tab', async () => {
    session = {
      ...session,
      permissions: [
        ...(session.permissions ?? []),
        'manage_policies',
        'view_policies',
      ],
    };
    setConsoleSession(session);
    localStorage.setItem('preloop.tools.tab', 'native');
    try {
      history.replaceState(null, '', '/console/agents/connections');
      view = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const connections =
        view.shadowRoot!.querySelector<ConnectionsView>('connections-view')!;
      expect(connections).to.exist;
      expect(view.shadowRoot!.querySelector('connected-mcp-clients')).to.equal(
        null
      );
      await connections.updateComplete;
      const header = connections.shadowRoot!.querySelector('view-header')!;
      expect(header.getAttribute('headerText')).to.equal('Connections');
      expect(header.getAttribute('description')).to.include('provider sign-in');
      await setViewport({ width: 390, height: 844 });
      await waitUntil(
        () =>
          connections
            .querySelector('sl-button[slot=trigger]')!
            .getBoundingClientRect().height >= 44
      );
      expect(
        header.querySelector('[variant="primary"]')?.textContent?.trim()
      ).to.equal('Connect an agent');
      expect(
        Array.from(connections.querySelectorAll('sl-menu-item'), (item) =>
          item.getAttribute('value')
        )
      ).to.deep.equal(['setup', 'connect', 'import', 'export']);
      expect(reads.some((url) => url.pathname.endsWith('/inventory'))).to.equal(
        false
      );
    } finally {
      localStorage.removeItem('preloop.tools.tab');
    }
  });
});
