import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { inferArea } from '../../utils/console-areas';
import './console-shell';
import type { ConsoleShell } from './console-shell';

describe('Console area navigation', () => {
  let originalUrl: string;
  let id: string;
  let permissions: string[] | null;
  beforeEach(() => {
    originalUrl = location.href;
    (window as any).BRAND_CONFIG = {
      name: 'Preloop',
      branding: { logo_light: '/logo.svg', logo_dark: '/logo-dark.svg' },
    };
    history.replaceState({}, '', '/console/approvals');
    localStorage.setItem('accessToken', 'synthetic');
    id = 'member';
    permissions = null;
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.endsWith('/features'))
        return Response.json({
          features: { policies_console: true, user_management: true },
        });
      if (url.endsWith('/auth/users/me'))
        return Response.json({ id, account_id: 'workspace', permissions });
      return Response.json([]);
    });
  });
  afterEach(() => {
    sinon.restore();
    delete (window as any).BRAND_CONFIG;
    history.replaceState({}, '', originalUrl);
    invalidateApiCaches();
    localStorage.clear();
  });
  async function mount(): Promise<ShadowRoot> {
    invalidateApiCaches();
    const el = await fixture<ConsoleShell>(
      html`<console-shell></console-shell>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('sl-select:not([disabled])'));
    return root;
  }
  async function choose(root: ShadowRoot, value: string): Promise<void> {
    const selector = root.querySelector('sl-select')!;
    selector.value = value;
    selector.dispatchEvent(new CustomEvent('sl-change'));
    await (root.host as ConsoleShell).updateComplete;
  }
  it('promotes only permitted destinations and keeps shared links available', async () => {
    permissions = ['view_tools', 'view_approvals', 'view_users'];
    const root = await mount();
    await choose(root, 'tools');
    expect(
      [...root.querySelectorAll('.sidebar-link')].map((a) =>
        a.textContent!.trim()
      )
    ).to.include.members([
      'Tools',
      'Connected clients',
      'Approvals',
      'Users',
      'Profile',
    ]);
    expect(root.querySelector('[href="/console/policies"]')).to.equal(null);
    await choose(root, 'factory');
    expect(root.querySelector('[href*="/console/tools"]')).to.equal(null);
    expect(root.querySelector('[href*="/console/flows"]')).to.equal(null);
    expect(root.querySelector('[href="/console/approvals"]')).to.exist;
  });
  it('follows deep links and history without changing the saved default or another member', async () => {
    const root = await mount();
    await choose(root, 'models');
    history.pushState({}, '', '/console/flows/executions/sample');
    window.dispatchEvent(new PopStateEvent('popstate'));
    await (root.host as ConsoleShell).updateComplete;
    expect(root.querySelector('sl-select')!.value).to.equal('factory');
    expect(
      root.querySelector('[aria-current="page"]')?.textContent?.trim()
    ).to.equal('Executions');
    history.replaceState({}, '', '/console/approvals');
    expect((await mount()).querySelector('sl-select')!.value).to.equal(
      'models'
    );
    id = 'other';
    expect((await mount()).querySelector('sl-select')!.value).to.equal(
      'everything'
    );
  });
});

describe('Area suggestions', () => {
  const owned = {
    id: 'owned',
    runtime_session_id: 'current',
    owner_user_id: 'member',
    mcp_proxy_configured: false,
    model_gateway_configured: true,
    last_activity_at: '2026-01-01',
    total_requests: 5,
  };
  const run = {
    id: 'current',
    agent_id: null,
    flow_id: 'flow',
    total_requests: 5,
  };
  it('attributes a run once, even on a server with no session agent id', () => {
    expect(inferArea('member', [owned], [run])).to.equal('factory');
    expect(inferArea('other', [owned], [run])).to.equal('everything');
  });
  it('leaves mixed activity visible and uses guide intent only without a signal', () => {
    const tools = {
      ...owned,
      id: 'tools',
      runtime_session_id: null,
      mcp_proxy_configured: true,
      model_gateway_configured: false,
      total_requests: 0,
    };
    expect(inferArea('member', [tools], [], 'flows')).to.equal('tools');
    expect(inferArea('member', [owned, tools], [run], 'govern')).to.equal(
      'everything'
    );
    expect(inferArea('member', [], [], 'flows')).to.equal('factory');
  });
});
