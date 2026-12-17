import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import { toolsRoute, useToolsDirectory } from './tools-route';
import '../views/authed/tools-view';
import type { ToolsView } from '../views/authed/tools-view';

const tool = (name: string, extra: Record<string, unknown> = {}) => ({
  name,
  description: name + ' description',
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
const summary = [
  tool('get_issue', { required_tracker_types: ['github'] }),
  tool('search', { access_rules: [{ is_enabled: true }] }),
  tool('update_issue', { is_enabled: false, config_id: 'c1' }),
  tool('estimate', { is_supported: false, unsupported_reason: 'Not set up' }),
  tool('docs_read', { source: 'mcp', source_id: 's0' }),
];
const original = location.href;

describe('Console Preloop tools', () => {
  let session: ConsoleSession;
  let writes: { path: string; body: unknown }[];
  let status: number;
  let view: ToolsView;
  const host = (): ShadowRoot =>
    view.shadowRoot!.querySelector('builtin-tools')!.shadowRoot!;
  const names = (): string[] =>
    Array.from(
      host()
        .querySelector('console-windowed-list')!
        .shadowRoot!.querySelectorAll('tr.data')
    ).map((r) => (r as HTMLElement).dataset.id!);
  const start = async (path: string): Promise<void> => {
    history.replaceState(null, '', '/console/tools' + path);
    view = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await view.updateComplete;
  };

  beforeEach(() => {
    session = {
      enabled: true,
      permissions: ['view_mcp_servers', 'view_tools', 'manage_tools'],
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
    writes = [];
    status = 200;
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const path = url.pathname.replace(/^\/api\/v1/, '');
      if (init?.method && init.method !== 'GET')
        writes.push({ path, body: JSON.parse(String(init.body)) });
      if (path === '/tools/summary') return Response.json(summary, { status });
      if (init?.method && init.method !== 'GET')
        return Response.json({ id: 'c2' });
      return Response.json([]);
    });
  });
  afterEach(() => {
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', original);
  });

  it('routes the built-in list natively and keeps the advanced editor', () => {
    const p = (q: string): URLSearchParams => new URLSearchParams(q);
    expect(useToolsDirectory('/console/tools', p('mcp_server=preloop'))).to.be
      .true;
    expect(
      useToolsDirectory(
        '/console/tools',
        p('editor=advanced&mcp_server=preloop')
      )
    ).to.be.false;
    expect(
      useToolsDirectory('/console/tools', p('mcp_server=preloop&mcp_server=s0'))
    ).to.be.true;
    expect(useToolsDirectory('/console/tools', p('setup=access'))).to.be.true;
    expect(
      toolsRoute('/console/tools', p('mcp_server=preloop'), [
        'view_tools',
        'view_mcp_servers',
      ])?.heading
    ).to.equal('Preloop tools');
  });

  it('lists only built-in tools with state, rule state and needs', async () => {
    await start('?mcp_server=preloop');
    await waitUntil(() => host()?.querySelector('h1') && names().length === 4);
    expect(host().querySelector('h1')!.textContent).to.equal('Preloop tools');
    expect(names()).to.not.include('docs_read');
    const text = host().querySelector('console-windowed-list')!.shadowRoot!
      .textContent!;
    expect(text).to.contain('No rule');
    expect(text).to.contain('1 rule');
    expect(text).to.contain('Unavailable');
    expect(text).to.contain('A github connection');
    expect(host().querySelector('.count')!.textContent).to.contain('4 tools');
    expect(host().querySelector('.uncovered')!.textContent).to.contain(
      '1 No rule'
    );
  });

  it('filters by rule state from a deep link and clears', async () => {
    await start('?mcp_server=preloop&mcp_rule=no_rules');
    await waitUntil(() => host() && names().length === 1);
    expect(names()).to.deep.equal(['get_issue']);
    expect(host().querySelector('.count')!.textContent).to.contain('1 of 4');
    expect(host().querySelector('a[href="/console/tools?mcp_server=preloop"]'))
      .to.exist;
  });

  it('sorts by known keys and falls back to name for unknown ones', async () => {
    const byName = ['estimate', 'get_issue', 'search', 'update_issue'];
    await start('?mcp_server=preloop&mcp_sort=rules');
    await waitUntil(() => host() && names().length === 4);
    expect(names()).to.deep.equal([
      'estimate',
      'get_issue',
      'update_issue',
      'search',
    ]);
    view.remove();
    for (const sort of [
      '__defineGetter__',
      '__proto__',
      'constructor',
      'toString',
      'hasOwnProperty',
      '',
      'n%20ame',
    ]) {
      await start('?mcp_server=preloop&mcp_sort=' + encodeURIComponent(sort));
      await waitUntil(() => host() && names().length === 4);
      expect(names(), sort).to.deep.equal(byName);
      view.remove();
    }
  });

  it('shows an error with retry and no access separately', async () => {
    status = 503;
    await start('?mcp_server=preloop');
    await waitUntil(() => host()?.querySelector('[role=alert]'));
    expect(host().textContent).to.contain('Could not load tools.');
    status = 403;
    session.cache.invalidate('/tools/summary');
    host().querySelector<HTMLElement>('[role=alert] sl-button')!.click();
    // Either this list or the frame reports the refusal; never a blank page.
    await waitUntil(() =>
      /access/.test(
        (view.shadowRoot!.querySelector('builtin-tools')?.shadowRoot ??
          view.shadowRoot!)!.textContent!
      )
    );
  });

  it('enables a disabled built-in tool after confirmation', async () => {
    await start('?mcp_server=preloop');
    await waitUntil(() => host() && names().length === 4);
    const list = host().querySelector('console-windowed-list')!;
    list
      .shadowRoot!.querySelector<HTMLElement>(
        'tr[data-id="update_issue"] .action button'
      )
      ?.click();
    await waitUntil(() =>
      Array.from(host().querySelectorAll('sl-button'))
        .concat(Array.from(list.shadowRoot!.querySelectorAll('sl-button')))
        .some((b) => b.textContent!.trim() === 'Enable')
    );
    const button = Array.from(
      list.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')
    ).find((b) => b.textContent!.trim() === 'Enable')!;
    button.click();
    const dialog = await waitUntil(() =>
      document.querySelector('confirm-dialog, sl-dialog[open]')
    ).then(() => document.querySelector('confirm-dialog, sl-dialog[open]')!);
    await waitUntil(() =>
      (dialog.shadowRoot ?? dialog).querySelector(
        'sl-button[variant="primary"]'
      )
    );
    (dialog.shadowRoot ?? dialog)
      .querySelector<HTMLElement>('sl-button[variant="primary"]')!
      .click();
    await waitUntil(() => writes.length === 1);
    expect(writes[0].path).to.equal('/tool-configurations/c1');
    expect(writes[0].body).to.deep.equal({ is_enabled: true });
  });

  it('hides manage actions for read-only members', async () => {
    session.permissions = ['view_mcp_servers', 'view_tools'];
    await start('?mcp_server=preloop');
    await waitUntil(() => host() && names().length === 4);
    expect(host().innerHTML).to.not.contain('Write a rule');
  });

  it('falls back to the classic page with the switch off', async () => {
    setNewConsoleForTest(false);
    await start('?mcp_server=preloop');
    expect(view.shadowRoot!.querySelector('builtin-tools')).to.not.exist;
  });
});
