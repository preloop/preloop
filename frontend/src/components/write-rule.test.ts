import { memberToken, renewMember } from '../test-helpers/member-token';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import type { CodePreset } from '../api';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import { resetConfirmDialogForTests } from './confirm-dialog';
import './write-rule';
import { startFill, stopFill } from './agent-fill';
import type { WriteRule } from './write-rule';

const tool = {
  id: 'reports/run_query',
  source: 'mcp',
  source_name: 'Reports',
  name: 'reports_run_query',
  revision: 'one',
  fields: { query: 'string' },
  adapters: [],
  unavailable: false,
};
const presets: CodePreset[] = ['Standard', 'Strict'].map((name, i) => ({
  name,
  tool: tool.name,
  rules: (i
    ? ['!sql.strict_read_only', 'sql.strict_read_only']
    : ['sql.writes', 'sql.read_only']
  ).map((expression, j) => ({
    id: 'sql-' + j,
    expression,
    tool: tool.name,
    action: j ? 'allow' : 'require_approval',
    sentence: name,
    ticked: true,
  })),
  checks: [
    {
      label: 'Call a reporting function',
      tool: tool.name,
      matches: [{ rule: 'prior', action: 'deny' }],
    },
  ],
}));

describe('Write a rule · inspection and account settings', () => {
  let session: ConsoleSession;
  let savedCaller: { kind: string; id: string; label: string } | undefined;
  let mode: string | undefined;
  let failed: boolean;
  let mismatch: boolean;
  let offered: CodePreset[];
  let script = false;
  let ordered: CodePreset['rules'];
  let unavailable: boolean;
  let release: () => void;
  let renewedAccess: boolean;
  let profilePending: Promise<void> | undefined;
  let detailPending: Promise<void> | undefined;
  let refused: boolean;
  /** An older rule that answers every call, unless the draft goes first. */
  let blocked: boolean;
  let decidedBy: string | null | undefined;
  let pending: Promise<void> | undefined;
  let calls: { path: string; method: string; body: Record<string, unknown> }[];
  const changes = () =>
    calls.filter(
      (c) =>
        c.method === 'PUT' ||
        c.path.endsWith('/save') ||
        c.path.endsWith('/apply')
    );
  const defaults = () =>
    calls.filter((c) => c.path.endsWith('/governance-defaults'));
  const suggestions = () =>
    calls.filter((c) => c.path.endsWith('/rule-suggestions'));

  beforeEach(() => {
    session = {
      enabled: true,
      permissions: [
        'manage_tools',
        'view_tools',
        'view_approvals',
        'view_policies',
        'manage_policies',
        'manage_approval_routes',
      ],
      cache: new ConsoleReadCache({
        person: 'viewer',
        effectivePerson: 'viewer',
        account: 'workspace',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
    localStorage.setItem('accessToken', 'test');
    calls = [];
    savedCaller = undefined;
    script = false;
    offered = presets;
    ordered = [];
    unavailable = false;
    failed = mismatch = false;
    renewedAccess = true;
    profilePending = undefined;
    detailPending = undefined;
    refused = blocked = false;
    decidedBy = undefined;
    mode = undefined;
    pending = undefined;
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      const path = new URL(String(url), location.origin).pathname.replace(
        '/api/v1',
        ''
      );
      const body = JSON.parse(String(init?.body || '{}'));
      const method = init?.method || 'GET';
      calls.push({ path, body, method });
      if (path === '/auth/users/me') {
        await profilePending;
        return Response.json({
          id: 'viewer',
          account_id: 'workspace',
          permissions: renewedAccess ? session.permissions : [],
        });
      }
      if (path === '/connected-mcp-clients')
        return Response.json(
          ['first', 'second'].map((client_id) => ({
            client_id,
            client_name: 'Desktop',
            user_id: 'member',
            user_name: 'Member',
          }))
        );
      if (path.endsWith('/members'))
        return Response.json([{ id: 'self', name: 'Me' }]);
      if (path.endsWith('/agents'))
        return Response.json([{ id: 'first', name: 'Runner' }]);
      if (path.endsWith('/apply'))
        return Response.json({
          ids: body.copies ? ['general', 'other'] : ['scoped'],
        });
      if (path.endsWith('/verify'))
        return Response.json({
          results:
            decidedBy === undefined
              ? []
              : [{ outcome: 'blocked', reason: 'Test', rule_id: decidedBy }],
        });
      if (path.endsWith('/review'))
        return Response.json({
          revision: 'reviewed',
          items: [],
          totals: { Matched: body.copies ? 40 : 1 },
          comparison:
            decidedBy === undefined
              ? []
              : [
                  {
                    saved: { outcome: 'blocked', reason: 'Test' },
                    proposed: { outcome: 'blocked', reason: 'Test' },
                  },
                ],
          nextCursor: null,
          sample: tool.name,
          sample_id: tool.id,
          never_applies:
            blocked && body.position !== 0
              ? {
                  rule: { id: 'old', description: 'Old rule', action: 'allow' },
                  tool: tool.name,
                  tool_id: tool.id,
                  tools: 1,
                  of: 1,
                }
              : null,
          silences:
            blocked && body.position === 0
              ? [{ id: 'old', description: 'Old rule', action: 'allow' }]
              : [],
        });
      if (path.endsWith('/directory'))
        return Response.json({
          items: [tool],
          nextCursor: null,
          total: 1,
          matched: 1,
        });
      if (path.endsWith('/detail')) {
        await detailPending;
        return Response.json({
          tool: script
            ? {
                ...tool,
                id: 'reports/execute',
                name: 'reports_execute',
                fields: { code: 'string' },
                inspection_profile: 'cloudflare',
                revision: ordered.length ? 'two' : 'one',
              }
            : ordered.length
              ? { ...tool, revision: 'two' }
              : tool,
          rules: savedCaller
            ? [
                {
                  id: 'scoped',
                  caller: savedCaller,
                  rule_revision: 'original',
                  action: 'deny',
                  condition_expression: 'true',
                  is_enabled: true,
                },
              ]
            : ordered.map((r) => ({
                ...r,
                condition_expression:
                  script && r.expression === 'true' ? null : r.expression,
                is_enabled: true,
              })),
        });
      }
      if (
        unavailable &&
        (path.endsWith('/rule-suggestions') ||
          path.endsWith('/governance-defaults'))
      )
        return Response.json({ detail: 'private failure' }, { status: 403 });
      if (path.endsWith('/rule-suggestions'))
        return Response.json({
          server_id: 'reports',
          code_presets: offered,
          workflow: null,
        });
      if (method === 'PUT' || path.endsWith('/save')) {
        await pending;
        if (refused) return Response.json({}, { status: 401 });
        if (failed)
          return Response.json({ detail: 'private failure' }, { status: 403 });
        if (path.endsWith('/save')) {
          ordered = mismatch ? [...body.rules].reverse() : body.rules;
          return Response.json({
            results: body.rules.map((r: object) => ({
              ...r,
              status: 'created',
            })),
          });
        }
        if (!mismatch) mode = body.justification_mode;
      }
      return Response.json({ defaults: { justification_mode: mode } });
    });
  });

  afterEach(() => {
    resetConfirmDialogForTests();
    sinon.restore();
    sessionStorage.clear();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
  });
  async function mount(query = '', overlay = false): Promise<WriteRule> {
    return fixture<WriteRule>(
      html`<write-rule
        .session=${session}
        .overlay=${overlay}
        .address=${location.origin + '/console/rules/edit' + query}
      ></write-rule>`
    );
  }
  function click(node: WriteRule, text: string): void {
    const btn = Array.from(node.shadowRoot!.querySelectorAll('sl-button')).find(
      (el) => el.textContent?.trim() === text
    );
    expect(btn, text).to.exist;
    btn!.click();
  }
  function choose(node: WriteRule, detail: unknown): void {
    node
      .shadowRoot!.querySelector('rule-picker')!
      .dispatchEvent(new CustomEvent('choose', { detail }));
  }
  function intent(node: WriteRule): ShadowRoot | null | undefined {
    return node.shadowRoot!.querySelector('approval-intent-setting')
      ?.shadowRoot;
  }
  function setMode(node: WriteRule, value: string): void {
    const field = intent(node)!.querySelector('select')!;
    field.value = value;
    field.dispatchEvent(new Event('change'));
  }

  /** Choosing is a draft; the account changes on its own button. */
  async function confirmMode(node: WriteRule, value: string): Promise<void> {
    setMode(node, value);
    const confirm = () =>
      intent(node)!.querySelector<HTMLElement>('sl-button[data-confirm]');
    await waitUntil(confirm);
    confirm()!.click();
  }

  const gap = (node: WriteRule) =>
    node.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid=rule-draft-gap]'
    )!;
  const when = (node: WriteRule) =>
    node.shadowRoot!.querySelector<HTMLElement>(
      '[data-agent-field=condition]'
    )!;
  const chosenWhen = (node: WriteRule) =>
    [...when(node).querySelectorAll('select, input')].map(
      (control) => (control as HTMLInputElement).value
    );

  it('takes the condition an agent drafted, and says when it is gone', async () => {
    const node = await mount('?tool=reports/run_query');
    await waitUntil(() => when(node));
    expect(gap(node).hidden).to.equal(true);
    try {
      startFill(
        'draft.rule.create',
        { tool: 'reports_run_query', condition: 'query contains delete' },
        { tool: tool.id }
      );
      await waitUntil(() => chosenWhen(node)[0] === 'field');
      await waitUntil(() => chosenWhen(node).includes('delete'));
      expect(chosenWhen(node)).to.deep.equal([
        'field',
        'query',
        'contains',
        'delete',
      ]);
      expect(gap(node).hidden).to.equal(true);
      await waitUntil(() =>
        node.shadowRoot!.querySelector('[data-agent-filled=condition]')
      );
      expect(changes()).to.be.empty;
      // Another tool drops the condition: the wider rule is not silent.
      choose(node, { ...tool, id: 'reports/other', name: 'other' });
      await waitUntil(() => !gap(node).hidden);
      expect(chosenWhen(node)[0]).to.equal('all');
      expect(gap(node).textContent!.trim()).to.equal(
        'This draft covers every call to this tool. Not in it: query contains delete.'
      );
      await waitUntil(
        () => !node.shadowRoot!.querySelector('[data-agent-filled=condition]')
      );
    } finally {
      stopFill();
    }
  });

  it('says next to the wider choice what a draft leaves out', async () => {
    const node = await mount('?tool=reports/run_query');
    await waitUntil(() => when(node));
    try {
      startFill(
        'draft.rule.create',
        { tool: 'reports_run_query', not_covered: 'only landline numbers' },
        { tool: tool.id }
      );
      await waitUntil(() => !gap(node).hidden);
      expect(gap(node).textContent!.trim()).to.equal(
        'This draft covers every call to this tool. Not in it: only landline numbers.'
      );
      // A note is no entry: it carries no mark of one.
      expect(
        node.shadowRoot!.querySelector('[data-agent-filled=not_covered]')
      ).to.equal(null);
      const select = when(node).querySelector('select')!;
      select.value = 'field';
      select.dispatchEvent(new Event('change', { bubbles: true }));
      await waitUntil(() =>
        gap(node).textContent!.trim().startsWith('Not in this')
      );
      expect(gap(node).textContent!.trim()).to.equal(
        'Not in this draft: only landline numbers.'
      );
    } finally {
      stopFill();
    }
  });

  it('never adds an amount to a draft that has no condition', async () => {
    const node = await mount('');
    await waitUntil(() => when(node));
    try {
      startFill('draft.rule.create', { not_covered: 'a condition' });
      await waitUntil(() => !gap(node).hidden);
      expect(gap(node).textContent).to.contain('has no tool yet');
      choose(node, {
        ...tool,
        fields: { amount: 'number', currency: 'string' },
      });
      await waitUntil(() => gap(node).textContent!.includes('this tool.'));
      expect(chosenWhen(node)[0]).to.equal('all');
      expect(gap(node).textContent!.trim()).to.equal(
        'This draft covers every call to this tool. To narrow it, choose a condition here.'
      );
    } finally {
      stopFill();
    }
  });

  it('opens the complete policy editor for a single tool and closes it on caller selection', async () => {
    script = true;
    const node = await mount('?source=reports&tool=reports%2Fexecute');
    const dialog = () =>
      node.shadowRoot!.querySelector('policy-generate-dialog');
    await waitUntil(() => !!dialog());
    const author = dialog()!;
    expect(author.scopeServer).to.equal('Reports');
    expect(author.scopeTool).to.equal('reports_execute');
    expect(author.freeFormCode).to.be.true;
    author
      .shadowRoot!.querySelector<HTMLElement>('[data-describe-tool]')!
      .click();
    expect(author.open).to.be.true;
    node.shadowRoot!.querySelector('rule-caller')!.dispatchEvent(
      new CustomEvent('caller-change', {
        detail: { kind: 'member', id: 'user-1', label: 'Member' },
      })
    );
    await node.updateComplete;
    expect(dialog()).to.be.null;
    expect(author.open).to.be.false;
    expect(changes()).to.be.empty;
  });

  it('verifies a saved every-script ask with an empty condition', async () => {
    script = true;
    const name = 'reports_execute';
    offered = [
      {
        name: 'Every call needs approval',
        tool: name,
        checks: [],
        rules: [
          {
            id: 'ask',
            tool: name,
            expression: 'true',
            action: 'require_approval',
            ticked: true,
            sentence: '',
          },
        ],
      },
    ];
    const node = await mount('?source=reports&tool=reports%2Fexecute');
    const panel = () =>
      node.shadowRoot!.querySelector('code-rule-presets')?.shadowRoot;
    await waitUntil(() => !!panel()?.querySelector('summary'));
    panel()!.querySelector('summary')!.click();
    panel()!.querySelector('sl-button')!.click();
    await waitUntil(() => !!panel()?.querySelector('[role=status]'));
    expect(ordered).to.deep.equal(offered[0].rules);
  });

  it('uses the original executor for previews and confirms all saved decisions in order', async () => {
    script = true;
    session.permissions = [...(session.permissions ?? []), 'manage_account'];
    const name = 'reports_execute';
    offered = [
      {
        name: 'Deny deletes, approve other writes',
        tool: name,
        checks: [],
        rules: [
          'code.requests.exists(r, r.method == "DELETE")',
          'code.writes',
          'code.read_only',
        ].map((expression, i) => ({
          id: 'code-' + i,
          tool: name,
          expression,
          action: i === 0 ? 'deny' : i === 1 ? 'require_approval' : 'allow',
          sentence: 'Example',
          ticked: true,
        })),
      },
    ];
    const node = await mount('?source=reports&tool=reports%2Fexecute');
    const panel = () =>
      node.shadowRoot!.querySelector('code-rule-presets')?.shadowRoot;
    await waitUntil(() => !!panel()?.querySelector('summary'));
    const preview = node.shadowRoot!.querySelector(
      'code-protection-preview'
    ) as any;
    expect(preview.toolId).to.equal('reports/execute');
    expect(preview.profile).to.equal('cloudflare');
    expect(panel()!.querySelector('summary')!.textContent).to.contain(
      'Script inspection'
    );
    expect(changes()).to.be.empty;
    panel()!.querySelector('summary')!.click();
    panel()!.querySelector('sl-button')!.click();
    await waitUntil(() => !!panel()?.querySelector('[role=status]'));
    expect(ordered).to.deep.equal(offered[0].rules);
    expect(
      node.shadowRoot!.querySelector('code-protection-preview')
    ).not.to.equal(preview);
  });

  it('changes nothing for the account until the change is confirmed', async () => {
    const node = await mount('?source=reports&tool=reports_run_query');
    await waitUntil(() => intent(node)?.querySelector('select'));
    const stored = mode;
    const before = intent(node)!.querySelector('select')!.value as string;
    const other = before === 'required' ? 'off' : 'required';
    const confirm = () => intent(node)!.querySelector<HTMLElement>('.confirm');
    setMode(node, other);
    await waitUntil(confirm);
    expect(confirm()!.textContent!.replace(/\s+/g, ' ')).to.include(
      'for every rule in this account?'
    );
    expect(mode).to.equal(stored);
    const keep = [
      ...confirm()!.querySelectorAll<HTMLElement>('sl-button'),
    ].find((button) => !button.hasAttribute('data-confirm'))!;
    keep.click();
    await waitUntil(() => !confirm());
    expect(intent(node)!.querySelector('select')!.value).to.equal(before);
    expect(mode).to.equal(stored);
    await confirmMode(node, other);
    await waitUntil(() => mode === other);
  });

  it('retries failed reads without writing or inventing a default', async () => {
    unavailable = true;
    const node = await mount('?source=reports&tool=reports_run_query');
    const panel = () =>
      node.shadowRoot!.querySelector('code-rule-presets')?.shadowRoot;
    await waitUntil(
      () =>
        !!panel()?.querySelector('[role=alert]') &&
        !!intent(node)?.querySelector('sl-button')
    );
    expect(intent(node)?.querySelector('select')).not.to.exist;
    expect(panel()?.textContent).not.to.include('private failure');
    unavailable = false;
    panel()!.querySelector('sl-button')!.click();
    intent(node)!.querySelector('sl-button')!.click();
    await waitUntil(
      () =>
        !!panel()?.querySelector('summary') &&
        !!intent(node)?.querySelector('select')
    );
    expect(changes()).to.be.empty;
  });

  it('checks a reversed readback again without resubmitting the preset', async () => {
    const node = await mount('?source=reports&tool=reports_run_query');
    const panel = () =>
      node.shadowRoot!.querySelector('code-rule-presets')?.shadowRoot;
    await waitUntil(() => !!panel()?.querySelector('summary'));
    mismatch = true;
    panel()!.querySelector('summary')!.click();
    panel()!.querySelector('sl-button')!.click();
    await waitUntil(() => !!panel()?.querySelector('[role=alert]'));
    expect(
      panel()?.querySelector('section sl-button')?.hasAttribute('disabled')
    ).to.equal(true);
    ordered.reverse();
    panel()!.querySelectorAll('sl-button')[2].click();
    await waitUntil(() => !!panel()?.querySelector('[role=status]'));
    expect(changes().map((c) => c.body)).to.deep.equal([
      { rules: presets[0].rules },
    ]);
    expect(calls.filter((c) => c.path.endsWith('/detail'))).to.have.length(3);
  });

  it('ignores a late native detail while renewal is still being checked', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer', 'workspace'));
    let finish!: () => void;
    detailPending = new Promise((resolve) => (finish = resolve));
    const node = await mount('?source=reports&tool=reports_run_query');
    const details = () => calls.filter((c) => c.path.endsWith('/detail'));
    await waitUntil(() => details().length === 1);
    profilePending = new Promise((resolve) => (release = resolve));
    renewMember(memberToken(2, 'viewer', 'workspace'));
    await waitUntil(() => calls.some((c) => c.path === '/auth/users/me'));
    finish();
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(!!node.shadowRoot!.querySelector('rule-picker')).to.equal(false);
    release();
    await waitUntil(() => !!node.shadowRoot!.querySelector('rule-picker'));
    expect(details()).to.have.length(2);
    expect(changes()).to.be.empty;
  });

  it('waits for renewed authority before adding an inspection preset', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer', 'workspace'));
    const node = await mount('?source=reports&tool=reports_run_query');
    const panel = () =>
      node.shadowRoot!.querySelector('code-rule-presets')?.shadowRoot;
    await waitUntil(() => !!panel()?.querySelector('summary'));
    panel()!.querySelector('summary')!.click();
    renewedAccess = false;
    profilePending = new Promise((resolve) => (release = resolve));
    renewMember(memberToken(2, 'viewer', 'workspace'));
    panel()!.querySelector('sl-button')!.click();
    await waitUntil(() => calls.some((c) => c.path === '/auth/users/me'));
    release();
    await waitUntil(() => !panel());
    expect(changes()).to.be.empty;
  });

  it('never retries a refused inspection preset after renewal', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer', 'workspace'));
    const node = await mount('?source=reports&tool=reports_run_query');
    const panel = () =>
      node.shadowRoot!.querySelector('code-rule-presets')?.shadowRoot;
    await waitUntil(() => !!panel()?.querySelector('summary'));
    panel()!.querySelector('summary')!.click();
    refused = true;
    pending = new Promise((resolve) => (release = resolve));
    panel()!.querySelector('sl-button')!.click();
    await waitUntil(() => changes().length === 1);
    renewMember(memberToken(2, 'viewer', 'workspace'));
    release();
    await waitUntil(() => !!panel()?.querySelector('[role=alert]'));
    expect(changes()).to.have.length(1);
    expect(changes()[0].path).to.equal(
      '/mcp-servers/reports/rule-suggestions/save'
    );
  });

  for (const loss of [false, true]) {
    it(
      'checks a renewed native rule before keeping the focused draft · loss ' +
        loss,
      async () => {
        localStorage.setItem(
          'accessToken',
          memberToken(1, 'viewer', 'workspace')
        );
        const node = await mount('', true);
        choose(node, tool);
        await node.updateComplete;
        click(node, 'Continue');
        await node.updateComplete;
        const root = node.shadowRoot!;
        const name =
          root.querySelector<HTMLInputElement>('input[placeholder]')!;
        name.value = 'Review records';
        name.dispatchEvent(new Event('input'));
        name.focus();
        name.setSelectionRange(2, 6);
        renewedAccess = !loss;
        renewMember(memberToken(2, 'viewer', 'workspace'));
        node.session = {
          ...session,
          permissions: [...session.permissions!].reverse(),
        };
        await node.updateComplete;
        await waitUntil(() => calls.some((c) => c.path === '/auth/users/me'));
        await node.updateComplete;
        if (loss) {
          await waitUntil(() => !root.querySelector('input[placeholder]'));
          expect(root.textContent).not.to.include('Review records');
        } else {
          expect(root.activeElement === name).to.equal(true);
          expect([
            name.value,
            name.selectionStart,
            name.selectionEnd,
          ]).to.deep.equal(['Review records', 2, 6]);
        }
        expect(changes()).to.be.empty;
      }
    );
  }

  it('uses the selected route, keeps the draft on Back and separates browsing from Add', async () => {
    const node = await mount('', true);
    choose(node, tool);
    const root = node.shadowRoot!;
    const panel = () => root.querySelector('code-rule-presets')?.shadowRoot;
    await waitUntil(() => !!panel()?.querySelector('summary'));
    expect(suggestions()[0].path).to.equal(
      '/mcp-servers/reports/rule-suggestions'
    );
    expect(suggestions()[0].body.code_tool).to.equal(tool.name);
    expect(panel()!.textContent?.replace(/\s+/g, ' ')).to.include(
      'Earlier rules'
    );
    expect(panel()!.textContent).to.include('known-pure');
    expect(panel()!.textContent).to.include('Blocked');
    expect(panel()!.textContent).to.include('No default route');
    panel()!.querySelector('summary')!.click();
    click(node, 'Continue');
    await node.updateComplete;
    const name = root.querySelector<HTMLInputElement>('input[placeholder]')!;
    name.value = 'Review records';
    name.dispatchEvent(new Event('input'));
    node.session = { ...session };
    await node.updateComplete;
    expect(name.value).to.equal('Review records');
    click(node, 'Back');
    await node.updateComplete;
    await waitUntil(() => !!panel()?.querySelector('summary'));
    expect(changes()).to.be.empty;
    panel()!.querySelector('summary')!.click();
    failed = true;
    panel()!.querySelectorAll('sl-button')[1].click();
    await waitUntil(() => !!panel()?.querySelector('[role=alert]'));
    expect(panel()!.textContent).not.to.include('private failure');
    failed = false;
    panel()!.querySelectorAll('sl-button')[1].click();
    await waitUntil(() => !!panel()?.querySelector('[role=status]'));
    expect(changes().map((c) => c.body)).to.deep.equal([
      { rules: presets[1].rules },
      { rules: presets[1].rules },
    ]);
    click(node, 'Continue');
    await node.updateComplete;
    expect(
      root.querySelector<HTMLInputElement>('input[placeholder]')?.value
    ).to.equal('Review records');
  });

  it('accepts a pinned route but drops presets for a class, another tool or an unavailable route', async () => {
    const node = await mount('?source=reports&tool=reports_run_query');
    const root = node.shadowRoot!;
    await waitUntil(
      () =>
        !!root
          .querySelector('code-rule-presets')
          ?.shadowRoot?.querySelector('summary')
    );
    const pattern = root.querySelector<HTMLInputElement>(
      'input[placeholder="*_refund"]'
    )!;
    pattern.value = '*_query';
    pattern.dispatchEvent(new Event('input'));
    await node.updateComplete;
    expect(root.querySelector('code-rule-presets')).to.equal(null);
    choose(node, { ...tool, unavailable: true });
    await node.updateComplete;
    expect(suggestions()).to.have.length(1);
    choose(node, { ...tool, id: 'other/run_query' });
    await waitUntil(() => suggestions().length === 2);
    expect(
      root
        .querySelector('code-rule-presets')
        ?.shadowRoot?.querySelector('sl-button')
    ).not.to.exist;
    expect(changes()).to.be.empty;
  });

  for (const lost of ['manage_tools', 'manage_policies', 'view_approvals'])
    it(
      'does not install a displayed inspection preset after losing ' + lost,
      async () => {
        const node = await mount('?source=reports&tool=reports_run_query');
        const panel = () =>
          node.shadowRoot!.querySelector('code-rule-presets')?.shadowRoot;
        await waitUntil(() => !!panel()?.querySelector('summary'));
        panel()!.querySelector('summary')!.click();
        session.permissions = session.permissions!.filter((p) => p !== lost);
        panel()!.querySelector('sl-button')!.click();
        await new Promise((resolve) => requestAnimationFrame(resolve));
        expect(changes()).to.be.empty;
      }
    );

  for (const behavior of ['every_call', 'attended_only']) {
    it('sends ' + behavior + ' with the approval rule', async () => {
      const node = await mount();
      await waitUntil(() => !!node.shadowRoot?.querySelector('rule-caller'));
      choose(node, tool);
      const select = node.shadowRoot!.querySelector<HTMLSelectElement>(
        'label > select:has(option[value="every_call"])'
      )!;
      select.value = behavior;
      select.dispatchEvent(new Event('change'));
      await node.updateComplete;
      expect(node['data'].approval_behavior).to.equal(behavior);
    });
  }

  it('links to existing caller rules when opened from a tool', async () => {
    savedCaller = { kind: 'member', id: 'one', label: 'Me' };
    const node = await mount('?source=reports&tool=reports_run_query');
    await waitUntil(
      () => !!node.shadowRoot?.querySelector('[aria-label="Caller rules"]')
    );
    const list = node.shadowRoot!.querySelector('[aria-label="Caller rules"]')!;
    expect(list.textContent).to.contain('Only Me');
    const links = list.querySelectorAll('a');
    expect(links[0].href).to.contain('rule=scoped');
    expect(links[1].href).to.contain('operation=delete');
  });

  for (const kind of ['member', 'client', 'agent']) {
    for (const remove of [false, true]) {
      it(`reviews and applies the saved ${kind} scope (delete ${remove})`, async () => {
        session.permissions!.push('manage_own_agents', 'view_agents');
        savedCaller = { kind, id: 'one', label: 'Selected caller' };
        const node = await mount(
          '?rule=scoped' + (remove ? '&operation=delete' : '')
        );
        await waitUntil(() => !!node.shadowRoot!.querySelector('rule-matches'));
        expect(node.shadowRoot!.textContent).to.include('Only Selected caller');
        expect(node.shadowRoot!.querySelector('rule-caller')).to.equal(null);
        click(node, remove ? 'Delete rule' : 'Save rule');
        if (remove) {
          const confirm = () =>
            document
              .querySelector('confirm-dialog')
              ?.shadowRoot?.querySelector<HTMLElement>(
                '[data-testid=confirm-dialog-confirm]'
              );
          await waitUntil(() => !!confirm());
          confirm()!.click();
        }
        await waitUntil(() => changes().length > 0);
        expect(changes()[0].body).to.include({
          rule_id: 'scoped',
          rule_revision: 'original',
          [kind + '_id']: 'one',
          remove,
        });
        if (remove)
          await waitUntil(() =>
            node.shadowRoot!.textContent!.includes('Rule deleted.')
          );
      });
    }
  }

  it('offers personal delivery for a member Ask without workflow management', async () => {
    session.permissions = session.permissions!.filter(
      (p) => p !== 'manage_approval_routes'
    );
    const node = await mount();
    const root = node.shadowRoot!;
    await waitUntil(() => !!root.querySelector('rule-caller'));
    choose(node, tool);
    const field = root.querySelector('rule-caller')!.shadowRoot!;
    const set = (select: HTMLSelectElement, value: string): void => {
      select.value = value;
      select.dispatchEvent(new Event('change'));
    };
    const destination = () =>
      root.querySelector<HTMLSelectElement>(
        'select:has(option[value="member"])'
      );
    expect(destination()).to.be.null;
    set(field.querySelector('select')!, 'member');
    await waitUntil(() => !!field.querySelector('option[value="self"]'));
    set(field.querySelectorAll('select')[1], 'self');
    await node.updateComplete;
    set(
      root.querySelector<HTMLSelectElement>(
        'label > select:has(option[value="deny"])'
      )!,
      'require_approval'
    );
    await node.updateComplete;
    set(destination()!, 'member');
    await node.updateComplete;
    expect(root.querySelector('rule-picker[kind="workflows"]')).to.be.null;
    click(node, 'Review rule');
    await waitUntil(() => !!root.querySelector('rule-matches'));
    const body = calls.find((c) => c.path.endsWith('/review'))!.body;
    expect(body).to.include({
      action: 'require_approval',
      member_id: 'self',
      member_decides: true,
    });
    expect(body).not.to.have.property('workflow_id');
    expect(root.textContent).to.contain('Decided by you');
  });

  it('reviews a specific registration and clears both identifiers on All callers', async () => {
    session.permissions!.push('manage_own_agents', 'view_agents');
    const node = await mount();
    await waitUntil(() => !!node.shadowRoot?.querySelector('rule-caller'));
    choose(node, tool);
    const field = node.shadowRoot!.querySelector('rule-caller')!.shadowRoot!;
    const set = (select: HTMLSelectElement, value: string): void => {
      select.value = value;
      select.dispatchEvent(new Event('change'));
    };
    const scope = field.querySelector('select')!;
    for (const kind of ['agent', 'client', 'member', 'all']) {
      set(scope, kind);
      await node.updateComplete;
      if (kind !== 'all') {
        const id =
          kind === 'agent'
            ? 'first'
            : kind === 'member'
              ? 'self'
              : 'member:second';
        await waitUntil(
          () => !!field.querySelector('option[value="' + id + '"]')
        );
        set(field.querySelectorAll('select')[1], id);
      }
      await node.updateComplete;
      const decision = node.shadowRoot!.querySelector<HTMLSelectElement>(
        'label > select:has(option[value="deny"])'
      )!;
      set(decision, 'allow');
      expect(decision.value).to.equal('allow');
      const count = calls.length;
      await node.updateComplete;
      click(node, 'Review rule');
      await waitUntil(() =>
        calls.slice(count).some((c) => c.path.endsWith('/review'))
      );
      const body = calls
        .slice(count)
        .find((c) => c.path.endsWith('/review'))!.body;
      expect(body.action).to.equal('allow');
      expect(body.client_id).to.equal(
        kind === 'client' ? 'member:second' : undefined
      );
      expect(body.agent_id).to.equal(kind === 'agent' ? 'first' : undefined);
      expect(body.agent_only).to.equal(kind === 'agent');
      expect(body.member_only).to.equal(kind === 'member');
      expect(body.member_id).to.equal(kind === 'member' ? 'self' : undefined);
      await waitUntil(() => !!node.shadowRoot!.querySelector('rule-matches'));
      if (kind !== 'all')
        expect(node.shadowRoot!.textContent).to.contain(
          'general Deny still wins'
        );
      if (kind === 'client')
        expect(node.shadowRoot!.textContent).to.contain(
          'Only Desktop · Member · second'
        );
    }
  });

  it('omits unsupported tools and never broadens agent scope', async () => {
    session.permissions!.push('manage_own_agents');
    offered = [];
    const node = await mount(
      '?source=reports&tool=reports_run_query&agent_id=agent'
    );
    await waitUntil(() => !!node.shadowRoot!.querySelector('rule-picker'));
    expect(suggestions()).to.be.empty;
    const other = await mount('?source=reports&tool=reports_run_query');
    await waitUntil(() => !!suggestions().length);
    expect(
      other
        .shadowRoot!.querySelector('code-rule-presets')
        ?.shadowRoot?.querySelector('summary')
    ).not.to.exist;
    expect(changes()).to.be.empty;
  });

  it('keeps workflow management separate from rule and inspection authority', async () => {
    session.permissions = [
      'manage_tools',
      'view_tools',
      'manage_approval_routes',
      'view_approvals',
    ];
    const node = await mount('?source=reports&tool=reports_run_query');
    expect(node.shadowRoot!.textContent).to.contain('cannot save');
    expect(defaults()).to.be.empty;
    expect(intent(node)?.querySelector('select')).not.to.exist;
    session.permissions.push('view_policies');
    mode = 'optional';
    const viewer = await mount('?source=reports&tool=reports_run_query');
    expect(viewer.shadowRoot!.textContent).to.contain('cannot save');
    expect(viewer.shadowRoot!.querySelector('code-rule-presets')).not.to.exist;
    expect(viewer.shadowRoot!.querySelector('rule-picker')).not.to.exist;
    expect(changes()).to.be.empty;
    expect(suggestions()).to.be.empty;
  });

  it('starts Off, checks the response and sends only the account choice on a hold', async () => {
    const node = await mount('', true);
    choose(node, tool);
    click(node, 'Continue');
    await waitUntil(() => !!intent(node)?.querySelector('select'));
    const select = intent(node)!.querySelector('select')!;
    expect(select.value).to.equal('off');
    expect(select.closest('label')!.textContent).to.include(
      'until you confirm'
    );
    setMode(node, 'required');
    await node.updateComplete;
    expect(changes(), 'choosing alone saves nothing').to.be.empty;
    expect(changes()).to.be.empty;
    mismatch = true;
    await confirmMode(node, 'required');
    await waitUntil(() => !!intent(node)?.textContent?.includes('Could not'));
    expect(select.value).to.equal('off');
    mismatch = false;
    await confirmMode(node, 'optional');
    await waitUntil(
      () => !!intent(node)?.textContent?.includes('default saved')
    );
    expect(changes().map((c) => c.body)).to.deep.equal([
      { justification_mode: 'required' },
      { justification_mode: 'optional' },
    ]);
    const decision = node.shadowRoot!.querySelector('select')!;
    decision.value = 'deny';
    decision.dispatchEvent(new Event('change'));
    await node.updateComplete;
    expect(intent(node)).not.to.exist;
    click(node, 'Back');
    await node.updateComplete;
    click(node, 'Cancel');
    expect(changes()).to.have.length(2);
    expect(mode).to.equal('optional');
  });

  it('blocks competing changes while saving and drops late confirmations on a profile change', async () => {
    const node = await mount('?source=reports&tool=reports_run_query');
    await waitUntil(() => !!intent(node)?.querySelector('select'));
    pending = new Promise((resolve) => {
      release = resolve;
    });
    await confirmMode(node, 'required');
    setMode(node, 'optional');
    await waitUntil(() => !!intent(node)?.querySelector('select')?.disabled);
    expect(changes()).to.have.length(1);
    session.cache.dispose();
    release();
    await node.updateComplete;
    expect(node.shadowRoot!.querySelector('approval-intent-setting')).to.equal(
      null
    );
    expect(node.shadowRoot!.textContent).not.to.include('saved');
  });

  for (const [operation, sent] of [
    ['', { keep_enabled: true, remove: false }],
    ['enable', { keep_enabled: false, is_enabled: true, remove: false }],
    ['disable', { keep_enabled: false, is_enabled: false, remove: false }],
    ['delete', { remove: true }],
  ] as const)
    it(`changes a shared rule on all of its tools (${operation || 'edit'})`, async () => {
      ordered = [
        {
          id: 'general',
          description: 'Same rule',
          rule_revision: 'one',
          action: 'deny',
          expression: 'true',
        } as unknown as (typeof ordered)[number],
      ];
      const node = await mount(
        '?rule=general&copies=1' + (operation && '&operation=' + operation)
      );
      const label =
        operation === 'delete' ? 'Delete 40 rules' : 'Save 40 rules';
      await waitUntil(() =>
        Array.from(node.shadowRoot!.querySelectorAll('sl-button')).some(
          (b) => b.textContent?.trim() === label
        )
      );
      expect(node.shadowRoot!.textContent).to.contain(
        '40 tools with this rule'
      );
      click(node, label);
      if (operation === 'delete') await answerConfirmDialog(true);
      await waitUntil(() => calls.some((c) => c.path.endsWith('/apply')));
      const { body } = calls.find((c) => c.path.endsWith('/apply'))!;
      expect(body).to.include({ rule_id: 'general', copies: true, ...sent });
      // One tool's place and form revision say nothing about the others.
      expect(body).not.to.have.property('position');
      expect(body).not.to.have.property('original_revision');
      if (operation === 'delete')
        await waitUntil(() =>
          node.shadowRoot!.textContent?.includes('2 rules deleted.')
        );
    });

  describe('behind a rule that answers every call', () => {
    const words = (node: WriteRule) =>
      node.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    const reviewed = async () => {
      const old = {
        id: 'old',
        description: 'Old rule',
        rule_revision: 'one',
        action: 'allow',
        expression: 'true',
      } as unknown as (typeof ordered)[number];
      ordered = [
        old,
        {
          id: 'scoped',
          description: 'New rule',
          rule_revision: 'one',
          action: 'deny',
          expression: 'true',
        } as unknown as (typeof ordered)[number],
      ];
      const node = await mount('?rule=scoped');
      await waitUntil(() => words(node).includes('Save rule'));
      return node;
    };

    it('says the rule will never apply, and never calls it verified', async () => {
      blocked = true;
      decidedBy = 'old';
      const node = await reviewed();
      const warning = node.shadowRoot!.querySelector('[data-never-applies]')!;
      expect(warning.textContent).to.contain('This rule will never apply.');
      expect(warning.textContent).to.contain(
        '“Old rule” answers its calls first.'
      );
      expect(
        warning.querySelector('[data-edit-existing]')!.getAttribute('href')
      ).to.equal('/console/rules/edit?rule=old');
      click(node, 'Save rule');
      await waitUntil(() => words(node).includes('Rule saved.'));
      await waitUntil(() => !(node as unknown as { saving: boolean }).saving);
      expect(words(node)).to.contain('This rule will never apply.');
      expect(words(node)).not.to.contain('verified');
    });

    it('puts the rule first on request, and says what that silences', async () => {
      blocked = true;
      const node = await reviewed();
      node.shadowRoot!.querySelector<HTMLElement>('[data-put-first]')!.click();
      await waitUntil(() =>
        node.shadowRoot!.querySelector('[data-rule-silences]')
      );
      expect(node.shadowRoot!.querySelector('[data-never-applies]')).to.equal(
        null
      );
      expect(words(node)).to.contain('Old rule will never apply.');
      expect(
        calls.filter((c) => c.path.endsWith('/review')).pop()!.body
      ).to.include({ position: 0 });
      expect(changes()).to.be.empty;
    });

    for (const [decided, text] of [
      ['other', 'Another rule decided the test call'],
      [null, 'It did not decide the test call'],
      ['scoped', 'Rule saved and verified.'],
    ] as const)
      it('says verified only when this rule decided · ' + decided, async () => {
        session.permissions!.push('view_audit_logs');
        decidedBy = decided;
        const node = await reviewed();
        click(node, 'Save rule');
        await waitUntil(() => words(node).includes(text));
        await waitUntil(() => !(node as unknown as { saving: boolean }).saving);
        expect(words(node)).to.contain(text);
        if (decided === 'scoped')
          expect(
            node.shadowRoot!.querySelector(
              'a[href^="/console/audit?tool_name="]'
            )
          ).to.exist;
        expect(words(node).includes('verified')).to.equal(decided === 'scoped');
      });
  });
});
