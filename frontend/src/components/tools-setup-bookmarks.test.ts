import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import { resumeSetupAddress, SETUP_RESUME } from './connection-setup-page';
import {
  anyOf,
  builtinTools,
  inventoryFilters,
  toolsRoute,
  useToolsDirectory,
} from './tools-route';
import '../views/authed/tools-view';
import type { ToolsView } from '../views/authed/tools-view';

const original = location.href;
const builtin = (name: string, extra: Record<string, unknown> = {}) => ({
  name,
  description: name,
  source: 'builtin',
  source_id: null,
  source_name: 'Preloop',
  is_enabled: true,
  is_supported: true,
  unsupported_reason: null,
  config_id: null,
  approval_workflow_id: null,
  has_approval_condition: false,
  access_rules: [],
  required_tracker_types: [],
  ...extra,
});

describe('Old Tools setup and multi-select bookmarks in the new frame', () => {
  let session: ConsoleSession;
  let reads: string[];
  let writes: string[];
  let view: ToolsView;
  const root = (): ShadowRoot => view.shadowRoot!;
  const inner = (tag: string): ShadowRoot | null | undefined =>
    root().querySelector(tag)?.shadowRoot;
  const start = async (query: string, on = true): Promise<void> => {
    setNewConsoleForTest(on);
    history.replaceState(null, '', '/console/tools' + query);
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
        'view_policies',
        'create_mcp_servers',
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
    reads = [];
    writes = [];
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const path = url.pathname.replace(/^\/api\/v1/, '');
      if (init?.method && init.method !== 'GET') {
        writes.push(path);
        return Response.json({});
      }
      reads.push(path + url.search);
      if (path === '/auth/users/me')
        return Response.json({
          id: 'u1',
          username: 'jane',
          permissions: session.permissions,
        });
      if (path === '/approval-workflows' || path === '/tool-sets')
        return Response.json([]);
      if (path === '/account/governance-defaults')
        return Response.json({
          defaults: { native_tool_approvals: 'enforce' },
          override_agent_ids: [],
        });
      if (path === '/tools/summary')
        return Response.json([
          builtin('search'),
          builtin('estimate', { is_supported: false }),
          builtin('update_issue', { is_enabled: false }),
        ]);
      if (path === '/mcp-servers')
        return Response.json([
          { id: 's1', name: 'Docs', status: 'active', auth_type: 'none' },
        ]);
      if (path === '/tool-sets/mine')
        return Response.json({ can_manage: true, assignments: [] });
      if (url.searchParams.get('count') === 'true')
        return Response.json({ total: 2, matched: 2, tools: 2, no_rule: 0 });
      if (path === '/mcp-servers/inventory' && url.searchParams.has('servers'))
        return Response.json({
          items: [
            { id: 's1', name: 'Docs' },
            { id: 's2', name: 'Tickets' },
          ],
          next_cursor: null,
        });
      return Response.json({ items: [], next_cursor: null });
    });
  });
  afterEach(() => {
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    sessionStorage.removeItem(SETUP_RESUME);
    history.replaceState(null, '', original);
  });

  it('keeps only the advanced editor on the original page', () => {
    const p = (q: string): URLSearchParams => new URLSearchParams(q);
    for (const q of [
      'setup=mcp',
      'setup=access',
      'mcp_rule=no_rules&mcp_rule=require_approval',
      'tab=native&native_rule=allowed&native_rule=blocked',
    ])
      expect(useToolsDirectory('/console/tools', p(q)), q).to.be.true;
    expect(useToolsDirectory('/console/tools', p('editor=advanced'))).to.be
      .false;
    const can = ['view_tools', 'view_mcp_servers'];
    expect(toolsRoute('/console/tools', p('setup=mcp'), can)?.heading).to.equal(
      'Connection setup'
    );
    expect(
      toolsRoute('/console/tools', p('setup=access'), can)?.heading
    ).to.equal('Tool sets');
    expect(
      toolsRoute(
        '/console/tools',
        p('mcp_status=enabled&mcp_status=disabled'),
        can
      )?.heading
    ).to.equal('All tools');
  });

  it('keeps every repeated value: any of one key, all of the keys', () => {
    const p = new URLSearchParams(
      'mcp_rule=no_rules&mcp_rule=require_approval&mcp_rule=no_rules' +
        '&mcp_server=preloop&mcp_server=s1&mcp_server=s2&mcp_status=enabled'
    );
    expect(anyOf(p)).to.deep.equal({
      mcp_server: ['preloop', 's1', 's2'],
      mcp_rule: ['no_rules', 'require_approval'],
    });
    const f = inventoryFilters(p, '');
    expect(f.coverage).to.equal('');
    expect(f.coverages).to.equal('no_rules,require_approval');
    expect(f.servers).to.equal('s1,s2');
    expect(f.status).to.equal('enabled');
    expect(builtinTools(p)).to.be.false;
    expect(builtinTools(new URLSearchParams('mcp_server=preloop'))).to.be.true;
  });

  it('opens connection setup in the new frame without writing', async () => {
    await start('?setup=mcp&setup_service=s1');
    await waitUntil(() =>
      inner('connection-setup-page')?.querySelector('mcp-connection-setup')
    );
    const page = inner('connection-setup-page')!;
    expect(page.querySelector('h1')!.textContent).to.equal('Connection setup');
    expect(page.querySelector('a[href="/console/tools"]')).to.exist;
    expect(root().querySelector('view-header')).to.not.exist;
    const body = page.querySelector('mcp-connection-setup')!;
    await waitUntil(() => body.servers.length === 1);
    expect(body.serverId).to.equal('s1');
    expect(writes).to.deep.equal([]);
    expect(reads.some((r) => r.startsWith('/mcp-servers?'))).to.be.false;
  });

  it('closes setup back to Tools and returns after provider sign-in', async () => {
    await start('?setup=mcp');
    await waitUntil(() =>
      inner('connection-setup-page')?.querySelector('mcp-connection-setup')
    );
    sessionStorage.setItem(SETUP_RESUME, 'discovery:s1');
    inner('connection-setup-page')!
      .querySelector('mcp-connection-setup')!
      .dispatchEvent(new CustomEvent('setup-close'));
    await waitUntil(() => !location.search.includes('setup'));
    expect(sessionStorage.getItem(SETUP_RESUME)).to.equal(null);
    sessionStorage.setItem(SETUP_RESUME, 'discovery:s1');
    expect(
      resumeSetupAddress(location.origin + '/console/tools#setup_mcp=success')
    ).to.contain('setup=mcp&setup_service=s1');
    expect(sessionStorage.getItem(SETUP_RESUME)).to.equal(null);
    expect(resumeSetupAddress(location.origin + '/console/tools')).to.equal(
      null
    );
  });

  it('returns to setup when a connection is added without sign-in', async () => {
    await start('?setup=mcp');
    await waitUntil(() =>
      inner('connection-setup-page')?.querySelector('mcp-connection-setup')
    );
    inner('connection-setup-page')!
      .querySelector('mcp-connection-setup')!
      .dispatchEvent(new CustomEvent('setup-add-server'));
    await waitUntil(() =>
      inner('server-inventory')?.querySelector('connect-server')
    );
    expect(sessionStorage.getItem(SETUP_RESUME)).to.equal('discovery:');
    inner('server-inventory')!
      .querySelector('connect-server')!
      .dispatchEvent(new CustomEvent('close-modal', { detail: true }));
    await waitUntil(() =>
      inner('connection-setup-page')?.querySelector('mcp-connection-setup')
    );
    expect(location.search).to.equal('?setup=mcp');
    expect(sessionStorage.getItem(SETUP_RESUME)).to.equal(null);
    expect(
      resumeSetupAddress(location.origin + '/console/tools#setup_mcp=success')
    ).to.equal(null);
    expect(writes).to.deep.equal([]);
  });

  it('opens access setup on the tool set directory', async () => {
    await start('?setup=access');
    await waitUntil(() => root().querySelector('tool-sets-panel'));
    const panel = root().querySelector('tool-sets-panel') as unknown as {
      session?: ConsoleSession;
    };
    expect(panel.session).to.equal(session);
    expect(root().querySelector('view-header')).to.not.exist;
  });

  it('sends repeated server filters as lists and shows each value', async () => {
    await start(
      '?mcp_rule=no_rules&mcp_rule=require_approval&mcp_server=s1&mcp_server=s2'
    );
    await waitUntil(
      () =>
        inner('server-inventory')?.querySelectorAll('[data-any-of]').length ===
        4
    );
    const listed = reads.find(
      (r) => r.startsWith('/mcp-servers/inventory?') && r.includes('tools=true')
    )!;
    const sent = new URLSearchParams(listed.split('?')[1]);
    expect(sent.get('coverages')).to.equal('no_rules,require_approval');
    expect(sent.get('servers')).to.equal('s1,s2');
    expect(sent.has('coverage')).to.be.false;
    const host = inner('server-inventory')!;
    await waitUntil(() => host.textContent!.includes('Tickets'));
    expect(host.querySelector('h1')!.textContent).to.contain('All tools');
    host
      .querySelector('[data-any-of="mcp_rule=no_rules"]')!
      .dispatchEvent(new CustomEvent('sl-remove'));
    await waitUntil(() => location.search.split('mcp_rule').length === 2);
    expect(
      new URLSearchParams(location.search).getAll('mcp_rule')
    ).to.deep.equal(['require_approval']);
    expect(
      new URLSearchParams(location.search).getAll('mcp_server')
    ).to.have.length(2);
  });

  it('filters repeated built-in values as a union', async () => {
    await start(
      '?mcp_server=preloop&mcp_status=enabled&mcp_status=unavailable'
    );
    await waitUntil(() =>
      inner('builtin-tools')
        ?.querySelector('.count')
        ?.textContent?.includes('2 of 3')
    );
    expect(
      inner('builtin-tools')!.querySelectorAll('[data-any-of]')
    ).to.have.length(2);
  });

  it('sends repeated native filters as lists', async () => {
    await start('/native?native_rule=allowed&native_rule=blocked');
    await waitUntil(() =>
      reads.some((r) => r.includes('kind=native') && r.includes('states='))
    );
    const sent = new URLSearchParams(
      reads.find((r) => r.includes('kind=native'))!.split('?')[1]
    );
    expect(sent.get('states')).to.equal('Allowed,Blocked');
    expect(sent.get('state')).to.equal(null);
    await waitUntil(
      () =>
        inner('rule-directory')?.querySelectorAll('[data-any-of]').length === 2
    );
  });

  it('keeps the original page with the new console off', async () => {
    await start('?setup=mcp', false);
    await waitUntil(() => root().querySelector('view-header'));
    expect(root().querySelector('connection-setup-page')).to.not.exist;
  });
});
