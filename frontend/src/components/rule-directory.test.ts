import { memberToken, renewMember } from '../test-helpers/member-token';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, emulateMedia, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import {
  boundary,
  minorUnits,
  refundExpression,
  type Draft,
} from './rule-matches';
import type { RuleDirectory } from './rule-directory';
import type { WriteRule } from './write-rule';
import type { ToolDirectoryList } from './tool-directory';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import { resetConfirmDialogForTests } from './confirm-dialog';
import { pageTitle } from '../utils/page-title';
import type { RouterLocation } from '../router';
import type { ToolRulePage } from '../views/authed/tool-rule-page';
import '../views/authed/tool-rule-page';
import './rule-directory';
import '../views/authed/tools-view';
import '../views/authed/policies-view';

const tool = {
  adapters: [],
  id: 'server/refund',
  name: 'refund',
  source_name: 'Payments',
  source: 'mcp',
  fields: { amount: 'integer', currency: 'string' },
  revision: 'inventory',
};
const flow = {
  id: 'review',
  name: 'Finance',
  channel: 'Inbox',
  ready: true,
  timeout: 300,
  unanswered: 'Refuse',
  reviewers: 'Finance team',
  used: 1,
  rules: ['Refunds'],
  state: 'Ready',
  revision: 'workflow',
};
const items = Array.from({ length: 50 }, (_, i) => ({
  id: String(i),
  name: 'Check ' + i,
  tool_name: 'lookup',
  source: 'Server',
  action: 'deny',
  is_enabled: true,
  priority: i,
}));
const original = location.href;
function button(root: ShadowRoot, name: string): HTMLElement {
  const result = Array.from(
    root.querySelectorAll<HTMLElement>('sl-button')
  ).find((el) => el.textContent?.trim() === name);
  expect(result, name).to.exist;
  return result!;
}

describe('Reviewed console rules', () => {
  let session: ConsoleSession;
  let requests: URL[];
  let writes: { path: string; body: Draft }[];
  let fail = false;
  let empty = false;
  let sharedRows = 0;
  let made = 0;
  let rows: unknown[];
  let native: unknown;
  let defaultsDown = false;
  let denied: boolean;
  let renewed: string;
  let canSave = true;
  let canPropose = true;
  let hold = false;
  let release: () => void;
  let gate: Promise<void>;

  beforeEach(() => {
    session = {
      enabled: true,
      permissions: [
        'manage_tools',
        'view_tools',
        'view_policies',
        'view_approvals',
        'manage_approval_routes',
        'manage_policies',
      ],
      cache: new ConsoleReadCache({
        person: 'operator',
        effectivePerson: 'operator',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setNewConsoleForTest(true);
    setConsoleSession(session);
    requests = [];
    rows = items;
    native = { ...tool, enabled: true };
    renewed = '';
    denied = false;
    writes = [];
    fail = empty = hold = false;
    sharedRows = made = 0;
    canSave = canPropose = true;
    gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    localStorage.setItem('accessToken', 'test');
    history.replaceState(null, '', '/console/rules');
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      requests.push(url);
      const path = url.pathname.replace(/^\/api\/v1\/console\/rules/, '');
      const p = url.searchParams;
      // The tool-specific preset lookup is a read, even though it uses POST.
      if (path.endsWith('/rule-suggestions'))
        return Response.json({ server_id: 'server', code_presets: [] });
      if (init?.method === 'POST' || init?.method === 'PUT')
        writes.push({ path, body: JSON.parse(String(init.body)) });
      if (path === '/directory') {
        if (hold) await gate;
        const choices =
          p.get('kind') === 'workflows'
            ? [flow]
            : p.get('kind') === 'overrides'
              ? [{ id: 'agent', name: 'Build service' }]
              : p.get('kind') === 'members'
                ? [{ id: 'member', name: 'Operator' }]
                : p.get('kind') === 'native'
                  ? [native]
                  : [tool];
        return Response.json(
          p.has('count')
            ? { matched: 1, total: 1, generated: made }
            : { items: choices, nextCursor: null }
        );
      }
      if (path === '/index') {
        if (hold) await gate;
        if (denied) return Response.json({}, { status: 403 });
        if (fail) return Response.json({}, { status: 503 });
        if (p.has('count'))
          return Response.json({
            matched: empty ? 0 : 96,
            total: 96,
            ...(sharedRows ? { rows: sharedRows } : {}),
            ...(p.get('defaults') === 'false' ? { defaults: made } : {}),
          });
        if (p.has('copies_of'))
          return Response.json({
            items: [1, 2].map((i) => ({
              ...items[0],
              id: 'copy-' + i,
              name: 'Same rule',
              tool_name: 'lookup_' + i,
              is_enabled: i === 1,
            })),
            nextCursor: null,
          });
        return Response.json({ items: empty ? [] : rows, nextCursor: 'next' });
      }
      if (path.endsWith('/auth/users/me'))
        return Response.json({
          id: 'operator',
          account_id: 'account',
          permissions: renewed === 'lost' ? [] : session.permissions,
        });
      if (path === '/case/one')
        return Response.json({
          tool,
          workflow_id: flow.id,
          outcome: 'declined',
          can_save: canSave,
          can_propose: canPropose,
        });
      if (path === '/case/expired')
        return Response.json(
          { detail: 'This case has expired.' },
          { status: 404 }
        );
      if (path === '/case/one/proposal')
        return Response.json({ id: 'suggestion' });
      if (path === '/review') {
        if (fail)
          return Response.json(
            { detail: 'Review matches again.' },
            { status: 409 }
          );
        return Response.json(
          p.has('count')
            ? {
                revision: 'checked',
                totals: { Matched: 1, Excluded: 95 },
                matched: 96,
                total: 96,
              }
            : {
                items: [],
                nextCursor: null,
                revision: 'checked',
                comparison: [
                  {
                    saved: { outcome: 'allowed' },
                    proposed: { outcome: 'approval_required', workflow: flow },
                  },
                ],
                sample: 'refund',
                sample_id: tool.id,
                order: ['Refunds'],
              }
        );
      }
      if (path === '/apply') {
        if (denied)
          return Response.json({ detail: 'Access changed.' }, { status: 403 });
        if (hold) await gate;
        if (renewed === 'refused') return Response.json({}, { status: 401 });
        return Response.json({ ids: ['new'] });
      }
      if (path === '/verify')
        return Response.json({
          results: [{ outcome: 'approval_required', workflow: flow }],
        });
      if (path === '/detail') return Response.json({ tool, rules: [] });
      if (path === '/routing') return Response.json({ ...flow, required: 1 });
      if (path === '/native' && denied)
        return Response.json({ detail: 'Access changed.' }, { status: 403 });
      if (path === '/native')
        return Response.json({
          warnings: [],
          revision: 'default',
          items: [],
          inherited: 4,
          overrides: 1,
          route: flow,
        });
      if (path.endsWith('/governance-defaults') && defaultsDown)
        return Response.json({}, { status: 500 });
      if (path.endsWith('/governance-defaults'))
        return Response.json({
          defaults: {
            native_tool_approvals: 'enforce',
            approval_workflow_id: flow.id,
          },
          override_agent_ids: ['agent'],
        });
      if (path.endsWith('/approval-routes/review'))
        return Response.json({
          ...flow,
          approval_type: 'standard',
          timeout_seconds: 300,
        });
      return Response.json({
        features: {},
        connections: [],
        advanced_approvals: false,
      });
    });
  });
  afterEach(async () => {
    release();
    sinon.restore();
    resetConfirmDialogForTests();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', original);
    await emulateMedia({ reducedMotion: 'no-preference' });
    await setViewport({ width: 1280, height: 800 });
  });
  async function mount(kind = 'rules'): Promise<ShadowRoot> {
    const node = await fixture<RuleDirectory>(
      html`<rule-directory .session=${session} .kind=${kind}></rule-directory>`
    );
    return node.shadowRoot!;
  }
  for (const kind of ['member', 'agent', 'client']) {
    it('names the ' + kind + ' and opens the scoped rule', async () => {
      rows = [
        {
          ...items[0],
          id: 'specific',
          caller: { kind, id: 'one', label: 'Selected caller' },
        },
      ];
      const root = await mount();
      const list = root.querySelector<ToolDirectoryList>(
        'tool-directory-list'
      )!;
      await waitUntil(() => list.rows.length === 1);
      expect(list.shadowRoot!.textContent).to.contain('Selected caller');
      expect(
        list.shadowRoot!.querySelector<HTMLAnchorElement>('.name a')!.href
      ).to.contain('rule=specific');
      expect(
        list.shadowRoot!.querySelector<HTMLAnchorElement>('.name a')!.href
      ).to.contain('editor=advanced');
    });
  }
  it('opens the exact rule review in Rules and drops it on scope loss', async () => {
    history.replaceState(null, '', '/console/policies?proposal=example');
    const page = await fixture(html`<policies-view></policies-view>`);
    const rules = page.shadowRoot!.querySelector('rule-directory')!;
    await rules.updateComplete;
    const proposals = () => rules.shadowRoot!.querySelector('policy-proposals');
    expect(proposals()).to.exist;
    const reads = requests.filter((u) =>
      u.pathname.endsWith('/policies/proposals')
    );
    expect(reads.map((u) => u.searchParams.get('proposal'))).to.eql([
      'example',
    ]);
    expect(writes).to.be.empty;
    session.cache.dispose();
    await rules.updateComplete;
    expect(proposals()).to.equal(null);
  });

  it('loads only personal proposals for rule viewers', async () => {
    session.permissions = ['view_tools', 'view_policies'];
    const root = await mount();
    expect(root.querySelector('policy-proposals')).to.exist;
    await waitUntil(() =>
      requests.some((u) => u.pathname.endsWith('/policies/proposals/mine'))
    );
    expect(
      requests.some((u) => u.pathname.endsWith('/policies/proposals'))
    ).to.equal(false);
  });

  async function editor(path = 'one'): Promise<ShadowRoot> {
    const node = await fixture<WriteRule>(
      html`<write-rule
        .session=${session}
        .address=${location.origin + '/console/rules/edit?from_approval=' + path}
      ></write-rule>`
    );
    await waitUntil(() => !!node.shadowRoot?.querySelector('[role=alert],h2'));
    return node.shadowRoot!;
  }

  for (const width of [390, 820, 1280, 1440])
    it('uses independent totals and bounded rows at ' + width, async () => {
      await setViewport({ width, height: 844 });
      await emulateMedia({ reducedMotion: 'reduce' });
      hold = true;
      const root = await mount();
      const list = () =>
        root.querySelector<ToolDirectoryList>('tool-directory-list')!;
      expect(list().loading).to.equal(true);
      release();
      await waitUntil(() => list()?.rows.length === 50 && !!list()?.count);
      expect(list().count?.matched).to.equal(96);
      const table = list().shadowRoot!;
      expect(table.textContent).to.contain('Order per tool');
      expect(table.querySelector('.compact-summary')?.textContent).to.contain(
        'Refused · Order 1 for this tool'
      );
      expect(table.querySelector('.rule-tool')?.textContent).to.equal('lookup');
      expect(
        requests.some((r) => r.searchParams.get('limit') === '50')
      ).to.equal(true);
      expect(requests.some((r) => r.searchParams.has('count'))).to.equal(true);
      expect(
        list().shadowRoot!.querySelectorAll('tr[data-id]').length
      ).to.be.lessThan(50);
      expect(root.querySelector('main')!.scrollWidth).to.be.at.most(width);
      expect(root.querySelectorAll('[variant=primary]')).to.have.length(1);
    });
  it('says what a call really gets, not only what the rule says', async () => {
    const rule = { ...items[0], source: 'agent', tool_source: 'agent' };
    const cases: [object, string, string][] = [
      [{ action: 'require_approval', effect: 'held' }, 'Held', ''],
      [
        { effect: 'none', effect_reason: 'native_route', tool_default: true },
        'No effectroute only',
        'does not hold a native tool',
      ],
      [
        { effect: 'refused', effect_reason: 'tool_off', action: 'allow' },
        'Refusedtool is off',
        'every call is refused',
      ],
      [
        { effect: 'held', effect_reason: 'tool_route', is_enabled: false },
        "Heldby the tool's route",
        'own approval route holds',
      ],
      [{ effect: 'none', is_enabled: false }, 'No effectrefused when on', ''],
      // An older server says nothing about the effect.
      [{ action: 'allow' }, 'Allowed', ''],
    ];
    rows = cases.map(([values], i) => ({ ...rule, ...values, id: 'r' + i }));
    const root = await mount();
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => list.rows.length === rows.length);
    await list.updateComplete;
    const cells = list.shadowRoot!.querySelectorAll('tr.data td:nth-child(4)');
    cases.forEach(([, text, title], i) => {
      expect(cells[i].textContent!.replace('Outcome · ', '').trim()).to.equal(
        text
      );
      if (title)
        expect(
          cells[i].querySelector('[title]')!.getAttribute('title')
        ).to.contain(title);
    });
    expect(
      list.shadowRoot!.querySelector('tr.data:nth-child(2) td:nth-child(2)')!
        .textContent
    ).to.contain('Tool on');
  });

  for (const [kind, key, own, all] of [
    ['rules', 'defaults', 'false', '39 tools have an approval route'],
    ['workflows', 'generated', '', '39 routes made by Preloop'],
  ])
    it(
      'counts what nobody wrote in one line and opens it: ' + kind,
      async () => {
        made = 39;
        const root = await mount(kind);
        await waitUntil(() => !!root.querySelector('.made'));
        const line = (): HTMLElement =>
          root.querySelector<HTMLElement>('.made')!;
        expect(line().textContent).to.contain(all);
        const last = (): URL =>
          requests.filter((url) => url.searchParams.has(key) || !own).at(-1)!;
        expect(last().searchParams.get(key) ?? '').to.equal(own);
        line().querySelector('button')!.click();
        await waitUntil(() =>
          requests.some((url) => url.searchParams.get(key) === 'true')
        );
        await waitUntil(() => line().textContent!.includes('Back to your'));
        expect(location.search).to.contain('made=1');
        requests = [];
        line().querySelector('button')!.click();
        await waitUntil(() => line()?.textContent?.includes('Show'));
        expect(location.search).not.to.contain('made');
        expect(requests.every((url) => url.searchParams.get(key) !== 'true')).to
          .be.true;
      }
    );

  it('shows everything about a tool that was asked for by name', async () => {
    history.replaceState(null, '', '/console/rules?tool=lookup');
    await mount();
    await waitUntil(() =>
      requests.some((url) => url.pathname.endsWith('/index'))
    );
    for (const url of requests.filter((u) => u.pathname.endsWith('/index')))
      expect(url.searchParams.get('defaults') || '').to.equal('');
  });

  it('links only visible held workflows, including inherited and legacy results', async () => {
    const held = {
      ...items[0],
      action: 'require_approval',
      workflow: 'Review',
      workflow_id: 'chosen',
    };
    rows = [
      { ...held, workflow_source: 'account' },
      { ...held, id: 'tool', workflow_source: 'tool' },
      { ...held, id: 'explicit', workflow_source: 'rule' },
      { ...held, id: 'legacy' },
      { ...held, id: 'name', workflow_id: undefined },
      { ...held, id: 'gone', workflow: null, workflow_source: 'missing' },
      { ...held, id: 'refuse', action: 'deny' },
      { ...held, id: 'hidden', workflow_source: 'unavailable' },
    ];
    const root = await mount();
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => list.rows.length === rows.length);
    await list.updateComplete;
    const values = Array.from(
      list.shadowRoot!.querySelectorAll('tr.data td:nth-child(5)')
    );
    expect(
      values.map((el) => el.querySelector('a')?.textContent?.trim())
    ).to.deep.equal([
      'Default: Review',
      'Default: Review',
      'Review',
      'Review',
      undefined,
      undefined,
      undefined,
      undefined,
    ]);
    expect(values[0].querySelector('a')?.getAttribute('href')).to.equal(
      '/console/inbox/approval-routes?edit_workflow=chosen'
    );
    expect(values[4].textContent).to.contain('Review');
    expect(values[5].textContent).to.contain('No route');
    expect(values[6].textContent).not.to.contain('Review');
    expect(values[7].textContent).to.contain('Unavailable');
    expect(values[7].textContent).not.to.contain('Review');
  });

  it('targets a single workflow for readers and removes routing on revocation', async () => {
    session.permissions = ['view_tools', 'view_policies', 'view_approvals'];
    rows = [
      {
        ...items[0],
        action: 'require_approval',
        workflow: 'Private review',
        workflow_id: 'one',
      },
    ];
    const root = await mount();
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => list.rows.length === 1);
    expect(
      list.shadowRoot!.querySelector('.fact a')?.getAttribute('href')
    ).to.equal('/console/inbox/approval-routes?tool=one');
    denied = true;
    const cached = await mount();
    await waitUntil(() => session.cache.disposed);
    expect(cached.querySelector('main')).to.equal(null);
    expect(root.querySelector('main')).to.equal(null);
  });

  it('withholds workflow details, filters and links without approval access', async () => {
    session.permissions = ['view_tools', 'view_policies'];
    rows = [
      {
        ...items[0],
        action: 'require_approval',
        workflow: 'Private review',
        workflow_id: 'one',
      },
    ];
    hold = true;
    const root = await mount();
    release();
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => list.rows.length === 1);
    list
      .shadowRoot!.querySelector<HTMLButtonElement>('.action button')!
      .click();
    await list.updateComplete;
    expect(list.shadowRoot!.textContent).not.to.include('Private review');
    expect(
      list.shadowRoot!.querySelector('a[href*="approval-routes"]')
    ).to.equal(null);
    button(root, 'Filters').click();
    await (root.host as RuleDirectory).updateComplete;
    expect(root.querySelector('[aria-label="Route"]')).to.equal(null);
  });

  it('wraps long rule and workflow names without widening the phone view', async () => {
    await setViewport({ width: 390, height: 844 });
    const name = 'A'.repeat(240);
    const workflow = 'Approval '.repeat(30).trim();
    rows = [
      {
        ...items[0],
        name,
        action: 'require_approval',
        workflow,
        workflow_id: 'chosen',
        workflow_source: 'account',
      },
    ];
    const root = await mount();
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(
      () => !!list.shadowRoot!.querySelector('tr.data .action button')
    );
    list
      .shadowRoot!.querySelector<HTMLButtonElement>('.action button')!
      .click();
    await list.updateComplete;
    const link = list.shadowRoot!.querySelector<HTMLElement>(
      '.details a.workflow'
    )!;
    expect(link.textContent).to.contain(workflow);
    expect(link.getBoundingClientRect().right).to.be.at.most(390);
    expect(list.scrollWidth).to.be.at.most(390);
    expect(
      list.shadowRoot!.querySelector('.details strong')?.textContent
    ).to.contain(name);
  });
  it('shows no part of a third line of a long rule name on a phone', async () => {
    await setViewport({ width: 320, height: 844 });
    rows = [
      {
        ...items[0],
        name: 'Ask the person who sent it before another run '.repeat(4).trim(),
        tool_name: 'a_tool_with_a_long_name_that_takes_more_lines',
        source: 'A server whose name also needs more than one line here',
      },
    ];
    const root = await mount();
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => !!list.shadowRoot!.querySelector('tr.data .name a'));
    const link = list.shadowRoot!.querySelector<HTMLElement>('.name a')!;
    const line = parseFloat(getComputedStyle(link).lineHeight);
    expect(link.getBoundingClientRect().height).to.be.at.most(2 * line + 1);
    link.style.webkitLineClamp = 'none';
    expect(
      link.getBoundingClientRect().height,
      'the whole name needs a third line'
    ).to.be.above(2 * line + 1);
  });
  it('uses a single scrollable tab row and puts sorting under Filters on phones', async () => {
    await setViewport({ width: 390, height: 844 });
    rows = [{ ...items[0], name: 'Check inventory before dispatch · 123' }];
    const root = await mount();
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => list.rows.length === 1);
    const tabs = Array.from(root.querySelectorAll('nav a'));
    expect(
      new Set(tabs.map((a) => a.getBoundingClientRect().top)).size
    ).to.equal(1);
    expect(
      list.shadowRoot!.querySelector<HTMLElement>('.sort')!.offsetHeight
    ).to.equal(0);
    expect(root.querySelector<HTMLElement>('sl-select')!.offsetHeight).to.equal(
      0
    );
    button(root, 'Filters').click();
    await (root.host as RuleDirectory).updateComplete;
    expect(
      root.querySelector<HTMLElement>('[aria-label="Sort by"]')!.offsetHeight
    ).to.be.greaterThan(0);
    expect(
      root.querySelector<HTMLElement>('sl-select')!.offsetHeight
    ).to.be.greaterThan(0);
  });

  it('keeps stale rows on a failed refresh, then clears them on scope disposal', async () => {
    const root = await mount();
    await waitUntil(
      () =>
        root.querySelector<ToolDirectoryList>('tool-directory-list')?.rows
          .length === 50
    );
    fail = true;
    const second = await mount();
    await waitUntil(() => !!second.querySelector('[role=alert]'));
    expect(
      second.querySelector<ToolDirectoryList>('tool-directory-list')?.rows
    ).to.have.length(50);
    session.cache.dispose();
    await waitUntil(() => !second.querySelector('main'));
  });
  it('offers filter recovery on a missed search and focuses search from the keyboard', async () => {
    empty = true;
    history.replaceState(null, '', '/console/rules?q=abcdef12');
    const root = await mount();
    await waitUntil(() => !!root.querySelector('.empty'));
    expect(root.textContent).to.contain('Clear filters');
    expect(root.querySelector('.count')!.textContent).to.include('saved rules');
    expect(root.textContent).to.contain('No saved rules match');
    await sendKeys({ press: '/' });
    expect(root.activeElement?.tagName).to.equal('SL-INPUT');
  });

  function withdrawManagement(): void {
    session = {
      ...session,
      permissions: session.permissions!.filter((p) => p !== 'manage_policies'),
      cache: new ConsoleReadCache({
        ...session.cache.scope,
        accessRevision: '2',
      }),
    };
    setConsoleSession(session);
  }

  it('leaves shell focus alone on renewal but announces a new Rules address', async () => {
    const shell = await fixture<HTMLButtonElement>(html`<button>Find</button>`);
    const root = await mount();
    const page = root.host as RuleDirectory;
    expect(root.activeElement?.localName).to.equal('h1');
    shell.focus();
    withdrawManagement();
    await page.updateComplete;
    page.session = session;
    await page.updateComplete;
    expect(document.activeElement === shell).to.be.true;

    page.address = location.origin + '/console/rules?state=off';
    await page.updateComplete;
    expect(root.activeElement?.localName).to.equal('h1');
  });

  it('restores the search selection when renewal picks up an in-place filter', async () => {
    const root = await mount();
    const page = root.host as RuleDirectory;
    await sendKeys({ press: '/' });
    await sendKeys({ type: 'Check' });
    const input = (): HTMLInputElement =>
      root
        .querySelector('sl-input.search')!
        .shadowRoot!.querySelector('input')!;
    input().setSelectionRange(1, 4, 'backward');
    withdrawManagement();
    await page.updateComplete;
    expect(root.querySelector('main')).to.be.null;
    page.address = location.href;
    page.session = session;
    await page.updateComplete;
    await root.querySelector('sl-input')!.updateComplete;
    expect(input().matches(':focus')).to.be.true;
    expect([
      input().value,
      input().selectionStart,
      input().selectionEnd,
      input().selectionDirection,
    ]).to.eql(['Check', 1, 4, 'backward']);
    expect(writes).to.be.empty;
  });

  it('recovers to the heading when the focused manager action disappears', async () => {
    const root = await mount();
    const page = root.host as RuleDirectory;
    const action = button(root, 'Describe a change');
    action.focus();
    expect(root.activeElement === action).to.be.true;
    withdrawManagement();
    page.session = session;
    await page.updateComplete;
    expect(action.isConnected).to.be.false;
    expect(root.activeElement?.localName).to.equal('h1');
  });

  it('respects a focus move while the replacement session is pending', async () => {
    const shell = await fixture<HTMLButtonElement>(html`<button>Find</button>`);
    const root = await mount();
    const page = root.host as RuleDirectory;
    await sendKeys({ press: '/' });
    withdrawManagement();
    await page.updateComplete;
    page.session = session;
    shell.focus();
    await page.updateComplete;
    await root.querySelector('sl-input')!.updateComplete;
    expect(document.activeElement === shell).to.be.true;
  });

  it('keeps focus on a surviving tab when focus moves before disposal renders', async () => {
    const root = await mount();
    const page = root.host as RuleDirectory;
    button(root, 'Describe a change').focus();
    withdrawManagement();
    const tab = 'nav a[href="/console/rules/policy-file"]';
    root.querySelector<HTMLAnchorElement>(tab)!.focus();
    await page.updateComplete;
    page.session = session;
    await page.updateComplete;
    expect(root.activeElement?.matches(tab)).to.be.true;
  });

  it('returns to Write a rule when the blank panel is dismissed', async () => {
    await emulateMedia({ reducedMotion: 'reduce' });
    const root = await mount();
    const trigger = button(root, 'Write a rule');
    trigger.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(
      () => !!root.querySelector('write-rule')?.shadowRoot?.activeElement
    );
    // An open dialog takes the focus back, so it has to be gone first.
    let open: boolean | undefined;
    trigger.addEventListener('focus', () => {
      open = !!root.querySelector('write-rule');
    });
    await sendKeys({ press: 'Escape' });
    await waitUntil(() => !root.querySelector('write-rule'));
    await waitUntil(() => root.activeElement === trigger);
    expect(open).to.equal(false);
    expect(writes).to.be.empty;
  });

  it('makes no request for a forbidden directory or a classic frame', async () => {
    session.permissions = [];
    const root = await mount();
    expect(root.textContent).to.contain('cannot open');
    expect(requests).to.be.empty;
    session.enabled = false;
    const other = await mount();
    expect(other.querySelector('tool-directory-list')).to.equal(null);
    expect(requests).to.be.empty;
  });
  it('retains a case selection during refresh and requires a separate save', async () => {
    hold = true;
    const root = await editor();
    button(root, 'Continue').click();
    await waitUntil(() => !!root.querySelector('rule-picker'));
    const select = root
      .querySelector('rule-picker')!
      .shadowRoot!.querySelector('select')!;
    select.value = 'review';
    select.dispatchEvent(new Event('change'));
    release();
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('rule-matches'));
    expect(writes.map((r) => r.path)).to.deep.equal(['/review', '/review']);
    expect(writes[0].body.workflow_id).to.equal(flow.id);
    expect(writes[0].body.samples).to.deep.equal(boundary(10000));
    expect(writes[0].body.condition_expression).to.equal(
      refundExpression(10000)
    );
    expect(root.textContent).to.contain('Finance team');
    button(root, 'Back').click();
    await waitUntil(() => !!root.querySelector('rule-picker'));
    fail = true;
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('Review matches again.');
    expect(root.querySelector<HTMLInputElement>('[inputmode]')?.value).to.equal(
      '100'
    );
    expect(writes.some((r) => r.path === '/apply')).to.equal(false);
  });
  it('keeps the editor draft in memory and rejects a hold without a workflow', async () => {
    const node = await fixture<WriteRule>(
      html`<write-rule overlay .session=${session}></write-rule>`
    );
    const root = node.shadowRoot!;
    root
      .querySelector('rule-picker')!
      .dispatchEvent(new CustomEvent('choose', { detail: tool }));
    button(root, 'Continue').click();
    await node.updateComplete;
    button(root, 'Review rule').click();
    await node.updateComplete;
    expect(root.textContent).to.contain('Choose an approval route');
    button(root, 'Open editor').click();
    await node.updateComplete;
    expect(root.querySelector<HTMLInputElement>('[inputmode]')?.value).to.equal(
      '100'
    );
    expect(root.textContent).to.contain('Create route');
    expect(writes).to.be.empty;
  });
  for (const lost of ['manage_tools', 'manage_policies', 'view_approvals'])
    it('keeps Rules readable without ' + lost, async () => {
      session.permissions = session.permissions!.filter((p) => p !== lost);
      history.replaceState(null, '', '/console/rules?dialog=write');
      const root = await mount();
      const list = root.querySelector<ToolDirectoryList>(
        'tool-directory-list'
      )!;
      await waitUntil(() => list.rows.length > 0);
      expect(!!root.querySelector('write-rule')).to.be.false;
      expect(!!root.querySelector('header [variant=primary]')).to.be.false;
      expect(list.shadowRoot!.querySelector('a[href="/console/rules?tool=0"]'))
        .to.exist;
      expect(list.shadowRoot!.querySelector('a[href*="rules/edit"]')).not.to
        .exist;
      expect(writes).to.be.empty;
    });

  it('displays the stored seed as a route without writing a rename', async () => {
    sinon.stub(flow, 'name').value('Default Approval Workflow');
    const root = await mount('workflows');
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => list.rows.length === 1);
    await list.updateComplete;
    expect(list.shadowRoot!.textContent).to.contain('Default Approval Route');
    expect(list.rows[0].name).to.equal('Default Approval Workflow');
    expect(list.rows[0].id).to.equal(flow.id);
    expect(writes).to.be.empty;
  });

  it('keeps workflow editing but withholds rebinding from tools-only managers', async () => {
    session.permissions = [
      'manage_tools',
      'view_approvals',
      'manage_approval_routes',
    ];
    const root = await mount('workflows');
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => !!list.shadowRoot!.querySelector('.action button'));
    list
      .shadowRoot!.querySelector<HTMLButtonElement>('.action button')!
      .click();
    await list.updateComplete;
    expect(list.shadowRoot!.textContent).to.contain('Edit route');
    expect(list.shadowRoot!.textContent).not.to.contain('Delete');
    expect(root.textContent).to.contain('Create route');
    expect(writes).to.be.empty;
  });

  it('withholds direct native actions but keeps export and reads', async () => {
    session.permissions = [
      'manage_tools',
      'view_approvals',
      'view_tools',
      'view_policies',
    ];
    const list = await nativeDetails();
    const root = list.host.getRootNode() as ShadowRoot;
    expect(root.textContent).not.to.contain('Apply shell preset');
    expect(root.textContent).not.to.contain('Import configuration');
    expect(root.textContent).to.contain('Export configuration');
    expect(list.querySelector('sl-switch')).to.be.null;
    expect(list.textContent).not.to.contain('Write a rule');
    expect(list.textContent).to.contain('All rules');
    expect(writes).to.be.empty;
  });

  it('discards the save action after an account veto without submitting a suggestion', async () => {
    const root = await editor();
    button(root, 'Continue').click();
    await waitUntil(() => !!root.querySelector('rule-picker'));
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('rule-matches'));
    denied = true;
    button(root, 'Save rule').click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('Access changed.');
    expect(root.textContent).not.to.contain('Review rule');
    expect(root.textContent).not.to.contain('Save rule');
    expect(writes.map((r) => r.path)).to.eql(['/review', '/review', '/apply']);
  });

  it('uses the current session even after the case allowed a save', async () => {
    const root = await editor();
    button(root, 'Continue').click();
    await waitUntil(() => !!root.querySelector('rule-picker'));
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('rule-matches'));
    const stale = button(root, 'Save rule');
    session.permissions = ['manage_tools', 'view_approvals'];
    const node = root.host as WriteRule;
    node.requestUpdate();
    await node.updateComplete;
    stale.click();
    expect(root.textContent).not.to.contain('Save rule');
    expect(root.textContent).not.to.contain('Propose rule');
    expect(root.textContent).to.contain('cannot save');
    expect(writes.some((request) => request.path === '/apply')).to.equal(false);
  });

  it('retains the suggestion review action without direct authority', async () => {
    session.permissions = ['manage_tools', 'view_approvals'];
    canSave = false;
    const root = await editor('one&proposal=suggestion');
    expect(root.textContent).not.to.contain('Propose rule');
    expect(root.textContent).to.contain('Review rule proposal');
    button(root, 'Mark proposal reviewed').click();
    await waitUntil(() => writes.length === 1);
    expect(writes[0].path).to.equal('/proposal/suggestion/close');
    expect(writes[0].body).to.eql({});
  });

  it('limits a routed approver to an argument-free proposal', async () => {
    session.permissions = [
      'manage_tools',
      'view_approvals',
      'decide_approvals',
    ];
    canSave = false;
    const root = await editor();
    expect(root.querySelector('rule-picker')).to.equal(null);
    expect(root.textContent).to.contain('Propose a rule from this call');
    expect(root.textContent).not.to.contain('Step 1 of 4');
    button(root, 'Propose rule').click();
    await waitUntil(() => !!root.querySelector('[role=status]'));
    expect(writes).to.deep.equal([{ path: '/case/one/proposal', body: {} }]);
    expect(root.textContent).to.contain('Withdraw pending proposal');
  });
  it('honors a case veto on both actions despite a stale session', async () => {
    session.permissions = [...session.permissions!, 'decide_approvals'];
    canSave = canPropose = false;
    const root = await editor();
    expect(root.textContent).to.contain('cannot save');
    expect(root.textContent).not.to.contain('Propose rule');
    expect(root.querySelector('[variant=primary]')).to.be.null;
    expect(writes).to.be.empty;
  });

  it('withholds direct overrides on a bookmarked agent without agent management', async () => {
    const node = await fixture<WriteRule>(
      html`<write-rule
        .session=${session}
        .address=${location.origin + '/console/rules/edit?agent_id=agent'}
      ></write-rule>`
    );
    expect(node.shadowRoot!.textContent).to.contain('cannot save');
    expect(node.shadowRoot!.textContent).not.to.contain('Review rule');
    expect(writes).to.be.empty;
  });

  it('handles an expired case without opening a blank draft', async () => {
    const root = await editor('expired');
    expect(root.textContent).to.contain('expired');
    expect(root.querySelector('rule-picker')).to.equal(null);
    expect(writes).to.be.empty;
  });
  it('resolves both guided entry aliases and tests a selected member without applying', async () => {
    history.replaceState(null, '', '/console/rules?dialog=write&keep=1#where');
    const page = await mount();
    const sheet = page.querySelector<WriteRule>('write-rule')!;
    expect(sheet).to.exist;
    sheet.dispatchEvent(new CustomEvent('close'));
    expect(location.search + location.hash).to.equal('?keep=1#where');
    session.permissions = [
      ...session.permissions!,
      'view_users',
      'manage_account',
    ];
    const node = await fixture<WriteRule>(
      html`<write-rule
        .session=${session}
        .address=${location.origin + '/console/rules/edit?fromCase=one'}
      ></write-rule>`
    );
    const root = node.shadowRoot!;
    await waitUntil(() => !!root.querySelector('h2'));
    button(root, 'Continue').click();
    await node.updateComplete;
    root.querySelector('details')!.open = true;
    const picker = () =>
      root.querySelector('rule-picker[kind=members]')?.shadowRoot;
    await waitUntil(() => !!picker()?.querySelector('option[value=member]'));
    const select = picker()!.querySelector('select')!;
    select.value = 'member';
    select.dispatchEvent(new Event('change'));
    await node.updateComplete;
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('rule-matches'));
    expect(writes[0].body.member_id).to.equal('member');
    expect(root.textContent).to.contain('Testing as Operator');
    expect(writes.some((r) => r.path === '/apply')).to.equal(false);
  });
  it('loads named exceptions only when the default is expanded', async () => {
    session.permissions = [...session.permissions!, 'view_agents'];
    const root = await mount('native');
    await waitUntil(() => root.textContent?.includes('1 override') === true);
    expect(
      requests.some((r) => r.searchParams.get('kind') === 'overrides')
    ).to.equal(false);
    root.querySelector('details')!.open = true;
    const list = () =>
      root.querySelector<ToolDirectoryList>('details tool-directory-list');
    await waitUntil(() => list()?.rows.length === 1);
    expect(list()?.rows[0]).to.include({ name: 'Build service' });
  });
  it('keeps native setup and transfer actions alongside presets and advanced settings', async () => {
    const root = await mount('native');
    const actions = () =>
      [...root.querySelectorAll('header sl-menu-item')].map((item) =>
        item.textContent?.trim()
      );
    expect(actions()).to.include.members([
      'Connect an agent',
      'Connection setup',
      'Import configuration',
      'Export configuration',
      'Apply shell preset',
      'Usage and tool settings',
    ]);
    const result = sinon.spy();
    root.host.addEventListener('tools-action', result);
    root.querySelector<HTMLElement>('sl-menu-item[value=export]')!.click();
    await waitUntil(() => result.called);
    expect(result.firstCall.args[0].detail).to.equal('export');
    expect(writes).to.be.empty;
  });

  it('ends the wait when the account default cannot be read', async () => {
    defaultsDown = true;
    const root = await mount('native');
    try {
      await waitUntil(() => root.querySelector('[role=alert]'));
      const summary = root.querySelector('main > details > summary')!;
      expect(summary.querySelector('sl-skeleton')).to.equal(null);
      expect(summary.textContent!.trim()).to.equal(
        'Account default not loaded'
      );
      const alert = root.querySelector('[role=alert]')!;
      expect(alert.textContent).to.contain(
        'Could not load the account default.'
      );
      const again = alert.querySelector('sl-button')!;
      expect(again.textContent!.trim()).to.equal('Try again');
      defaultsDown = false;
      again.click();
      await waitUntil(() => summary.textContent!.includes('Enforce'));
      expect(root.querySelector('[role=alert]')).to.equal(null);
    } finally {
      defaultsDown = false;
    }
  });
  it('omits native changes and imports for readers', async () => {
    session.permissions = ['view_tools'];
    const root = await mount('native');
    expect(root.querySelector('header sl-menu-item[value=import]')).to.be.null;
    expect(root.querySelector('header sl-button[variant=primary]')).to.be.null;
    expect(root.querySelector('header sl-menu-item[value=export]')).to.exist;
  });

  it('keeps the editor title and the call origin on old bookmarks', async () => {
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    for (const [search, title] of [
      ['?keep=1', 'Rule editor'],
      ['?fromCase=one', 'Create a rule from this call'],
      ['?from_approval=one', 'Create a rule from this call'],
    ]) {
      history.replaceState(null, '', '/console/rule-editor' + search + '#here');
      await page.onAfterEnter({
        searchParams: new URLSearchParams(search),
      } as RouterLocation);
      await page.updateComplete;
      expect(location.pathname + location.search + location.hash).to.equal(
        '/console/rules/edit' + search + '#here'
      );
      expect(document.title).to.equal(pageTitle(title));
    }
  });

  it('drops a pending workflow edit and its late results when access is revoked', async () => {
    history.replaceState(
      null,
      '',
      '/console/tools?edit_workflow=review&keep=1#where'
    );
    hold = true;
    const root = await mount('workflows');
    expect(
      requests.some((r) => r.searchParams.get('scope') === 'review')
    ).to.equal(true);
    session.cache.dispose();
    release();
    await (root.host as RuleDirectory).updateComplete;
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(root.querySelector('main,approval-workflow-dialog')).to.equal(null);
    expect(root.textContent).not.to.contain(flow.name);
    expect(writes).to.be.empty;
  });

  async function nativeDetails(): Promise<ShadowRoot> {
    const root = await mount('native');
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => !!list.shadowRoot!.querySelector('.action button'));
    list
      .shadowRoot!.querySelector<HTMLButtonElement>('.action button')!
      .click();
    await list.updateComplete;
    return list.shadowRoot!;
  }

  for (const enabled of [true, false])
    it(
      'confirms a native tool ' +
        (enabled ? 'block' : 'unblock') +
        ' before writing',
      async () => {
        native = { ...tool, enabled, config_id: enabled ? null : 'saved' };
        const list = await nativeDetails();
        const toggle = () => list.querySelector<HTMLInputElement>('sl-switch')!;
        expect(toggle().checked).to.equal(!enabled);
        toggle().dispatchEvent(new Event('sl-change'));
        await answerConfirmDialog(false);
        expect(writes).to.be.empty;
        await waitUntil(() => !toggle().disabled);
        toggle().dispatchEvent(new Event('sl-change'));
        await answerConfirmDialog(true);
        await waitUntil(() => writes.length === 1);
        expect(writes[0].path).to.equal(
          '/api/v1/tool-configurations' + (enabled ? '' : '/saved')
        );
        expect(writes[0].body).to.include({ is_enabled: !enabled });
        if (enabled)
          expect(writes[0].body).to.include({
            tool_source: 'agent',
            tool_name: tool.name,
          });
      }
    );

  it('dismisses the native confirmation when its scope goes away', async () => {
    const list = await nativeDetails();
    list.querySelector('sl-switch')!.dispatchEvent(new Event('sl-change'));
    const question = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]');
    await waitUntil(() => !!question());
    session.cache.dispose();
    await waitUntil(() => !question());
    expect(writes).to.be.empty;
  });

  it('hides Block from native tool readers', async () => {
    session.permissions = ['view_tools'];
    const list = await nativeDetails();
    expect(list.querySelector('sl-switch')).to.equal(null);
  });

  it('retires the reviewed shell preset on a veto without hiding policy defaults', async () => {
    const root = await mount('native');
    await waitUntil(() => root.textContent?.includes('1 override') === true);
    const menu = Array.from(root.querySelectorAll('sl-menu-item')).find(
      (item) => item.textContent?.trim() === 'Apply shell preset'
    )!;
    menu.click();
    await waitUntil(() => !!root.querySelector('sl-dialog'));
    button(root, 'Review').click();
    await waitUntil(
      () => root.textContent?.includes('4 agents inherit') === true
    );
    denied = true;
    button(root, 'Apply shell preset').click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('Access changed.');
    expect(root.textContent).not.to.contain('Apply shell preset');
    expect(root.textContent).to.contain('Change default');
    expect(writes.map((r) => r.path)).to.eql(['/native', '/native']);
  });

  it('reviews inherited native settings before applying', async () => {
    const root = await mount('native');
    await waitUntil(() => root.textContent?.includes('1 override') === true);
    button(root, 'Change default').click();
    await waitUntil(() => !!root.querySelector('sl-dialog'));
    button(root, 'Review').click();
    await waitUntil(
      () => root.textContent?.includes('4 agents inherit') === true
    );
    expect(writes).to.have.length(1);
    expect(writes[0].body).not.to.have.property('revision');
    button(root, 'Save default').click();
    await waitUntil(() => writes.length === 2);
    expect(writes[1].body).to.have.property('revision', 'default');
  });
  it('opens the previous workflow URL and preserves unrelated query and hash', async () => {
    history.replaceState(
      null,
      '',
      '/console/tools?edit_workflow=review&keep=1#where'
    );
    const root = await mount('workflows');
    await waitUntil(
      () => !!root.querySelector('approval-workflow-dialog[open]')
    );
    expect(location.search).to.contain('keep=1');
    expect(location.hash).to.equal('#where');
    expect(location.search).not.to.contain('edit_workflow');
    expect(location.pathname).to.equal('/console/inbox/approval-routes');
    // A fast read can consume the query before the host finishes entering.
    const host = root.host as RuleDirectory;
    host.address = location.href;
    await host.updateComplete;
    const dialog = root.querySelector('approval-workflow-dialog[open]');
    expect(dialog).to.exist;
    await waitUntil(() => !!dialog!.shadowRoot!.activeElement);
    expect(writes).to.be.empty;
  });
  for (const outcome of ['confirmed', 'refused', 'lost']) {
    it(
      'never repeats a submitted native rule across renewal · ' + outcome,
      async () => {
        localStorage.setItem('accessToken', memberToken(1, 'operator'));
        const root = await editor();
        button(root, 'Continue').click();
        await waitUntil(() => !!root.querySelector('rule-picker'));
        button(root, 'Review rule').click();
        await waitUntil(() => !!root.querySelector('rule-matches'));
        hold = true;
        button(root, 'Save rule').click();
        await waitUntil(() => writes.some((w) => w.path === '/apply'));
        renewed = outcome;
        renewMember(memberToken(2, 'operator'));
        release();
        await waitUntil(() =>
          outcome === 'lost'
            ? !root.querySelector('rule-matches')
            : !!root.querySelector(
                outcome === 'confirmed'
                  ? 'div[role=status] .line'
                  : '[role=alert]'
              )
        );
        expect(writes.filter((w) => w.path === '/apply')).to.have.length(1);
        expect(writes.filter((w) => w.path === '/verify')).to.have.length(
          outcome === 'confirmed' ? 1 : 0
        );
      }
    );
  }
  it('prevents duplicate confirmation and rereads the reviewed sample', async () => {
    const root = await editor();
    button(root, 'Continue').click();
    await waitUntil(() => !!root.querySelector('rule-picker'));
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('rule-matches'));
    hold = true;
    const save = button(root, 'Save rule');
    save.click();
    save.click();
    await waitUntil(() => writes.some((r) => r.path === '/apply'));
    const sends = writes.filter((r) => r.path === '/apply');
    expect(sends).to.have.length(1);
    expect(sends[0].body).to.include({ revision: 'checked' });
    expect(sends[0].body.samples).to.deep.equal([]);
    release();
    await waitUntil(() => !!root.querySelector('div[role=status] .line'));
    expect(writes[writes.length - 1]?.path).to.equal('/verify');
    expect(writes[writes.length - 1]?.body.sample_id).to.equal(tool.id);
  });
  it('keeps new routes in review until confirmation', async () => {
    const root = await mount('workflows');
    button(root, 'Create route').click();
    await waitUntil(() => !!root.querySelector('approval-workflow-dialog'));
    const form = root.querySelector('approval-workflow-dialog')!.shadowRoot!;
    const name = form.querySelector<HTMLInputElement>(
      '[aria-label="Route name"]'
    )!;
    name.value = 'Review';
    name.dispatchEvent(new CustomEvent('sl-input'));
    await waitUntil(
      () => !button(form, 'Review routing').hasAttribute('disabled')
    );
    button(form, 'Review routing').click();
    await waitUntil(() => !!form.querySelector('.routing-preview'));
    expect(form.textContent).to.contain('Notice preview');
    expect(writes.map((r) => r.path)).to.deep.equal(['/routing']);
    button(form, 'Back').click();
    await waitUntil(() => !form.querySelector('.routing-preview'));
    expect(writes).to.have.length(1);
  });
  it('converts money without floating point rounding', () => {
    expect(minorUnits('19.99')).to.equal(1999);
    expect(minorUnits('0.01')).to.equal(1);
    expect(() => minorUnits('1.234')).to.throw();
    expect(() => minorUnits('1e3')).to.throw();
    expect(boundary(10000).map((s) => s.amount)).to.deep.equal([
      9999, 10000, 10001, 10001, 10001,
    ]);
  });

  const shared = {
    id: 'shared',
    name: 'Same rule',
    tool_name: 'lookup_1',
    source: 'Server',
    action: 'deny',
    is_enabled: true,
    priority: 0,
    copies: 40,
    copies_on: 39,
  };
  async function openShared(row: object): Promise<ShadowRoot> {
    rows = [row];
    sharedRows = 1;
    const node = await fixture<RuleDirectory>(
      html`<rule-directory
        .session=${session}
        .address=${location.href}
      ></rule-directory>`
    );
    const root = node.shadowRoot!;
    await waitUntil(
      () =>
        root
          .querySelector('tool-directory-list')
          ?.shadowRoot?.querySelector('tr.data .name a') &&
        root.querySelector('.count')?.textContent?.includes('row')
    );
    return root;
  }

  it('distinguishes a partial gateway block from an Allow on every copy', async () => {
    const root = await openShared({
      ...shared,
      action: 'allow',
      gateway_block: 'Server Read-only blocks POST requests.',
      gateway_blocked_copies: 1,
    });
    const row = root
      .querySelector('tool-directory-list')!
      .shadowRoot!.querySelector('tr.data')!;
    expect(row.textContent).to.contain('Blocked on 1 of 40');
    expect(row.textContent).to.contain('Read-only');
  });

  it('shows one rule on many tools as one row that opens to its tools', async () => {
    const root = await openShared(shared);
    const list = root.querySelector('tool-directory-list')!.shadowRoot!;
    expect(
      requests.some(
        (r) => r.pathname.endsWith('/index') && r.searchParams.get('grouped')
      )
    ).to.equal(true);
    expect(root.querySelector('.count')?.textContent?.trim()).to.equal(
      '96 of 96 rules in 1 row'
    );
    const row = list.querySelector('tr.data')!;
    expect(row.textContent).to.contain('On for 39 of 40');
    expect(row.textContent).to.contain('40 tools');

    // The name opens the row in place instead of one tool's editor.
    row.querySelector<HTMLElement>('.name a')!.click();
    await waitUntil(() =>
      list
        .querySelector('rule-copies')
        ?.shadowRoot?.querySelector('tool-directory-list')
        ?.shadowRoot?.querySelector('tr.data .name a')
    );
    const all = Array.from(
      list.querySelectorAll<HTMLElement>('.details > section > [href]')
    ).map((a) => [
      a.textContent?.trim(),
      new URL(a.getAttribute('href')!, location.origin).searchParams.get(
        'operation'
      ),
    ]);
    expect(all).to.deep.equal([
      ['Edit all 40', null],
      ['Enable all', 'enable'],
      ['Disable all', 'disable'],
      ['Delete all', 'delete'],
    ]);
    const copies = list
      .querySelector('rule-copies')!
      .shadowRoot!.querySelector('tool-directory-list')!.shadowRoot!;
    const names = Array.from(copies.querySelectorAll('tr.data .name a'));
    expect(names.map((a) => a.textContent?.trim())).to.deep.equal([
      'lookup_1',
      'lookup_2',
    ]);
    copies.querySelectorAll<HTMLElement>('td.action button')[1].click();
    await waitUntil(() => copies.querySelector('.details [href]'));
    const one = Array.from(
      copies.querySelectorAll('.details > section > [href]')
    );
    expect(one.map((a) => a.textContent?.trim())).to.deep.equal([
      'Compare and edit',
      'Enable',
      'Delete',
    ]);
    for (const a of one) {
      expect(a.getAttribute('href')).to.contain('rule=copy-2');
      expect(a.getAttribute('href')).not.to.contain('copies');
    }
  });

  it('reads an open shared rule again when a rule review is applied', async () => {
    const root = await openShared(shared);
    const list = root.querySelector('tool-directory-list')!.shadowRoot!;
    list.querySelector<HTMLElement>('td.action button')!.click();
    const reads = (param: string) =>
      requests.filter(
        (r) => r.pathname.endsWith('/index') && r.searchParams.has(param)
      ).length;
    await waitUntil(() =>
      list
        .querySelector('rule-copies')
        ?.shadowRoot?.querySelector('tool-directory-list')
        ?.shadowRoot?.querySelector('tr.data .name a')
    );
    const [rows, copies] = [reads('grouped'), reads('copies_of')];
    root
      .querySelector('policy-proposals')!
      .dispatchEvent(new CustomEvent('policy-applied'));
    await waitUntil(
      () => reads('grouped') > rows && reads('copies_of') > copies
    );
    expect(list.querySelector('rule-copies')).to.exist;
  });

  it('lists the tools of a shared rule without edit actions for a reader', async () => {
    session = {
      ...session,
      permissions: ['view_tools', 'view_policies'],
    };
    setConsoleSession(session);
    const root = await openShared(shared);
    const list = root.querySelector('tool-directory-list')!.shadowRoot!;
    list.querySelector<HTMLElement>('td.action button')!.click();
    await waitUntil(() => list.querySelector('rule-copies'));
    expect(list.querySelector('.details [href*=copies]')).to.equal(null);
  });
});
