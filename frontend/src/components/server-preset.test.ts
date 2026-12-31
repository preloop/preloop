import { memberToken, renewMember } from '../test-helpers/member-token';
import { aTimeout, expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import {
  clearRuleSuggestions,
  pendingRuleSuggestions,
  rememberRuleSuggestions,
} from '../utils/pending-rule-suggestions';
import { resetConfirmDialogForTests } from './confirm-dialog';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import '../views/authed/tools-view';
import { rememberSetup } from './connection-setup-page';

const grants = [
  'view_tools',
  'view_mcp_servers',
  'view_approvals',
  'view_policies',
  'manage_tools',
  'manage_policies',
  'create_mcp_servers',
  'manage_mcp_servers',
];
const target = {
  id: 'records',
  account_id: 'account',
  name: 'Records',
  auth_type: 'none',
  connection_mode: 'shared',
  status: 'active',
  last_scan_at: '2026-01-01T00:00:00Z',
  shared: false,
  tools: 6,
  no_rule: 4,
  connection_state: 'connected',
  member_connection_state: 'disconnected',
};
const existing = {
  id: 'existing',
  action: 'allow',
  condition_expression: 'true',
  is_enabled: true,
};
const rows = ['list', 'edit', 'unknown', 'disabled', 'shadowed', 'later'].map(
  (name, i) => ({
    id: name,
    name,
    source: 'mcp',
    source_id: target.id,
    source_name: target.name,
    upstream_name: name,
    is_enabled: i !== 3,
    shadowed: i === 4,
    read_only_hint: [true, false, null, true, true, false][i],
    access_rules: i === 1 ? [existing] : [],
  })
);
const label = 'Review server preset';
const original = location.href;
function button(root: ParentNode, text: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('sl-button')].find(
    (b) => b.textContent!.trim() === text
  );
}

describe('New Tools · server preset', () => {
  let session: ConsoleSession;
  let profile: Record<string, unknown>;
  let server: typeof target;
  let tools: typeof rows;
  let workflows: unknown[];
  let posts: string[];
  let body: Record<string, unknown>;
  let root: ShadowRoot;
  let delay: Promise<void> | undefined;
  let saving: Promise<void> | undefined;
  let summaryReads: number;
  let scanId: string;
  let confirmSave: boolean;
  let rejectSave: boolean;
  let mcpDefault: string;
  const receipt = (): ShadowRoot =>
    root.querySelector('connect-server')!.shadowRoot!;
  const open = async (suffix = '?server=records'): Promise<void> => {
    history.replaceState(null, '', '/console/tools' + suffix);
    const host = await fixture<HTMLElement>(html`<tools-view></tools-view>`);
    await waitUntil(() => host.shadowRoot!.querySelector('server-inventory'));
    root = host.shadowRoot!.querySelector('server-inventory')!.shadowRoot!;
    await waitUntil(() => root.querySelector('header'));
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', memberToken(1));
    setNewConsoleForTest(true);
    session = {
      enabled: true,
      permissions: [...grants],
      cache: new ConsoleReadCache({
        person: 'person',
        effectivePerson: 'member',
        account: 'account',
        scope: 'test',
        accessRevision: 'one',
      }),
    };
    setConsoleSession(session);
    profile = {
      id: 'member',
      person_id: 'person',
      account_id: 'account',
      permissions: grants,
    };
    server = { ...target };
    tools = structuredClone(rows);
    workflows = [];
    posts = [];
    delay = undefined;
    saving = undefined;
    summaryReads = 0;
    scanId = target.id;
    confirmSave = false;
    rejectSave = false;
    mcpDefault = 'allow';
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const path = url.pathname.replace(/^\/api\/v1/, '');
      const p = url.searchParams;
      const method =
        init?.method ?? (input instanceof Request ? input.method : 'GET');
      if (method !== 'GET') {
        posts.push(path);
        if (path === '/mcp-servers/check')
          return Response.json({ can_manage: true, sets: [] });
        if (path === '/mcp-servers/reviewed/create')
          return Response.json(
            {
              ...server,
              owner_user_id: 'member',
              grant_revision: 'initial',
              url: 'https://example.com/mcp',
              transport: 'http-streaming',
              tool_prefix: null,
            },
            { status: 201 }
          );
        if (path === '/mcp-servers/records/scan')
          return Response.json({
            server_id: scanId,
            tool_count: String(server.tools),
            scanned_at: server.last_scan_at,
          });
        if (path === '/mcp-servers/records/rule-suggestions/save') {
          await saving;
          if (rejectSave)
            return Response.json(
              { detail: 'The read-only hints changed.' },
              { status: 400 }
            );
          const saved = JSON.parse(String(init?.body));
          body = saved;
          if (confirmSave)
            for (const tool of tools) {
              const selected = saved.rules.filter(
                (rule: { tool: string }) => rule.tool === tool.name
              );
              if (selected.length)
                Object.assign(tool, {
                  access_rules: selected.map(
                    (
                      rule: { action: string; expression?: string },
                      priority: number
                    ) => ({
                      ...existing,
                      id: tool.name + priority,
                      priority,
                      action: rule.action,
                      condition_expression: rule.expression ?? null,
                    })
                  ),
                });
            }
          return Response.json({ results: saved.rules });
        }
        return Response.json({}, { status: 403 });
      }
      if (path === '/mcp-servers/inventory') {
        const routes = p.has('tools');
        const total = routes ? server.tools : 1;
        if (p.has('count'))
          return Response.json({
            total,
            matched: total,
            rules_available: true,
            no_rule: server.no_rule,
            can_manage: true,
          });
        return Response.json({
          items: routes
            ? tools
                .filter((t) => !p.has('coverage') || !t.access_rules.length)
                .slice(0, Number(p.get('limit')))
            : [server],
          nextCursor: null,
        });
      }
      if (path === '/account/governance-defaults')
        return Response.json({ mcp_default: mcpDefault });
      if (path === '/auth/users/me') return Response.json(profile);
      if (path === '/mcp-servers') return Response.json([server]);
      if (path === '/mcp-servers/records') return Response.json(server);
      if (path === '/tools/summary') {
        summaryReads++;
        return Response.json([...tools, { ...tools[0], source_id: 'other' }]);
      }
      if (path === '/approval-routes') {
        await delay;
        return Response.json(workflows);
      }
      if (path === '/mcp-servers/catalog') return Response.json([]);
      return Response.json({}, { status: 403 });
    });
  });
  afterEach(() => {
    resetConfirmDialogForTests();
    sinon.restore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    clearRuleSuggestions();
    rememberSetup(null);
    history.replaceState(null, '', original);
  });

  async function review(from: ParentNode = root): Promise<void> {
    const trigger = button(from, label);
    expect(!!trigger, label).to.equal(true);
    trigger!.click();
    await waitUntil(
      () => root.querySelector('.read-preset') || button(root, 'Reload tools')
    );
  }

  it('offers the complete review on Custom → Verify and returns to the saved receipt', async () => {
    await open('?dialog=connect');
    const form = receipt();
    await waitUntil(() => form.querySelector('[data-catalog-id=custom]'));
    form.querySelector<HTMLElement>('[data-catalog-id=custom]')!.click();
    await waitUntil(() => form.querySelector('[name=url]'));
    for (const [name, value] of [
      ['url', 'https://example.com/mcp'],
      ['name', 'Records'],
      ['tool_prefix', ''],
    ]) {
      const input = form.querySelector<HTMLInputElement>(
        '[name=' + name + ']'
      )!;
      input.value = value;
      input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    }
    button(form, 'Check server')!.click();
    await waitUntil(() => button(form, 'Review'));
    button(form, 'Review')!.click();
    await waitUntil(() => button(form, 'Connect a server'));
    button(form, 'Connect a server')!.click();
    await waitUntil(() => form.textContent!.includes('Scanned'));
    expect(form.textContent).not.to.include('later');
    expect(summaryReads).to.equal(0);
    await review(form);
    const split = root.querySelector('.read-preset')!.textContent!;
    expect(split).to.include('Run without approval (1)');
    expect(split).to.include('Need approval (3)');
    expect(split).to.include('later');
    expect(split).to.include('Existing rules to replace');
    expect(split).to.include('block calls');
    button(root, 'Cancel')!.click();
    await waitUntil(() => !root.querySelector('.read-preset'));
    expect(!!button(form, 'Done')).to.equal(true);
    expect(form.querySelector('a[href="/console/rules/edit?server=records"]'))
      .to.exist;
    expect(form.querySelector('a[href="/console/tools?server=records"]')).to
      .exist;
    expect(posts).to.deep.equal([
      '/mcp-servers/check',
      '/mcp-servers/reviewed/create',
    ]);
  });

  for (const kind of ['success', 'discovery']) {
    it(
      'reviews a matching ' + kind + ' callback once and preserves its return',
      async () => {
        server.auth_type = 'oauth';
        if (kind === 'discovery') server.connection_mode = 'per_member';
        rememberRuleSuggestions(server.id);
        await open('#setup_mcp=' + kind);
        await waitUntil(() => receipt().textContent!.includes('Scanned'));
        expect(pendingRuleSuggestions()).to.be.null;
        expect(location.hash).to.equal('');
        await review(receipt());
        expect(!!button(root, 'Apply preset')).to.equal(true);
        await sendKeys({ press: 'Escape' });
        await waitUntil(() => !root.querySelector('.read-preset'));
        expect(receipt().activeElement?.textContent?.trim()).to.equal(label);
        button(receipt(), 'Done')!.click();
        await waitUntil(() => !root.querySelector('connect-server'));
        expect(location.search).to.equal('');
        expect(posts).to.be.empty;
      }
    );
  }

  for (const change of ['expired', 'login', 'unbound', 'revision']) {
    it(
      'consumes an invalid callback once without offering review on reentry · ' +
        change,
      async () => {
        server.auth_type = 'oauth';
        rememberRuleSuggestions(server.id);
        const key = 'preloop.pendingRuleSuggestions';
        const saved = JSON.parse(sessionStorage.getItem(key)!);
        if (change === 'expired') saved.createdAt -= 12 * 60_000;
        if (change === 'unbound') saved.scope = null;
        if (change === 'login')
          localStorage.setItem(
            'accessToken',
            'x.' +
              btoa(
                JSON.stringify({
                  sub: 'member',
                  account_id: 'account',
                  sid: 'another',
                })
              ) +
              '.x'
          );
        if (change === 'revision')
          setConsoleSession({
            ...session,
            cache: new ConsoleReadCache({
              ...session.cache.scope,
              accessRevision: 'next',
            }),
          });
        sessionStorage.setItem(key, JSON.stringify(saved));
        await open('#setup_mcp=success');
        expect(!!root.querySelector('connect-server')).to.be.false;
        expect(sessionStorage.getItem(key)).to.be.null;
        localStorage.setItem('accessToken', memberToken(1));
        setConsoleSession({
          ...session,
          cache: new ConsoleReadCache(session.cache.scope),
        });
        await open('#setup_mcp=success');
        expect(!!root.querySelector('connect-server')).to.be.false;
        expect(summaryReads).to.equal(0);
        expect(posts).to.be.empty;
      }
    );
  }

  it('does not offer review when a discovery callback finds a shared connection', async () => {
    server.auth_type = 'oauth';
    rememberRuleSuggestions(server.id);
    await open('#setup_mcp=discovery');
    await waitUntil(() => receipt().textContent!.includes('Scanned'));
    expect(!!button(receipt(), label)).to.be.false;
    expect(summaryReads).to.equal(0);
    expect(posts).to.be.empty;
  });

  it('opens from filtered detail with existing rules and verifies the reviewed write', async () => {
    workflows = [{ id: 'approval', name: 'Review queue', is_default: true }];
    await open('?server=records&mcp_rule=no_rules');
    await waitUntil(() => button(root, label));
    await review();
    expect(root.textContent).to.include('Review queue');
    expect(posts).to.be.empty;
    confirmSave = true;
    const apply = button(root, 'Apply preset')!;
    apply.click();
    apply.click();
    await waitUntil(() => root.textContent!.includes('Preset applied'));
    expect(posts).to.deep.equal(['/mcp-servers/records/rule-suggestions/save']);
    expect(body).to.deep.equal({
      read_only_preset: true,
      preset_review: Object.fromEntries(
        tools
          .filter((t) => t.is_enabled && !t.shadowed)
          .map((t) => [t.name, { hint: t.read_only_hint, choice: 'default' }])
      ),
      expected_rules: {
        list: null,
        edit: { id: 'existing', action: 'allow' },
        unknown: null,
        later: null,
      },
      rules: ['list', 'edit', 'unknown', 'later'].map((tool) => ({
        tool,
        action: tool === 'list' ? 'allow' : 'require_approval',
      })),
    });
    expect(summaryReads).to.equal(3);
    expect(root.querySelector('a[href="/console/rules?server=records"]')).to
      .exist;
  });

  async function scan(): Promise<void> {
    await open();
    await waitUntil(() => root.querySelector('[value=scan]'));
    root
      .querySelector('sl-menu')!
      .dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: { value: 'scan' } } })
      );
    await answerConfirmDialog(true);
  }

  it('offers review on the confirmed rescan without requesting suggestions', async () => {
    await scan();
    await waitUntil(() => root.textContent!.includes('tools discovered'));
    await waitUntil(() => button(root.querySelector('[role=status]')!, label));
    const status = root.querySelector('[role=status]')!;
    await review(status);
    expect(!!button(root, 'Apply preset')).to.equal(true);
    expect(posts).to.deep.equal(['/mcp-servers/records/scan']);
  });

  it('keeps setup and its selected service after review and a verified save', async () => {
    server.auth_type = 'oauth';
    server.connection_mode = 'per_member';
    rememberSetup('discovery:', session);
    rememberRuleSuggestions(server.id);
    await open('#setup_mcp=discovery');
    await waitUntil(() => button(receipt(), label));
    await review(receipt());
    confirmSave = true;
    server.no_rule = 0;
    button(root, 'Apply preset')!.click();
    await waitUntil(() => root.textContent!.includes('Preset applied'));
    button(root, 'Close')!.click();
    await waitUntil(() =>
      receipt().textContent!.replace(/\s+/g, ' ').includes('0 without a rule')
    );
    button(receipt(), 'Done')!.click();
    await waitUntil(
      () => location.search === '?setup=mcp&setup_service=records'
    );
    expect(posts).to.deep.equal(['/mcp-servers/records/rule-suggestions/save']);
  });

  for (const suffix of [
    '?connect=records&result=connected',
    '?assign=records#setup_mcp=success',
    '#setup_mcp=success&server=other',
    '#setup_mcp=discovery&server=records&server=other',
    '#setup_mcp=error',
  ]) {
    it('never resumes discovery from ' + suffix, async () => {
      server.auth_type = 'oauth';
      rememberRuleSuggestions(server.id);
      await open(suffix);
      expect(pendingRuleSuggestions()).to.be.null;
      expect(root.querySelector('connect-server')).to.be.null;
      expect(!!button(root, label)).to.equal(false);
      expect(summaryReads).to.equal(0);
      expect(posts).to.be.empty;
    });
  }

  for (const missing of [
    'manage_tools',
    'manage_policies',
    'view_approvals',
    'view_policies',
  ]) {
    it('withholds review without ' + missing, async () => {
      session.permissions = grants.filter((p) => p !== missing);
      server.auth_type = 'oauth';
      rememberRuleSuggestions(server.id);
      await open('?server=records#setup_mcp=success');
      await waitUntil(() => receipt().textContent!.includes('Scanned'));
      expect(!!button(receipt(), label)).to.equal(false);
      expect(!!button(root, label)).to.equal(false);
      expect(summaryReads).to.equal(0);
      expect(posts).to.be.empty;
    });
  }

  it('keeps a personal sign-in separate from unverified discovery', async () => {
    Object.assign(server, {
      auth_type: 'oauth',
      connection_mode: 'per_member',
      member_connection_state: 'connected',
      connection_state: 'disconnected',
    });
    rememberRuleSuggestions(server.id);
    await open('#setup_mcp=discovery');
    await waitUntil(() =>
      receipt().textContent!.includes('discovery unverified')
    );
    expect(!!button(receipt(), label)).to.equal(false);
    expect(posts).to.be.empty;
  });

  it('withholds review on an empty scan and preserves the server link', async () => {
    server.auth_type = 'oauth';
    server.tools = 0;
    tools = [];
    rememberRuleSuggestions(server.id);
    await open('#setup_mcp=success');
    await waitUntil(() => receipt().textContent!.includes('Scanned'));
    expect(!!button(receipt(), label)).to.equal(false);
    expect(receipt().querySelector('a[href="/console/tools?server=records"]'))
      .to.exist;
    expect(posts).to.be.empty;
  });

  it('rejects a scan receipt for another server', async () => {
    scanId = 'other';
    await scan();
    await waitUntil(() =>
      root.textContent!.includes('Could not verify the scan')
    );
    expect(!!button(root.querySelector('[role=status]')!, label)).to.equal(
      false
    );
    expect(posts).to.deep.equal(['/mcp-servers/records/scan']);
  });

  async function detail(): Promise<void> {
    await open();
    await waitUntil(() => button(root, label));
    await review();
  }

  it('reviews explicit lookups and replaces an every-call ask only on confirmation', async () => {
    tools = ['docs', 'search', 'whoami', 'execute'].map((name, i) => ({
      ...rows[0],
      id: name,
      name,
      upstream_name: name,
      read_only_hint: [false, false, true, null][i],
      destructive_hint: i === 3,
      inspection_profile: i === 3 ? 'fetch' : null,
      access_rules:
        i === 3 ? [{ ...existing, action: 'require_approval' }] : [],
    }));
    server.tools = 4;
    server.no_rule = 3;
    confirmSave = true;
    await detail();
    const split = root.querySelector('.read-preset')!;
    expect(split.textContent).to.include('Records marks this as not read-only');
    expect(split.textContent).to.include('Records provides no read-only hint');
    expect(split.textContent).to.include('Every script needs approval');
    for (const name of ['docs', 'search']) {
      split
        .querySelector<HTMLElement>(
          '[aria-label="Run ' + name + ' without approval"]'
        )!
        .click();
      await aTimeout(0);
    }
    button(split, 'Inspect scripts on this tool')!.click();
    await waitUntil(() => split.textContent!.includes('Read-only scripts run'));
    button(split, 'Apply preset')!.click();
    expect(await answerConfirmDialog(false)).to.include('execute');
    await waitUntil(
      () =>
        !document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog')
    );
    expect(posts).to.be.empty;
    button(split, 'Apply preset')!.click();
    await answerConfirmDialog(true);
    await waitUntil(() => root.textContent!.includes('Preset applied'));
    expect(posts).to.have.length(1);
    expect(body.preset_review).to.deep.equal({
      docs: { hint: false, choice: 'allow' },
      search: { hint: false, choice: 'allow' },
      whoami: { hint: true, choice: 'default' },
      execute: { hint: null, choice: 'inspect' },
    });
    expect(body.remove_every_call).to.deep.equal({
      execute: [{ id: 'existing', action: 'require_approval' }],
    });
    expect(
      tools[3].access_rules.map((r) => r.condition_expression)
    ).to.deep.equal(['code.writes', 'code.read_only']);

    button(root, 'Close')!.click();
    await waitUntil(
      () => !root.querySelector('.read-preset') && !!button(root, label)
    );
    await review();
    const again = root.querySelector('.read-preset')!;
    expect(again.textContent).to.include('Read-only scripts run');
    expect(again.textContent).not.to.include('Existing rules to review');
    expect(button(again, 'Inspect scripts on this tool')).to.be.undefined;
    again
      .querySelector<HTMLElement>('[aria-label="Run docs without approval"]')!
      .click();
    await aTimeout(0);
    button(again, 'Apply preset')!.click();
    await waitUntil(
      () => posts.length === 2 && root.textContent!.includes('Preset applied')
    );
    expect(body.remove_every_call).to.be.undefined;
    expect(body.expected_rules).to.deep.include({
      execute: [
        { id: 'execute0', action: 'require_approval' },
        { id: 'execute1', action: 'allow' },
      ],
    });
    expect(tools[1].access_rules[0].action).to.equal('require_approval');
  });

  it('checks the inventory and explains the default after a rejected preset', async () => {
    tools = tools
      .slice(0, 3)
      .map((t) => ({ ...t, read_only_hint: null, access_rules: [] }));
    server.tools = server.no_rule = 3;
    rejectSave = true;
    await detail();
    button(root, 'Apply preset')!.click();
    await waitUntil(() => button(root, 'Reload tools'));
    expect(root.textContent)
      .to.include('No rules saved')
      .and.include('3 tools enabled')
      .and.include('default allows every call');
    expect(summaryReads).to.equal(3);
    expect(posts).to.have.length(1);
  });

  it('distinguishes existing rules from a blocking default after a failure', async () => {
    rejectSave = true;
    mcpDefault = 'deny';
    await detail();
    button(root, 'Apply preset')!.click();
    await waitUntil(() => button(root, 'Reload tools'));
    expect(root.textContent)
      .to.include('Existing rules still apply to 1 tool')
      .and.include('default blocks every call');
  });

  it('verifies all three Ask rules before showing success', async () => {
    tools = tools
      .slice(0, 3)
      .map((t) => ({ ...t, read_only_hint: null, access_rules: [] }));
    server.tools = server.no_rule = 3;
    confirmSave = true;
    await detail();
    button(root, 'Apply preset')!.click();
    await waitUntil(() => root.textContent?.includes('Preset applied'));
    expect(summaryReads).to.equal(3);
    expect(body.rules).to.deep.equal(
      tools.map((t) => ({ tool: t.name, action: 'require_approval' }))
    );
  });

  it('allows Ask for all when discovery gives no hints', async () => {
    tools = tools.map((t) => ({
      ...t,
      read_only_hint: null,
      access_rules: [],
    }));
    await detail();
    expect(root.textContent).to.include('Ask for all');
    expect(button(root, 'Apply preset')).to.exist;
    expect(posts).to.be.empty;
  });

  it('restarts an interrupted check on the latest renewal without repeating Apply', async () => {
    await detail();
    const apply = button(root, 'Apply preset')!;
    confirmSave = true;
    let resume!: () => void;
    delay = new Promise((resolve) => (resume = resolve));
    apply.click();
    await waitUntil(() => summaryReads === 2);
    renewMember(memberToken(2));
    await waitUntil(() => summaryReads > 2);
    delay = undefined;
    renewMember(memberToken(3));
    await waitUntil(() => root.textContent!.includes('Preset applied'));
    resume();
    await aTimeout(20);
    expect(posts).to.deep.equal(['/mcp-servers/records/rule-suggestions/save']);
  });

  for (const change of ['none', 'grant', 'permission', 'login', 'person']) {
    it(
      'binds the open native preset to renewed authority · ' + change,
      async () => {
        Object.assign(server, { grant_revision: 'initial' });
        await detail();
        const apply = button(root, 'Apply preset')!;
        if (change === 'permission') profile.permissions = ['view_tools'];
        if (change === 'grant')
          Object.assign(server, { grant_revision: 'later' });
        if (change === 'person') profile.person_id = 'other';
        renewMember(
          change === 'login'
            ? 'x.' +
                btoa(
                  JSON.stringify({
                    sub: 'member',
                    account_id: 'account',
                    sid: 'other',
                  })
                ) +
                '.x'
            : memberToken(2)
        );
        if (change === 'none') {
          await waitUntil(() => summaryReads > 1);
          expect(button(root, 'Apply preset') === apply).to.equal(true);
        } else {
          await waitUntil(() => !button(root, 'Apply preset'));
          apply.click();
        }
        expect(posts).to.be.empty;
      }
    );
  }

  it('checks the original service revision across a submitted native preset', async () => {
    Object.assign(server, { grant_revision: 'initial' });
    await detail();
    confirmSave = true;
    let resume!: () => void;
    saving = new Promise((resolve) => (resume = resolve));
    button(root, 'Apply preset')!.click();
    await waitUntil(() => posts.length === 1);
    Object.assign(server, { grant_revision: 'later' });
    renewMember(memberToken(2));
    resume();
    await waitUntil(() => !root.textContent!.includes('Saving reviewed rules'));
    await aTimeout(25);
    expect(root.textContent).not.to.include('Preset applied');
    expect(posts).to.have.length(1);
  });

  it('does not weaken existing approval rules on reads', async () => {
    tools[0].access_rules = [{ ...existing, action: 'require_approval' }];
    await detail();
    expect(root.textContent).to.include('Existing rules to review');
    expect(!!button(root, 'Apply preset')).to.equal(false);
    expect(posts).to.be.empty;
  });

  for (const change of [
    'member',
    'server',
    'grant',
    'inventory',
    'scan',
    'workflow',
  ]) {
    it('refuses stale Apply after a change to the ' + change, async () => {
      await detail();
      if (change === 'member') profile.account_id = 'other';
      if (change === 'server') server.id = 'other';
      if (change === 'grant')
        profile.permissions = grants.filter((p) => p !== 'manage_tools');
      if (change === 'inventory') tools.pop();
      if (change === 'scan') server.last_scan_at = '2026-01-02T00:00:00Z';
      if (change === 'workflow')
        workflows = [{ id: 'review', name: 'Review queue', is_default: true }];
      const apply = button(root, 'Apply preset')!;
      apply.click();
      await waitUntil(() => root.querySelector('sl-dialog [role=alert]'));
      apply.click();
      if (change === 'workflow')
        expect(root.textContent).to.include('Tool access changed');
      else expect(!!button(root, 'Apply preset')).to.equal(false);
      expect(posts).to.be.empty;
    });
  }

  for (const reason of ['Cancel', 'navigation', 'new identity']) {
    it('abandons pending confirmation on ' + reason, async () => {
      await detail();
      let resume!: () => void;
      delay = new Promise((resolve) => {
        resume = resolve;
      });
      button(root, 'Apply preset')!.click();
      await waitUntil(() => summaryReads === 2);
      if (reason === 'Cancel') button(root, 'Cancel')!.click();
      if (reason === 'navigation') {
        history.pushState(null, '', '/console/tools?server=other');
        window.dispatchEvent(new PopStateEvent('popstate'));
      }
      if (reason === 'new identity')
        localStorage.setItem('accessToken', 'changed');
      resume();
      await aTimeout(35);
      expect(!!button(root, 'Apply preset')).to.equal(false);
      expect(posts).to.be.empty;
    });
  }

  it('does not claim success or resubmit if readback is incomplete', async () => {
    await detail();
    button(root, 'Apply preset')!.click();
    await waitUntil(() => button(root, 'Reload tools'));
    expect(root.textContent).not.to.include('Preset applied');
    expect(!!button(root, 'Apply preset')).to.equal(false);
    button(root, 'Reload tools')!.click();
    await waitUntil(() => summaryReads === 4 && !!button(root, 'Reload tools'));
    expect(posts).to.deep.equal(['/mcp-servers/records/rule-suggestions/save']);
  });

  it('distinguishes a dispatched save from a cancellable check and verifies again', async () => {
    await detail();
    confirmSave = true;
    let resume!: () => void;
    saving = new Promise((resolve) => {
      resume = resolve;
    });
    button(root, 'Apply preset')!.click();
    await waitUntil(() => posts.length === 1);
    expect(root.textContent).to.include('Saving reviewed rules');
    expect(!!button(root, 'Cancel')).to.equal(false);
    workflows = [
      { id: 'later', name: 'Changed destination', is_default: true },
    ];
    resume();
    await waitUntil(() => button(root, 'Reload tools'));
    expect(root.textContent).not.to.include('Preset applied');
    expect(posts).to.have.length(1);
  });
});
