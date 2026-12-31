import { memberToken } from '../test-helpers/member-token';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { consoleHref, consolePanel } from '../console-route-aliases';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import { Router } from '../router';
import type { MemberAccess } from '../services/tool-sets';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import {
  clearRuleSuggestions,
  pendingRuleSuggestions,
  rememberRuleSuggestions,
} from '../utils/pending-rule-suggestions';
import {
  rememberSetup,
  resumeSetupAddress,
  SETUP_RESUME,
} from './connection-setup-page';
import { navOwner } from './console-navigation';
import type { ToolsEditorComponent } from './tools-editor-component';
import {
  anyOf,
  builtinTools,
  inventoryFilters,
  toolsRoute,
  useToolsDirectory,
} from './tools-route';
import { invalidateUserProfileCache } from '../api';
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
  let mine: MemberAccess;
  let router: Router | undefined;
  let failed: string;
  let hold: Promise<void> | undefined;
  let servers: {
    id: string;
    name: string;
    status: string;
    auth_type: string;
    connection_mode?: string;
    connection_state?: string;
    member_connection_state?: string | null;
    is_shared?: boolean;
  }[];
  let serviceAllowed: boolean | undefined;
  const setupBody = ():
    HTMLElementTagNameMap['mcp-connection-setup'] | null | undefined =>
    inner('connection-setup-page')?.querySelector('mcp-connection-setup');
  const service = (): HTMLSelectElement | null | undefined =>
    setupBody()?.shadowRoot?.querySelector<HTMLSelectElement>(
      'li:first-child select'
    );
  const openSets = (): HTMLAnchorElement | null | undefined =>
    setupBody()?.shadowRoot?.querySelector<HTMLAnchorElement>(
      'a[href^="/console/tools/tool-sets"]'
    );
  const resume = (): HTMLAnchorElement | null | undefined =>
    directory()?.querySelector<HTMLAnchorElement>('a[href*="setup=mcp"]');
  const directory = (): ShadowRoot | undefined =>
    inner('tool-sets-panel')?.querySelector('tool-set-directory')?.shadowRoot ??
    undefined;
  const wizard = (): ShadowRoot | null | undefined =>
    directory()?.querySelector('grant-access-wizard')?.shadowRoot;
  const choices = (): number =>
    wizard()?.querySelectorAll('input[name=path]').length ?? 0;
  const agentButton = (): HTMLElement | null =>
    inner('server-inventory')!.querySelector(
      'header sl-button[data-connect-agent]'
    );
  const connect = (): void => agentButton()!.click();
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
    localStorage.setItem('accessToken', memberToken(1, 'operator'));
    setConsoleSession(session);
    reads = [];
    writes = [];
    mine = { can_manage: true, assignments: [] };
    failed = '';
    hold = undefined;
    serviceAllowed = undefined;
    servers = [{ id: 's1', name: 'Docs', status: 'active', auth_type: 'none' }];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const path = url.pathname.replace(/^\/api\/v1/, '');
      const method =
        init?.method ?? (input instanceof Request ? input.method : 'GET');
      if (method !== 'GET') {
        writes.push(path);
        return Response.json({});
      }
      reads.push(path + url.search);
      if (failed === path) return Response.json({}, { status: 503 });
      if (path === '/roles') return Response.json({ roles: [] });
      if (path === '/teams') return Response.json({ teams: [] });
      if (path === '/tool-sets/callers' || path === '/upstream-connections')
        return Response.json([]);
      if (path === '/auth/users/me')
        return Response.json({
          id: session.cache.scope.effectivePerson,
          account_id: session.cache.scope.account,
          username: 'jane',
          permissions: session.permissions,
        });
      if (path === '/tool-sets' && !mine.can_manage)
        return Response.json({}, { status: 403 });
      if (path === '/approval-routes' || path === '/tool-sets')
        return Response.json([]);
      if (path === '/account/governance-defaults')
        return Response.json({
          defaults: { native_tool_approvals: 'enforce' },
          override_agent_ids: [],
        });
      if (path === '/tools/summary' && mine.assignments.length)
        return Response.json([
          builtin('read', { in_tool_sets: true }),
          builtin('update', { in_tool_sets: false }),
          ...(serviceAllowed !== undefined
            ? [
                builtin('list', {
                  source: 'mcp',
                  source_id: 's1',
                  in_tool_sets: serviceAllowed,
                }),
              ]
            : []),
        ]);
      if (path === '/tools/summary')
        return Response.json([
          builtin('search'),
          builtin('estimate', { is_supported: false }),
          builtin('update_issue', { is_enabled: false }),
        ]);
      if (path === '/agents/connections/setup')
        return Response.json({
          member: 'operator',
          bound: null,
          slug: null,
          sets: [],
          servers: servers.map((s) => ({
            id: s.id,
            name: s.name,
            auth: s.auth_type,
            mode: s.connection_mode,
            state: s.member_connection_state,
          })),
        });
      if (path === '/mcp-servers') return Response.json(servers);
      if (path === '/tool-sets/mine') {
        const snapshot = Response.json(mine);
        await hold;
        return snapshot;
      }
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
    router?.unsubscribe();
    router = undefined;
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    sessionStorage.removeItem(SETUP_RESUME);
    clearRuleSuggestions();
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

  it('does not fetch or pass on a service when its inventory cannot be read', async () => {
    session.permissions = ['view_tools'];
    await start('?tab=clients&setup=mcp&setup_service=s1');
    await waitUntil(() => setupBody());
    expect(setupBody()!.serverId).to.equal('');
    expect(service()).not.to.exist;
    expect(reads).not.to.include('/mcp-servers');
    expect(
      inner('connection-setup-page')!.querySelector(
        'nav a[href*="setup_service"]'
      )
    ).not.to.exist;
    expect(writes).to.deep.equal([]);
  });

  it('closes setup back to Tools and returns after provider sign-in', async () => {
    await start('?setup=mcp');
    await waitUntil(() =>
      inner('connection-setup-page')?.querySelector('mcp-connection-setup')
    );
    rememberSetup('discovery:s1', session);
    inner('connection-setup-page')!
      .querySelector('mcp-connection-setup')!
      .dispatchEvent(new CustomEvent('setup-close'));
    await waitUntil(() => !location.search.includes('setup'));
    expect(sessionStorage.getItem(SETUP_RESUME)).to.equal(null);
    rememberSetup('discovery:s1', session);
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
    expect(sessionStorage.getItem(SETUP_RESUME)).to.match(/^discovery::/);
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

  it('opens a real choice from Give access and restores the filtered directory on Back', async () => {
    setNewConsoleForTest(true);
    const url = '/console/tools/tool-sets?q=docs&state=active#saved';
    history.replaceState(null, '', url);
    const outlet = await fixture<HTMLDivElement>(html`<div></div>`);
    router = new Router(outlet);
    await router.setRoutes(
      ['/console/tools', '/console/tools/tool-sets'].map((path) => ({
        path,
        component: 'tools-view',
      }))
    );
    view = outlet.querySelector('tools-view')!;
    const give = (): HTMLAnchorElement | null | undefined =>
      directory()
        ?.querySelector('sl-button[href="/console/tools?setup=access"]')
        ?.shadowRoot?.querySelector('a');
    await waitUntil(() => give());
    give()!.click();
    await waitUntil(() => {
      view = outlet.querySelector('tools-view')!;
      return choices() === 2;
    });
    expect(location.search).to.equal('?setup=access');
    await waitUntil(() => wizard()?.activeElement?.matches('input[name=path]'));
    expect(wizard()!.textContent).to.contain('An agent');
    expect(root().querySelector('view-header')).to.not.exist;
    history.back();
    await waitUntil(() => {
      view = outlet.querySelector('tools-view')!;
      return location.href.endsWith(url) && give() && !wizard();
    });
    await waitUntil(() => give()?.matches(':focus'));
    history.forward();
    await waitUntil(() => {
      view = outlet.querySelector('tools-view')!;
      return choices() === 2;
    });
    expect(writes).to.deep.equal([]);
  });

  it('clears only setup on cancel from a saved nested link and keeps other bookmarks', async () => {
    await start('/tool-sets?setup=access&q=docs#saved');
    await waitUntil(() => choices() === 2);
    [...wizard()!.querySelectorAll('sl-button')]
      .find((b) => b.textContent?.trim() === 'Cancel')!
      .click();
    await waitUntil(() => !wizard());
    expect(location.href).to.match(/\/tools\/tool-sets\?q=docs#saved$/);
    expect(directory()?.querySelector('sl-dialog')).to.be.null;
    expect(writes).to.deep.equal([]);
  });

  it('keeps explicit setup on Tools through link conversion, skeleton and mount', async () => {
    await start('?tab=clients&setup=mcp');
    await waitUntil(() => service());
    for (const step of ['mcp', 'access']) {
      const search = '?tab=clients&setup=' + step + '&editor=advanced#saved';
      const params = new URLSearchParams(search.split('#')[0]);
      const path = '/console/tools';
      expect(consoleHref(path + search)).to.equal(path + search);
      expect(navOwner(path, search.split('#')[0])).to.equal('tools');
      expect(toolsRoute(path, params, session.permissions)?.heading).to.equal(
        step === 'mcp' ? 'Connection setup' : 'Tool sets'
      );
      history.replaceState(null, '', path + search);
      view.onAfterEnter();
      await waitUntil(() => (step === 'mcp' ? service() : choices() === 2));
      expect(root().querySelector('connections-view,view-header')).to.be.null;
    }
    expect(consoleHref('/console/tools?tab=clients')).to.equal(
      '/console/agents/connections?tab=clients'
    );
    expect(
      consolePanel(
        '/console/agents/connections',
        new URLSearchParams('setup=mcp')
      )
    ).to.equal('clients');
    expect(writes).to.deep.equal([]);
  });

  it('continues from Tool sets with only the selected service, including Back and Forward', async () => {
    setNewConsoleForTest(true);
    servers.push({ ...servers[0], id: 's2', name: 'Records' });
    const url =
      '/console/tools?tab=clients&setup=mcp&dialog=connect&return_url=ignored#saved';
    history.replaceState(null, '', url);
    const outlet = await fixture<HTMLDivElement>(html`<div></div>`);
    router = new Router(outlet);
    await router.setRoutes(
      ['/console/tools', '/console/tools/tool-sets'].map((path) => ({
        path,
        component: 'tools-view',
      }))
    );
    const mounted = (): boolean =>
      !!(view = outlet.querySelector('tools-view')!);
    await waitUntil(() => mounted() && openSets());
    service()!.value = 's2';
    service()!.dispatchEvent(new Event('change'));
    await waitUntil(() => setupBody()?.serverId === 's2');
    expect(openSets()!.textContent).to.contain('Open Tool sets');
    expect(openSets()!.getAttribute('href')).to.equal(
      '/console/tools/tool-sets?setup_return=mcp&setup_service=s2'
    );
    openSets()!.click();
    await waitUntil(() => mounted() && resume());
    expect(wizard()).not.to.exist;
    expect(resume()!.getAttribute('href')).to.equal(
      '/console/tools?setup=mcp&setup_service=s2'
    );
    await waitUntil(() => directory()?.querySelector('[data-create]'));
    const create = directory()!.querySelector<HTMLElement>('[data-create]')!;
    create.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => directory()?.querySelector('sl-dialog[open]'));
    await sendKeys({ press: 'Escape' });
    await waitUntil(() => !directory()?.querySelector('sl-dialog'));
    expect(resume()!.search).to.equal('?setup=mcp&setup_service=s2');
    history.back();
    await waitUntil(() => mounted() && service()?.value === 's2');
    expect(location.hash).to.equal('#saved');
    history.forward();
    await waitUntil(() => mounted() && resume());
    resume()!.click();
    await waitUntil(() => mounted() && service()?.value === 's2');
    expect(location.search).to.equal('?setup=mcp&setup_service=s2');
    expect(location.hash).to.equal('');
    expect(reads.filter((r) => r === '/mcp-servers')).to.have.length(3);
    expect(reads).not.to.include('/tool-sets/callers');
    expect(writes).to.deep.equal([]);
  });

  it('keeps disabled and unreadable services out of the directory handoff', async () => {
    servers[0].status = 'disabled';
    await start('?setup=mcp&setup_service=s1');
    await waitUntil(() => openSets());
    expect(setupBody()!.shadowRoot!.textContent).to.contain(
      'service is disabled'
    );
    expect(openSets()!.search).to.equal('?setup_return=mcp');
    servers = [];
    setupBody()!.dispatchEvent(new CustomEvent('setup-refresh'));
    await waitUntil(() => !service() && openSets());
    expect(setupBody()!.serverId).to.equal('');
    expect(openSets()!.search).to.equal('?setup_return=mcp');
    expect(writes).to.deep.equal([]);
  });

  it('forgets pending sign-in across accounts and leaves a plain personal link on the server', async () => {
    await start('?setup=mcp&setup_service=s1');
    await waitUntil(() => service());
    setupBody()!.dispatchEvent(
      new CustomEvent('setup-personal-action', { detail: 's1' })
    );
    expect(sessionStorage.getItem(SETUP_RESUME)).to.include('personal:s1');
    session = {
      ...session,
      cache: new ConsoleReadCache({ ...session.cache.scope, account: 'other' }),
    };
    setConsoleSession(session);
    history.replaceState(
      null,
      '',
      '/console/tools?connect=s1&result=connected'
    );
    view.onAfterEnter();
    await waitUntil(() => inner('server-inventory'));
    expect(setupBody()).not.to.exist;
    expect(location.search).to.equal('?connect=s1');
    expect(sessionStorage.getItem(SETUP_RESUME)).to.be.null;
    expect(writes).to.deep.equal([]);
  });

  it('drops stale selections and never turns a return parameter into an action or URL', async () => {
    await start(
      '/tool-sets?setup_return=mcp&setup_service=gone&code=ignored&return_url=ignored#old'
    );
    await waitUntil(() => directory()?.querySelector('[data-give]'));
    expect(resume()?.getAttribute('href')).to.equal(
      '/console/tools?setup=mcp&setup_service=gone'
    );
    history.replaceState(null, '', resume()!.href);
    view.onAfterEnter();
    await waitUntil(() => openSets());
    expect(service()!.value).to.equal('');
    expect(setupBody()!.serverId).to.equal('');
    expect(openSets()!.search).not.to.include('gone');
    for (const search of [
      'setup_return=https://example.com',
      'setup_return=mcp&setup_service=bad%26dialog%3Dconnect',
      'setup_service=s1',
    ]) {
      history.replaceState(null, '', '/console/tools/tool-sets?' + search);
      view.onAfterEnter();
      await waitUntil(() => directory()?.querySelector('[data-give]'));
      expect(resume()?.href ?? '').not.to.match(/example|dialog|setup_service/);
    }
    expect(writes).to.deep.equal([]);
  });

  it('consumes discovery-only once, including a newly saved server, without authorizing the member', async () => {
    rememberSetup('discovery:', session);
    rememberRuleSuggestions('s1');
    await start('#setup_mcp=discovery');
    await waitUntil(() => reads.includes('/mcp-servers/s1'));
    expect(inner('server-inventory')?.textContent).to.include(
      'Discovery connection saved'
    );
    inner('server-inventory')!
      .querySelector('connect-server')!
      .dispatchEvent(new CustomEvent('close-modal'));
    await waitUntil(() => service()?.value === 's1');
    expect(location.search).to.equal('?setup=mcp&setup_service=s1');
    expect(location.hash).to.equal('');
    expect(pendingRuleSuggestions()).to.be.null;
    expect(sessionStorage.getItem(SETUP_RESUME)).to.be.null;
    expect(
      resumeSetupAddress(location.origin + '/console/tools#setup_mcp=discovery')
    ).to.be.null;
    expect(writes).to.deep.equal([]);
  });

  it('keeps new server verification before continuing setup after a successful callback', async () => {
    rememberSetup('discovery:', session);
    rememberRuleSuggestions('s1');
    await start('#setup_mcp=success');
    await waitUntil(() => reads.includes('/mcp-servers/s1'));
    expect(pendingRuleSuggestions()).to.be.null;
    expect(sessionStorage.getItem(SETUP_RESUME)).to.be.null;
    inner('server-inventory')!
      .querySelector('connect-server')!
      .dispatchEvent(new CustomEvent('close-modal'));
    await waitUntil(() => service()?.value === 's1');
    expect(location.search + location.hash).to.equal(
      '?setup=mcp&setup_service=s1'
    );
    expect(writes).to.deep.equal([]);
  });

  it('matches personal returns once without forwarding callback data or starting a grant', async () => {
    rememberSetup('personal:s1', session);
    await start(
      '?connect=s1&result=connected&code=ignored&return_url=ignored#old'
    );
    await waitUntil(() => service()?.value === 's1');
    expect(location.search + location.hash).to.equal(
      '?setup=mcp&setup_service=s1'
    );
    expect(inner('connection-setup-page')?.textContent).not.to.include(
      'sign-in completed'
    );
    for (const callback of [
      '?connect=s2&result=failed',
      '#setup_mcp=success',
      '?connect=s1',
      '?setup=access&connect=s1&result=failed',
    ]) {
      rememberSetup('personal:s1', session);
      expect(resumeSetupAddress(location.origin + '/console/tools' + callback))
        .to.be.null;
    }
    expect(writes).to.deep.equal([]);
  });

  it('keeps discovery tied to the saved service and rejects mismatched callbacks', () => {
    const tools = location.origin + '/console/tools';
    rememberSetup('discovery:s1', session);
    expect(
      resumeSetupAddress(tools + '?code=ignored#setup_mcp=discovery')
    ).to.equal(tools + '?setup=mcp&setup_service=s1#setup_mcp=discovery');
    for (const suffix of [
      '#setup_mcp=error&server=s2',
      '#setup_mcp=unknown',
      '?connect=s1&result=failed',
      '?setup=access#setup_mcp=success',
    ]) {
      rememberSetup('discovery:s1', session);
      expect(resumeSetupAddress(tools + suffix)).to.be.null;
      expect(sessionStorage.getItem(SETUP_RESUME)).to.be.null;
    }
    expect(writes).to.deep.equal([]);
  });

  it('denies a member bookmark before fetching administrative choices', async () => {
    mine.can_manage = false;
    await start('?setup=access');
    await waitUntil(() => directory()?.textContent?.includes('account admin'));
    expect(directory()?.querySelector('sl-button[href*="setup=access"]')).not.to
      .exist;
    expect(choices()).to.equal(0);
    expect(reads).not.to.include('/tool-sets/callers');
    expect(writes).to.deep.equal([]);
  });

  it('keeps an advanced setup bookmark on the guided route and rejects a missing saved selection', async () => {
    await start('?editor=advanced&setup=access&set=missing');
    await waitUntil(() => choices() === 2);
    expect(root().querySelector('view-header')).not.to.exist;
    wizard()!.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
    await waitUntil(() => wizard()?.textContent?.includes('enabled tool set'));
    expect(
      wizard()!.querySelector('sl-button[variant=primary]')
    ).to.have.property('disabled', true);
    expect(writes).to.deep.equal([]);
  });

  it('does not request the directory or grant choices without Tools permission', async () => {
    session.permissions = [];
    await start('?setup=access');
    await waitUntil(() => directory()?.querySelector('[role=alert]'));
    expect(choices()).to.equal(0);
    expect(reads).to.deep.equal([]);
    expect(writes).to.deep.equal([]);
  });

  it('retries a failed read without allowing an incomplete grant, then clears on revocation', async () => {
    failed = '/tool-sets/callers';
    await start('?setup=access&tab=clients');
    await waitUntil(() => wizard()?.querySelector('[role=alert]'));
    expect(choices()).to.equal(0);
    expect(wizard()?.textContent).not.to.include('Next');
    failed = '';
    [...wizard()!.querySelectorAll('sl-button')]
      .find((b) => b.textContent?.trim() === 'Retry')!
      .click();
    await waitUntil(() => choices() === 2);
    session.cache.dispose();
    await waitUntil(() => !wizard());
    expect(root().textContent).to.include('Access changed');
    expect(writes).to.deep.equal([]);
  });

  const direct = {
    name: 'Reports',
    source: 'member' as const,
    label: 'Direct',
    enabled: true,
    slug: 'reports',
  };
  const inherited = {
    name: 'Review',
    source: 'team' as const,
    label: 'Support',
    enabled: true,
    slug: 'review',
  };
  it('explains every assignment in setup and only copies a verified member endpoint', async () => {
    mine = { can_manage: false, assignments: [direct, inherited] };
    serviceAllowed = true;
    await start('?setup=mcp&setup_service=s1');
    const body = (): ShadowRoot | null | undefined => setupBody()?.shadowRoot;
    await waitUntil(() => body()?.querySelector('code'));
    expect(body()!.textContent).to.include('Reports');
    expect(body()!.textContent).to.include('Team Support');
    expect(body()!.textContent).to.include('Review');
    expect(body()!.querySelector('code')!.textContent).to.equal(
      location.origin + '/mcp/v1/sets/reports'
    );
    expect(
      inner('connection-setup-page')!.querySelector(
        '.page-actions [href="/console/tools?editor=advanced"]'
      )
    ).to.exist;
    expect(openSets()).not.to.exist;
    serviceAllowed = false;
    setupBody()!.dispatchEvent(new CustomEvent('setup-refresh'));
    await waitUntil(() =>
      body()?.textContent?.includes('No tools from this service')
    );
    expect(body()!.querySelector('code')).to.be.null;
    mine.assignments = [direct, { ...inherited, enabled: false }];
    setupBody()!.dispatchEvent(new CustomEvent('setup-refresh'));
    await waitUntil(() => body()?.textContent?.includes('disabled'));
    expect(body()!.querySelector('code')).to.be.null;
    session.cache.dispose();
    await waitUntil(() => !setupBody());
    expect(writes).to.deep.equal([]);
  });
  it('batches missing older states without guessing or replacing current and withheld results', async () => {
    const row = {
      ...servers[0],
      connection_mode: 'per_member',
      auth_type: 'oauth',
      connection_state: 'connected',
    };
    servers = [
      row,
      { ...row, id: 'second' },
      { ...row, id: 'withheld', member_connection_state: null },
      { ...row, id: 'current', member_connection_state: 'disconnected' },
      { ...row, id: 'off', status: 'disabled' },
      { ...row, id: 'external', is_shared: true },
    ];
    const lookup = (window.fetch as sinon.SinonStub)
      .withArgs('/api/v1/upstream-connections')
      .callsFake(async () =>
        Response.json(
          servers.map((s) => ({ server_id: s.id, state: 'connected' }))
        )
      );
    await start('?setup=mcp&setup_service=s1');
    await waitUntil(() => setupBody()?.servers.length === servers.length);
    expect(lookup.callCount).to.equal(1);
    expect(
      setupBody()!.servers.map((s) => s.member_connection_state)
    ).to.deep.equal([
      'connected',
      'connected',
      null,
      'disconnected',
      undefined,
      undefined,
    ]);
    expect(writes).empty;
  });

  it('starts discovery only for the selected editable server and never retries a refused start', async () => {
    session.permissions!.push('edit_mcp_servers');
    servers = ['s1', 's2'].map((id) => ({
      id,
      name: 'Reports ' + id,
      status: 'active',
      auth_type: 'oauth',
      connection_mode: 'per_member',
      connection_state: 'disconnected',
      member_connection_state: 'disconnected',
    }));
    const attempt = (window.fetch as sinon.SinonStub).withArgs(
      '/api/v1/mcp-servers/s1/oauth/authorize-token'
    );
    attempt.callsFake(async () =>
      Response.json({ detail: { code: 'step_up_required' } }, { status: 401 })
    );
    await start('?setup=mcp&setup_service=s1');
    await waitUntil(() => setupBody()?.servers.length === 2);
    const launch = (id: string) =>
      setupBody()!.dispatchEvent(
        new CustomEvent('setup-connect-server', { detail: id })
      );
    launch('s2');
    launch('s1');
    await waitUntil(() =>
      inner('connection-setup-page')?.textContent?.includes(
        'could not open provider sign-in'
      )
    );
    expect(attempt.calledOnce).to.be.true;
    expect(attempt.firstCall.args[1]).to.include({
      method: 'POST',
      redirect: 'error',
    });
    expect(writes).empty;
    expect(sessionStorage.getItem(SETUP_RESUME)).to.be.null;
    expect(document.querySelector('step-up-dialog')).to.be.null;
  });

  it('preserves the discovery receipt on route cleanup and ignores unauthorized setup events', async () => {
    servers = [
      {
        id: 's1',
        name: 'Docs',
        status: 'active',
        auth_type: 'oauth',
        connection_mode: 'per_member',
        connection_state: 'connected',
        member_connection_state: 'disconnected',
      },
    ];
    mine = { can_manage: false, assignments: [] };
    await start('?setup=mcp&setup_service=s1#setup_mcp=discovery');
    await waitUntil(() => setupBody()?.servers.length === 1);
    const page = root().querySelector('connection-setup-page')!;
    page.address = location.pathname + location.search;
    await page.updateComplete;
    expect(page.shadowRoot!.textContent).to.include(
      'Discovery sign-in completed'
    );
    for (const type of ['setup-connect-server', 'setup-scan-server']) {
      setupBody()!.dispatchEvent(new CustomEvent(type, { detail: 's1' }));
    }
    await page.updateComplete;
    expect(writes).empty;
  });

  it('uses the scoped compatibility read in the retained Advanced editor', async () => {
    servers = [
      {
        id: 's1',
        name: 'Docs',
        status: 'active',
        auth_type: 'oauth',
        connection_mode: 'per_member',
        connection_state: 'connected',
      },
    ];
    const lookup = (window.fetch as sinon.SinonStub)
      .withArgs('/api/v1/upstream-connections?server_id=s1')
      .callsFake(async () =>
        Response.json([{ server_id: 's1', state: 'reconnect_required' }])
      );
    await start('?editor=advanced&tab=mcp');
    await waitUntil(() => !view['toolsContextLoading']);
    expect(view['mcpServers'][0]?.member_connection_state).to.equal(
      'reconnect_required'
    );
    expect(lookup.calledOnce).true;
    expect(writes).empty;
  });

  it('only carries known setup failure codes into the recovery address', () => {
    const tools = location.origin + '/console/tools';
    for (const [incoming, suffix] of [
      ['stage=private_failure&reason=dns', ''],
      ['stage=constructor&reason=dns', ''],
      ['stage=registration&reason=dns', '&stage=registration'],
      ['stage=discovery&reason=private_detail', '&stage=discovery'],
      ['stage=discovery&reason=dns', '&stage=discovery&reason=dns'],
    ]) {
      rememberSetup('personal:s1', session);
      expect(
        resumeSetupAddress(tools + '#server=s1&setup_mcp=error&' + incoming)
      ).to.equal(
        tools + '?setup=mcp&setup_service=s1#setup_mcp=error' + suffix
      );
    }
  });

  it('retires abandoned setup context before a later uncorrelated result', () => {
    const tools = location.origin + '/console/tools';
    rememberSetup('discovery:s1', session);
    rememberRuleSuggestions('s1');
    expect(resumeSetupAddress(tools)).to.be.null;
    expect(resumeSetupAddress(tools + '#setup_mcp=discovery')).to.be.null;
    expect(pendingRuleSuggestions()).to.be.null;
    rememberSetup('personal:s1', session);
    expect(
      resumeSetupAddress(
        tools + '#server=s1&setup_mcp=error&stage=registration'
      )
    ).to.equal(
      tools + '?setup=mcp&setup_service=s1#setup_mcp=error&stage=registration'
    );
  });

  it('refreshes personal readiness in the routed guide and both client summaries', async () => {
    mine = { can_manage: false, assignments: [direct, inherited] };
    serviceAllowed = true;
    servers = ['s1', 's2'].map((id, index) => ({
      id,
      name: 'Service ' + id,
      status: 'active',
      auth_type: 'oauth',
      connection_mode: 'per_member',
      connection_state: 'connected',
      member_connection_state: index ? 'connected' : 'disconnected',
    }));
    await start('?setup=mcp&setup_service=s1');
    const ready = (): string => setupBody()?.shadowRoot?.textContent || '';
    await waitUntil(() => ready().includes('Your connection · Not connected'));
    expect(setupBody()!.shadowRoot!.querySelector('sl-copy-button')).to.be.null;
    servers[0].member_connection_state = 'connected';
    setupBody()!.dispatchEvent(
      new CustomEvent('member-connections-changed', {
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(() => ready().includes('Your connection · Connected'));
    await waitUntil(() =>
      setupBody()!.shadowRoot!.querySelector('sl-copy-button')
    );
    view.remove();
    await start('');
    connect();
    const panels = (): NodeListOf<Element> | undefined =>
      inner('mcp-setup-dialog')?.querySelectorAll('upstream-connections');
    await waitUntil(() => panels()?.length === 2);
    expect(panels()![0].shadowRoot!.textContent).to.contain('Connected');
    servers[0].member_connection_state = 'reconnect_required';
    panels()![0].dispatchEvent(
      new CustomEvent('member-connections-changed', {
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(() =>
      panels()?.[0]?.shadowRoot?.textContent?.includes('Reconnect')
    );
    expect(
      inner('mcp-setup-dialog')!.querySelector('pre')!.textContent
    ).to.include('/sets/reports');
    expect(writes).empty;
  });

  it('rejects bare and mismatched intents even when the previous server is visible', async () => {
    sessionStorage.setItem(SETUP_RESUME, 'discovery:s1');
    await start('#setup_mcp=discovery');
    expect(setupBody()).not.to.exist;
    expect(sessionStorage.getItem(SETUP_RESUME)).to.be.null;
    rememberRuleSuggestions('s1');
    const changed = {
      ...session,
      cache: new ConsoleReadCache({
        ...session.cache.scope,
        accessRevision: 'next',
      }),
    };
    setConsoleSession(changed);
    expect(pendingRuleSuggestions()).to.be.null;
    expect(writes).empty;
  });

  it('opens agent setup directly from Tools and returns focus on Escape', async () => {
    session.permissions!.push('manage_policies');
    await start('');
    const inventory = inner('server-inventory')!;
    const header = inventory.querySelector('header')!;
    const button = agentButton()!;
    expect(button?.textContent?.trim()).to.equal('Connect an agent');
    expect(button.closest('sl-dropdown')).to.be.null;
    const primary = header.querySelectorAll('[variant="primary"]');
    expect(primary).to.have.length(1);
    expect(primary[0].textContent?.trim()).to.equal('Connect a server');
    expect(
      Array.from(header.querySelectorAll('sl-menu-item'), (item) => item.value)
    ).to.deep.equal(['code-reads', 'advanced', 'import', 'export']);
    // Setup stands beside the other way in, not inside More.
    const setup = button.previousElementSibling!;
    expect(setup.textContent?.trim()).to.equal('Connection setup');
    expect(setup.getAttribute('href')).to.equal('/console/tools?setup=mcp');
    expect(reads).not.to.include('/tool-sets/mine');

    button.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => inner('mcp-setup-dialog')?.activeElement);
    await sendKeys({ press: 'Tab' });
    expect(inner('mcp-setup-dialog')?.activeElement).to.exist;
    await sendKeys({ press: 'Escape' });
    await waitUntil(() => !inner('mcp-setup-dialog'));
    expect(inventory.activeElement).to.equal(button);
    expect(location.pathname + location.search + location.hash).to.equal(
      '/console/tools'
    );
    expect(writes).to.deep.equal([]);
  });

  it('offers Code Mode reads to tool managers in both consoles', async () => {
    for (const shown of [false, true]) {
      session.permissions = ['view_tools', 'view_mcp_servers'];
      if (shown) session.permissions.push('manage_tools');
      invalidateUserProfileCache();
      await start('');
      const inventory = inner('server-inventory')!;
      expect(!!inventory.querySelector('header [data-code-reads]')).to.equal(
        shown
      );
      await start('', false);
      await waitUntil(() => root().querySelector('tools-editor-component'));
      await view.updateComplete;
      expect(!!root().querySelector('[data-code-reads]')).to.equal(shown);
    }
  });

  it('offers the note for agents only to people who manage tools', async () => {
    const note = (): Element | null | undefined =>
      inner('server-inventory')!.querySelector('header connection-note');
    session.permissions = ['view_tools', 'view_mcp_servers'];
    await start('');
    expect(note()).to.be.null;
    session.permissions.push('manage_tools');
    await start('');
    expect(note()).to.exist;
    for (const [permissions, shown] of [
      [['view_tools', 'view_mcp_servers'], false],
      [['view_tools', 'view_mcp_servers', 'manage_tools'], true],
    ] as const) {
      session.permissions = [...permissions];
      invalidateUserProfileCache();
      await start('', false);
      // The server card shows that the member and their tools have loaded.
      await waitUntil(() => root().querySelector('tools-editor-component'));
      await view.updateComplete;
      expect(!!root().querySelector('connection-note')).to.equal(shown);
    }
  });

  for (const permission of ['view_tools', 'view_mcp_servers']) {
    it(`withholds the agent entry with only ${permission}`, async () => {
      session.permissions = [permission];
      await start('');
      expect(agentButton()).to.be.null;
      expect(inner('server-inventory')!.querySelector('[value=agent]')).to.be
        .null;
      expect(reads).not.to.include('/tool-sets/mine');
    });
  }

  it('keeps agent setup under More on All tools', async () => {
    await start('?scope=all');
    expect(agentButton()).to.be.null;
    expect(
      inner('server-inventory')!.querySelector(
        'header sl-menu-item[value=agent]'
      )
    ).to.exist;
  });

  it('opens the general setup with verified direct and inherited limits for non-managers', async () => {
    session.permissions = ['view_tools', 'view_mcp_servers'];
    mine = { can_manage: false, assignments: [direct, inherited] };
    await start('');
    // Without the right to connect a server, the page offers to ask for one.
    expect(
      inner('server-inventory')!.querySelector('[data-primary]')?.textContent
    ).to.equal('Ask for a server');
    expect(inner('server-inventory')?.textContent).to.include(
      'What you can call'
    );
    connect();
    const dialog = (): ShadowRoot | null | undefined =>
      inner('mcp-setup-dialog');
    await waitUntil(() => dialog()?.querySelector('pre'));
    expect(dialog()!.textContent).to.contain('Reports, Review');
    expect(dialog()!.querySelector('pre')!.textContent).to.contain(
      '/mcp/v1/sets/reports'
    );
    expect(reads).not.to.include('/tool-sets');
    session.cache.dispose();
    await waitUntil(() => !dialog());
    expect(writes).to.deep.equal([]);
  });

  it('never substitutes the account URL for disabled or unavailable limits', async () => {
    mine.assignments = [direct, { ...inherited, enabled: false }];
    await start('');
    connect();
    await waitUntil(() => root().textContent?.includes('disabled'));
    expect(inner('mcp-setup-dialog')).not.to.exist;
    failed = '/tool-sets/mine';
    connect();
    await waitUntil(() => root().textContent?.includes('Could not verify'));
    expect(inner('mcp-setup-dialog')).not.to.exist;
    failed = '';
    mine.assignments = [];
    [...root().querySelectorAll('sl-button')]
      .find((b) => b.textContent?.trim() === 'Retry')!
      .click();
    await waitUntil(() => inner('mcp-setup-dialog')?.querySelector('pre'));
    expect(
      inner('mcp-setup-dialog')!.querySelector('pre')!.textContent
    ).not.to.include('/sets/');
    expect(writes).to.deep.equal([]);
  });

  it('discards late connection context after navigating to the directory', async () => {
    mine.assignments = [direct];
    await start('');
    let release!: () => void;
    hold = new Promise((resolve) => (release = resolve));
    connect();
    await waitUntil(() => reads.includes('/tool-sets/mine'));
    expect(inner('mcp-setup-dialog')).not.to.exist;
    history.pushState(null, '', '/console/tools/tool-sets');
    view.onAfterEnter();
    mine.assignments = [inherited];
    release();
    await waitUntil(() => directory()?.textContent?.includes('Team Support'));
    expect(inner('mcp-setup-dialog')).not.to.exist;
    expect(directory()?.textContent).not.to.contain('Reports');
    expect(writes).to.deep.equal([]);
  });

  it('rechecks a team endpoint on reopen and rejects an incomplete assignment', async () => {
    mine.assignments = [inherited];
    await start('');
    connect();
    await waitUntil(() => inner('mcp-setup-dialog')?.querySelector('pre'));
    expect(
      inner('mcp-setup-dialog')!.querySelector('pre')!.textContent
    ).to.contain('/sets/review');
    root()
      .querySelector('mcp-setup-dialog')!
      .dispatchEvent(new CustomEvent('close'));
    await view.updateComplete;
    mine.assignments = [{ ...inherited, slug: '' }];
    connect();
    await waitUntil(() => root().textContent?.includes('Could not verify'));
    expect(inner('mcp-setup-dialog')).not.to.exist;
    expect(reads.filter((r) => r === '/tool-sets/mine')).to.have.length(2);
    expect(writes).to.deep.equal([]);
  });

  it('follows What you can call to the server-computed intersection and keeps the full catalogue separate', async () => {
    mine = { can_manage: false, assignments: [direct, inherited] };
    await start('');
    const item = inner('server-inventory')!.querySelector(
      '.page-actions sl-menu-item[value="advanced"]'
    )!;
    expect(item.textContent).to.contain('What you can call');
    history.replaceState(null, '', '/console/tools?editor=advanced');
    view.onAfterEnter();
    const tools = (): string[] =>
      (
        root().querySelector<ToolsEditorComponent>('tools-editor-component')
          ?.tools ?? []
      ).map((tool) => tool.name);
    await waitUntil(() => root().textContent?.includes('Team Support'));
    expect(root().textContent).to.include('Direct assignment');
    expect(tools()).to.deep.equal(['read']);
    root().querySelector<HTMLElement>('[data-catalogue]')!.click();
    await view.updateComplete;
    expect(tools()).to.deep.equal(['read', 'update']);
    expect(writes).to.deep.equal([]);
  });

  it('keeps the nested connections destination independent of a setup query', async () => {
    history.replaceState(null, '', '/console/agents/connections?setup=access');
    setNewConsoleForTest(true);
    view = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => root().querySelector('connections-view'));
    expect(wizard()).not.to.exist;
    expect(reads).not.to.include('/tool-sets/callers');
  });

  it('does not open the directory wizard when the new console is off', async () => {
    await start('?setup=access', false);
    await waitUntil(() => root().querySelector('view-header'));
    expect(directory()).not.to.exist;
    expect(writes).to.deep.equal([]);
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
