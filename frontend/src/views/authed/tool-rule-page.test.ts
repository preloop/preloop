import { memberToken, renewMember } from '../../test-helpers/member-token';
import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  startTestSession,
  endTestSession,
} from '../../test-helpers/console-session';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { invalidateApiCaches, signOut } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { Router, type RouterLocation } from '../../router';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './tool-rule-page';
import type { ToolRulePage } from './tool-rule-page';

const tool = {
  name: 'issue_refund',
  source: 'mcp',
  source_id: 'payments',
  source_name: 'Payments',
  schema: {
    properties: {
      amount: { type: 'integer', description: 'Amount in USD cents' },
    },
  },
  is_enabled: true,
  approval_workflow_id: null,
  config_id: 'configured',
  access_rules: [
    {
      id: 'review',
      condition_type: 'simple',
      action: 'require_approval',
      priority: 0,
      is_enabled: true,
      condition_expression: 'args.amount > 5000',
    },
  ],
};
function enter(element: ToolRulePage, query: string): void {
  element.onAfterEnter({
    searchParams: new URLSearchParams(query),
  } as RouterLocation);
}
describe('Shared rule page', () => {
  let fetch: sinon.SinonStub;
  let approval: Record<string, unknown>;
  let overrides: Record<string, unknown>;
  let go: sinon.SinonStub;
  beforeEach(() => {
    invalidateApiCaches();
    overrides = {};
    go = sinon.stub(Router, 'go').returns(false);
    localStorage.setItem('accessToken', 'test');
    approval = {
      id: 'call',
      tool_name: tool.name,
      tool_configuration_id: tool.config_id,
      rule_context: { source: 'tool_access_rule', rule_id: 'review' },
      tool_args: {
        amount: 0,
        label: 'a"b',
        memo: 'x'.repeat(3000),
        invoice: { region: 'east' },
        _preloop_tool_origin: 'native',
        _permission_prompt_fingerprint: 'removed',
      },
    };
    fetch = sinon.stub(window, 'fetch').callsFake(respond);
  });
  async function respond(input: RequestInfo | URL): Promise<Response> {
    const path = new URL(String(input), location.origin).pathname.replace(
      '/api/v1/',
      ''
    );
    const data: Record<string, unknown> = {
      'auth/users/me': {
        id: 'viewer',
        account_id: 'account',
        permissions: [
          'manage_tools',
          'view_tools',
          'manage_policies',
          'view_policies',
          'view_approvals',
        ],
      },
      features: { features: { policy_simulation: true } },
      tools: [
        tool,
        {
          ...tool,
          name: 'other',
          source_id: 'other',
          config_id: 'second',
          schema: { properties: { other: { type: 'string' } } },
        },
      ],
      'mcp-servers': [{ id: 'payments' }, { id: 'other' }],
      'approval-routes': [{ id: 'finance', name: 'Finance', is_default: true }],
      'account/governance-defaults': { defaults: {}, mcp_default: 'deny' },
      'approval-requests/call': approval,
      'policies/evaluate': {
        decision: 'allow',
        matched_rule: 'draft-1',
        checked_rules: [{ id: 'draft-1', matched: true }],
      },
    };
    const payload = overrides[path] ?? data[path] ?? [];
    return payload instanceof Response
      ? payload.clone()
      : new Response(JSON.stringify(payload));
  }
  afterEach(() => {
    resetConsolePreferencesForTest();
    resetConfirmDialogForTests();
    fetch.restore();
    go.restore();
    localStorage.clear();
    sessionStorage.clear();
    invalidateApiCaches();
  });
  for (const missing of ['feature', 'permission']) {
    it(
      'keeps the ladder without replay when missing the simulation ' + missing,
      async () => {
        if (missing === 'feature') overrides.features = { features: {} };
        else
          overrides['auth/users/me'] = {
            id: 'viewer',
            account_id: 'account',
            permissions: ['manage_tools', 'manage_policies', 'view_approvals'],
          };
        const page = await mount('from_approval=call&step=check');
        const root = page.shadowRoot!;
        expect(root.querySelector('tool-rule-ladder')).to.exist;
        expect(root.querySelector('policy-simulator, rule-call-preview')).to.be
          .null;
        expect(root.textContent).to.contain('Simulation is unavailable');
        expect(
          fetch
            .getCalls()
            .some((c) => String(c.args[0]).includes('policies/evaluate'))
        ).to.be.false;
      }
    );
  }
  it('explains the limits of unattended detection', async () => {
    const page = await mount(url + '&step=decision');
    const root = page.shadowRoot!;
    const select = root.querySelector<HTMLSelectElement>(
      'select:has(option[value=attended_only])'
    )!;
    select.value = 'attended_only';
    select.dispatchEvent(new Event('change'));
    await page.updateComplete;
    expect(root.textContent)
      .to.include('Preloop flows and executions')
      .and.include('explicit unattended signal')
      .and.include('scheduled tasks in external MCP clients');
  });
  it('shows the account intent setting only on approval decisions', async () => {
    const page = await mount(url + '&step=decision');
    page
      .shadowRoot!.querySelector<HTMLElement>('button.require_approval')!
      .click();
    await page.updateComplete;
    expect(page.shadowRoot!.querySelector('approval-intent-setting')).to.exist;
    page.shadowRoot!.querySelector<HTMLElement>('button.allow')!.click();
    await page.updateComplete;
    expect(page.shadowRoot!.querySelector('approval-intent-setting')).to.be
      .null;
  });
  it('carries inspected code and the ordered request outline into the call editor', async () => {
    approval.tool_args = { source: 'runOperation()' };
    approval.rule_context = {
      source: 'tool_access_rule',
      rule_id: 'review',
      code_inspection: {
        language: 'typescript',
        argument: 'source',
        complete: true,
        requests: [
          { method: 'POST', path: '/first' },
          { method: 'PUT', path: '/second' },
        ],
      },
    };
    const page = await mount('from_approval=call&step=when');
    const root = page.shadowRoot!;
    await waitUntil(() => !!root.querySelector('approval-code'));
    expect(
      root.querySelector('approval-code')!.shadowRoot!.textContent
    ).to.include('TypeScript');
    expect(root.textContent).to.match(/POST \/first[\s\S]*PUT \/second/);
  });
  for (const status of ['expired', 'cancelled']) {
    it(`opens a Classic rule draft from a stored ${status} call`, async () => {
      setNewConsoleForTest(false);
      approval.status = status;
      const page = await mount('from_approval=call&step=when');
      await waitUntil(
        () => !!page.shadowRoot!.querySelector('.argument input')
      );
    });
  }
  it('starts Classic approval drafts with all call arguments unchecked', async () => {
    setNewConsoleForTest(false);
    approval.tool_args = {
      amount: 0,
      revision: '0123456789abcdef',
      reference: 'sample-reference',
    };
    const page = await mount('from_approval=call&select_arguments=none');
    const root = page.shadowRoot!;
    await waitUntil(
      () => root.querySelectorAll('.argument input').length === 3
    );
    const fields = [
      ...root.querySelectorAll<HTMLInputElement>('.argument input'),
    ];
    expect(fields.every((field) => !field.checked)).to.be.true;
    fields[0].click();
    await page.updateComplete;
    expect(fields[0].checked).to.be.true;
    expect(fields.slice(1).every((field) => !field.checked)).to.be.true;
  });
  it('pins an approval before its deciding rule and keeps JSON intact when dropping one argument', async () => {
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    const root = page.shadowRoot!;
    enter(page, 'from_approval=call');
    await waitUntil(
      () => root.querySelector('h2')?.textContent === 'What happens?'
    );
    const preview = root.querySelector('rule-call-preview') as HTMLElement & {
      beforeId: string;
      draft: { condition_expression: string };
    };
    expect(preview.beforeId).to.equal('review');
    expect(preview.draft.condition_expression)
      .to.include('args["amount"] == 0')
      .and.include('{"region":"east"}')
      .and.not.include('x'.repeat(3000))
      .and.not.include('_preloop')
      .and.not.include('fingerprint');
    enter(page, 'from_approval=call&step=when');
    await waitUntil(() => !!root.querySelector('.argument input'));
    root.querySelector<HTMLInputElement>('.argument input')!.click();
    await page.updateComplete;
    enter(page, 'from_approval=call&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    expect(root.querySelector('details pre')!.textContent).not.to.include(
      'amount'
    );
    expect(root.querySelector('details pre')!.textContent).to.include(
      JSON.stringify('a"b')
    );
  });
  it('refuses to resolve a native approval to a same-name server tool', async () => {
    approval.rule_context = { source: 'agent_permission_hook' };
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, 'from_approval=call');
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes('unavailable')
    );
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
  });
  it('restores the later decision and the edited condition on reload', async () => {
    const query = 'draft=one&source=payments&tool=issue_refund&rule=review';
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, query + '&step=decision');
    await waitUntil(() => !!page.shadowRoot!.querySelector('button.deny'));
    page.shadowRoot!.querySelector<HTMLButtonElement>('button.deny')!.click();
    page.remove();
    const restored = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(restored, query + '&step=when');
    await waitUntil(() => !!restored.shadowRoot!.querySelector('nav'));
    expect(restored.shadowRoot!.querySelector('nav')!.textContent).to.include(
      'Deny'
    );
    expect(
      restored.shadowRoot!.querySelector<HTMLInputElement>(
        '[aria-label="Value 1"]'
      )!.value
    ).to.equal('5000');
  });
  async function mount(query: string): Promise<ToolRulePage> {
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, query);
    await waitUntil(() => !!page.shadowRoot!.querySelector('fieldset'));
    return page;
  }
  const url = 'draft=one&source=payments&tool=issue_refund';
  for (const modern of [false, true]) {
    for (const allowed of [false, true]) {
      it(`gates workflow creation and management (new frame ${modern}, allowed ${allowed})`, async () => {
        setNewConsoleForTest(modern);
        overrides['auth/users/me'] = {
          id: 'member',
          account_id: 'account',
          permissions: [
            'manage_tools',
            'view_tools',
            'manage_policies',
            'view_approvals',
            ...(allowed ? ['manage_approval_routes'] : []),
          ],
        };
        const page = await mount(url + '&rule=review&step=decision');
        const root = page.shadowRoot!;
        expect(root.textContent).to.contain('Who decides?');
        expect(root.textContent!.includes('Create route')).to.equal(allowed);
        const link = root.querySelector('a[href*="approval-routes"]');
        if (!allowed) {
          expect(link).to.be.null;
          return;
        }
        expect(link?.getAttribute('href')).to.equal(
          '/console/inbox/approval-routes?edit_workflow=finance'
        );
      });
    }
  }
  function click(page: ToolRulePage, label: string): void {
    const button = [...page.shadowRoot!.querySelectorAll('button')].find(
      (el) => el.textContent!.trim() === label
    );
    expect(button, label).to.exist;
    button!.click();
  }
  function input(
    element: HTMLTextAreaElement | HTMLInputElement,
    value: string
  ): void {
    element.value = value;
    element.dispatchEvent(new Event('input'));
  }
  async function saved(path: string): Promise<Record<string, unknown>> {
    await waitUntil(() => go.called);
    const request = fetch
      .getCalls()
      .find(
        (call) => String(call.args[0]).endsWith(path) && call.args[1]?.body
      );
    return JSON.parse(request!.args[1].body);
  }
  function reader(extra: string[] = [], person_id?: string): void {
    overrides.features = { features: { rbac: true } };
    overrides['auth/users/me'] = {
      id: 'reader',
      account_id: 'account',
      person_id,
      permissions: [
        'view_tools',
        'view_policies',
        'view_mcp_servers',
        ...extra,
      ],
    };
    overrides['policies/proposals'] = new Response(
      JSON.stringify({ id: 'proposal-one', status: 'pending' }),
      { status: 201 }
    );
  }
  function writes(): string[] {
    return fetch
      .getCalls()
      .filter((c) => (c.args[1]?.method || 'GET') !== 'GET')
      .map((c) => String(c.args[0]).split('/api/v1/').pop()!);
  }
  async function settled(page: ToolRulePage): Promise<void> {
    await waitUntil(
      () =>
        go.called ||
        !!page.shadowRoot!.querySelector('.editor > [role=alert]') ||
        page.shadowRoot!.textContent!.includes('proposal-one') ||
        !page.shadowRoot!.querySelector('fieldset')
    );
  }
  function proposalBody(): {
    rule: { description?: string };
    operations: { tool: string }[];
    scoped_rule: Record<string, unknown>;
    member_rule: Record<string, unknown>;
    expected_targets: { rule: { id: string } }[];
  } {
    const post = fetch
      .getCalls()
      .find((call) => String(call.args[0]).endsWith('/policies/proposals'));
    return JSON.parse(post!.args[1].body);
  }

  for (const enabled of [false, true]) {
    it(`keeps an advanced rule through a 401 profile renewal (new frame ${enabled})`, async () => {
      localStorage.setItem('accessToken', memberToken(1, 'viewer'));
      localStorage.setItem('refreshToken', 'initial');
      const cache = startTestSession(enabled, 'viewer');
      try {
        const page = await mount(url + '&editor=advanced&step=check');
        const me = fetch.withArgs('/api/v1/auth/users/me');
        me.onCall(me.callCount).resolves(Response.json({}, { status: 401 }));
        const renew = fetch
          .withArgs('/api/v1/auth/refresh')
          .callsFake(async () =>
            Response.json({
              access_token: memberToken(2, 'viewer'),
              refresh_token: 'next',
            })
          );
        click(page, 'Save rule');
        await settled(page);
        expect(renew.calledOnce).to.be.true;
        expect(cache.disposed).to.be.false;
        expect(writes()).to.deep.equal([
          'auth/refresh',
          'tool-configurations/configured/access-rules',
        ]);
      } finally {
        endTestSession();
      }
    });
  }

  it('retains the focused rule draft across membership renewal', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer'));
    const page = await mount(url + '&step=check');
    const root = page.shadowRoot!;
    const field = root.querySelector('textarea')!;
    input(field, 'Review this action');
    field.focus();
    field.setSelectionRange(2, 6);
    renewMember(memberToken(2, 'viewer'));
    await page.updateComplete;
    expect(root.querySelector('textarea') === field).to.be.true;
    expect(root.activeElement === field).to.be.true;
    expect([field.selectionStart, field.selectionEnd]).to.deep.equal([2, 6]);
    click(page, 'Save rule');
    await settled(page);
    expect(writes()).to.deep.equal([
      'tool-configurations/configured/access-rules',
    ]);
    expect(await saved('/access-rules')).to.include({
      description: 'Review this action',
    });
  });

  it('keeps the draft when the session ends, without its secrets', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const page = await mount(url + '&step=check');
    const secret = 'sk-' + 'example1'.repeat(3);
    input(
      page.shadowRoot!.querySelector('textarea')!,
      'Ask first. Bearer ' + secret
    );
    await page.updateComplete;
    const stored = () =>
      Object.keys(sessionStorage)
        .filter((key) => key.startsWith('preloop.rule.v3:'))
        .map((key) => sessionStorage.getItem(key)!);
    await waitUntil(() => stored().some((raw) => raw.includes('Ask first.')));
    expect(stored().join()).not.to.contain(secret);

    const prevent = sinon.stub().returns('stay');
    const leaving = {
      pathname: '/login',
      searchParams: new URLSearchParams(),
    } as unknown as Parameters<ToolRulePage['onBeforeLeave']>[0];
    const commands = { prevent } as unknown as Parameters<
      ToolRulePage['onBeforeLeave']
    >[1];
    void signOut({
      destination: '/login',
      rememberLocation: true,
      serverSignOut: false,
      navigate: () => undefined,
    });
    await page.onBeforeLeave(leaving, commands);
    expect(prevent.called, 'nothing to ask: the draft is kept').to.equal(false);
    page.remove();
    expect(stored().join()).to.contain('Ask first.');

    // Somebody else signs in on this tab.
    localStorage.setItem('accessToken', memberToken(1, 'somebody-else'));
    invalidateApiCaches();
    expect(stored()).to.deep.equal([]);
  });

  it('does not store what a secret argument is compared with', async () => {
    const page = await mount(url + '&step=check');
    const draft = (page as any).draft;
    (page as any).patch({
      mode: 'conditions',
      description: 'Kept words',
      rows: [
        { field: 'password', operator: '==', value: 'hunter2', type: 'string' },
      ],
      expression: 'args.password == "hunter2"',
      matches: { password: { operator: 'contains', text: 'hunter2' } },
    });
    expect((page as any).draft).not.to.equal(draft);
    const stored = () => Object.values(sessionStorage).join();
    await waitUntil(() => stored().includes('Kept words'));
    expect(stored()).to.contain('password');
    expect(stored()).not.to.contain('hunter2');

    page.remove();
    const again = await mount(url + '&step=check');
    await waitUntil(() =>
      again.shadowRoot!.textContent!.includes('Passwords and keys are never')
    );
    expect((again as any).draft.rows[0].value).to.equal('');
    (again as any).patch({ mode: 'expression' });
    await again.updateComplete;
    expect(again.shadowRoot!.textContent).to.contain('Enter the value again');
  });

  it('finishes verification once after membership renewal during the profile read', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer'));
    const page = await mount(url + '&step=check');
    const me = fetch.withArgs('/api/v1/auth/users/me');
    me.onCall(me.callCount).callsFake(async (path) => {
      renewMember(memberToken(2, 'viewer'));
      return respond(path);
    });
    click(page, 'Save rule');
    click(page, 'Save rule');
    await settled(page);
    expect(writes()).to.deep.equal([
      'tool-configurations/configured/access-rules',
    ]);
    expect(me.callCount).to.be.at.least(3);
    expect(go.calledOnce).to.be.true;
  });

  it('ignores a late initial profile after renewal', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer'));
    let finish!: (response: Response) => void;
    const me = fetch.withArgs('/api/v1/auth/users/me');
    me.onFirstCall().returns(
      new Promise<Response>((resolve) => (finish = resolve))
    );
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, url + '&step=check');
    await waitUntil(() => me.called);
    renewMember(memberToken(2, 'viewer'));
    await waitUntil(() => !!page.shadowRoot!.querySelector('textarea'));
    finish(Response.json({ permissions: [] }));
    await page.updateComplete;
    click(page, 'Save rule');
    await settled(page);
    expect(go.calledOnce).to.be.true;
    expect(writes()).to.have.length(1);
  });

  it('settles a submitted rule once when the response crosses renewal', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer'));
    const page = await mount(url + '&step=check');
    const save = fetch.withArgs(
      '/api/v1/tool-configurations/configured/access-rules'
    );
    save.callsFake(async () => {
      renewMember(memberToken(2, 'viewer'));
      return Response.json({});
    });
    click(page, 'Save rule');
    await settled(page);
    expect(go.calledOnce).to.be.true;
    expect(save.callCount).to.equal(1);
  });

  for (const [label, next] of [
    ['account', memberToken(2, 'viewer', 'different')],
    ['subject', memberToken(2, 'different')],
    ['malformed token', 'unreadable'],
    ['missing subject', memberToken(2, '')],
    ['logout', ''],
  ]) {
    it('does not trust a refresh label after a changed ' + label, async () => {
      localStorage.setItem('accessToken', memberToken(1, 'viewer'));
      const page = await mount(url + '&step=check');
      const save =
        page.shadowRoot!.querySelector<HTMLButtonElement>('footer .primary')!;
      if (next) localStorage.setItem('accessToken', next);
      else localStorage.removeItem('accessToken');
      window.dispatchEvent(
        new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
      );
      await page.updateComplete;
      save.click();
      expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
      expect(writes()).to.be.empty;
    });
  }

  it('waits for renewed rule authority even if the previous check succeeds', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer'));
    const page = await mount(url + '&step=check');
    const me = fetch.withArgs('/api/v1/auth/users/me');
    me.onCall(me.callCount).callsFake(async (path) => {
      const previous = await respond(path);
      overrides['auth/users/me'] = {
        id: 'viewer',
        account_id: 'account',
        permissions: ['manage_tools'],
      };
      renewMember(memberToken(2, 'viewer'));
      return previous;
    });
    click(page, 'Save rule');
    await settled(page);
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
    expect(writes()).to.be.empty;
  });

  it('retires the rule on a new access revision while renewal is pending', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'viewer'));
    const publish = (accessRevision: string): void =>
      setConsoleSession({
        enabled: false,
        permissions: [
          'manage_tools',
          'view_tools',
          'manage_policies',
          'view_policies',
        ],
        cache: new ConsoleReadCache({
          account: 'account',
          person: 'viewer',
          effectivePerson: 'viewer',
          scope: 'test',
          accessRevision,
        }),
      });
    publish('initial');
    try {
      const page = await mount(url + '&step=check');
      let finish!: (response: Response) => void;
      const me = fetch.withArgs('/api/v1/auth/users/me');
      me.onCall(me.callCount).returns(
        new Promise<Response>((resolve) => (finish = resolve))
      );
      renewMember(memberToken(2, 'viewer'));
      await waitUntil(() => me.callCount === 2);
      click(page, 'Save rule');
      publish('changed');
      finish(await respond('/api/v1/auth/users/me'));
      await settled(page);
      expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
      expect(writes()).to.be.empty;
      expect(go.called).to.be.false;
    } finally {
      setConsoleSession(null);
    }
  });

  it('keeps all controls out until a current profile resolves and denies an empty grant set', async () => {
    reader();
    let release!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => (release = resolve));
    fetch.callsFake((input: RequestInfo | URL) =>
      String(input).endsWith('/auth/users/me') ? pending : respond(input)
    );
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, url + '&step=check');
    await page.updateComplete;
    expect(page.shadowRoot!.querySelector('button')).to.be.null;
    release(
      Response.json({ id: 'viewer', account_id: 'account', permissions: [] })
    );
    await waitUntil(() => page.shadowRoot!.textContent!.includes('permission'));
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
    expect(writes()).to.deep.equal([]);
  });

  it('retires old controls and ignores a late confirmation after a session change', async () => {
    reader(['view_approvals']);
    const page = await mount(url + '&rule=review&step=check');
    const old =
      page.shadowRoot!.querySelector<HTMLButtonElement>('footer .primary')!;
    click(page, 'Propose removal');
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid=confirm-dialog-confirm]'
        );
    await waitUntil(() => !!confirm());
    window.dispatchEvent(new CustomEvent('auth-change'));
    await page.updateComplete;
    confirm()!.click();
    old.click();
    await page.updateComplete;
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
    expect(writes()).to.deep.equal([]);
  });

  for (const modern of [false, true]) {
    it(`selects filtered tools for one proposal (new frame ${modern})`, async () => {
      startTestSession(modern);
      try {
        reader(['view_approvals']);
        overrides.tools = ['list_records', 'edit_record', 'edit_label'].map(
          (name) => ({
            ...tool,
            name,
            config_id: null,
            access_rules: [],
          })
        );
        const route = 'draft=batch&intent=propose';
        const page = await mount(route + '&step=scope');
        const root = page.shadowRoot!;
        input(
          root.querySelector<HTMLInputElement>('input[type=search]')!,
          'edit'
        );
        await page.updateComplete;
        click(page, 'Select all 2 matches');
        await page.updateComplete;
        expect(root.textContent).to.contain('2 selected');
        enter(page, route + '&step=decision');
        await waitUntil(() => !!root.querySelector('button.deny'));
        click(page, 'Deny');
        enter(page, route + '&step=check');
        await waitUntil(() => !!root.querySelector('.summary'));
        click(page, 'Propose 2 rules');
        await settled(page);
        expect(writes()).to.deep.equal(['policies/proposals']);
        expect(
          proposalBody()
            .operations.map((op) => op.tool)
            .sort()
        ).to.deep.equal(['edit_label', 'edit_record']);
        expect(proposalBody().expected_targets).to.have.length(2);
      } finally {
        endTestSession();
      }
    });
  }

  it('identifies the affected tool in a validation response', async () => {
    reader(['view_approvals']);
    overrides['policies/proposals'] = Response.json(
      {
        detail: [
          {
            loc: ['body', 'ToolEdits', 'operations', 0, 'rule'],
            msg: 'Check the condition.',
          },
        ],
      },
      { status: 422 }
    );
    const page = await mount(url + '&step=check');
    click(page, 'Propose change');
    await settled(page);
    expect(page.shadowRoot!.querySelector('[role=alert]')!.textContent)
      .to.include('Rule 1')
      .and.include('issue_refund')
      .and.include('Check the condition.');
  });

  it('sends one request and rejects an unexpected proposal status', async () => {
    reader(['view_approvals']);
    overrides['policies/proposals'] = new Response(
      JSON.stringify({ id: 'unexpected', status: 'applied' }),
      { status: 201 }
    );
    const page = await mount(url + '&step=check');
    const submit =
      page.shadowRoot!.querySelector<HTMLButtonElement>('footer .primary')!;
    submit.click();
    submit.click();
    await settled(page);
    expect(page.shadowRoot!.textContent).to.contain('Could not confirm');
    expect(go.called).to.be.false;
    expect(writes()).to.deep.equal(['policies/proposals']);
  });

  it('never sends a configuration save if a direct writer loses policy access', async () => {
    overrides.tools = [{ ...tool, config_id: null, access_rules: [] }];
    const page = await mount(url + '&step=check');
    reader(['manage_tools', 'view_approvals']);
    click(page, 'Save rule');
    await settled(page);
    expect(writes()).to.deep.equal([]);
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
  });

  const textRule = {
    id: 'review-response',
    target: 'model.response',
    conditions: [
      { action: 'deny', expression: 'true', condition_type: 'simple' },
    ],
  };
  it('allows model-only proposals with no tool or approval reads', async () => {
    reader();
    overrides['auth/users/me'] = {
      id: 'reader',
      account_id: 'account',
      permissions: ['view_policies'],
    };
    overrides['policies/model-io-rules'] = { rules: [textRule] };
    const page = await mount('model=review-response&step=check');
    input(page.shadowRoot!.querySelector('textarea')!, 'Review this response');
    click(page, 'Propose change');
    await settled(page);
    expect(writes()).to.deep.equal(['policies/proposals']);
    expect(proposalBody()).to.deep.include({
      op: 'replace',
      model_id: textRule.id,
      expected_rule: textRule,
    });
    expect(proposalBody().rule.description).to.equal('Review this response');
    expect(
      fetch
        .getCalls()
        .some(
          (c) =>
            /\/(tools|approval-routes|mcp-servers|proposals)$/.test(
              c.args[0]
            ) && !c.args[1]?.method
        )
    ).to.be.false;
    expect(page.shadowRoot!.textContent).to.contain('Pending review');
    expect(page.shadowRoot!.querySelector('button')).to.be.null;
  });
  it('refuses a stale model even when the ID is unchanged', async () => {
    reader();
    overrides['policies/model-io-rules'] = { rules: [textRule] };
    const page = await mount('model=review-response&step=check');
    overrides['policies/model-io-rules'] = {
      rules: [{ ...textRule, enabled: false }],
    };
    click(page, 'Propose change');
    await settled(page);
    expect(writes()).to.deep.equal([]);
    expect(page.shadowRoot!.textContent).to.contain('changed');
  });
  it('preserves direct model editing for a rule manager without tool management', async () => {
    reader(['manage_policies']);
    overrides['policies/model-io-rules'] = { rules: [textRule] };
    const page = await mount('model=review-response&step=check');
    click(page, 'Save rule');
    expect(await saved('/model-io-rules/review-response')).to.include({
      id: textRule.id,
    });
    enter(page, url);
    await waitUntil(() => page['ready'] && !page['model']);
    expect(page['proposing']).to.be.true;
    expect(page.shadowRoot!.textContent).to.contain('proposal');
    expect(writes()).to.deep.equal(['policies/model-io-rules/review-response']);
  });
  it('keeps duplicate names on different servers separate and binds the removal to its exact position', async () => {
    reader();
    const earlier = { ...tool.access_rules[0], id: 'earlier', action: 'deny' };
    const target = { ...tool.access_rules[0], priority: 2 };
    overrides.tools = [
      { ...tool, access_rules: [earlier, target] },
      {
        ...tool,
        source_name: 'Other',
        source_id: 'other',
        config_id: 'second',
        access_rules: [],
      },
    ];
    const page = await mount(url + '&rule=review&step=check');
    click(page, 'Propose removal');
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid=confirm-dialog-confirm]'
        );
    await waitUntil(() => !!confirm());
    confirm()!.click();
    await settled(page);
    expect(writes()).to.deep.equal(['policies/proposals']);
    expect(proposalBody().operations).to.deep.equal([
      { op: 'remove', server: 'Payments', tool: tool.name, index: 1 },
    ]);
    expect(proposalBody().expected_targets).to.deep.equal([
      { server_id: 'payments', config_id: 'configured', rule: target },
    ]);
  });

  it('does not reuse generated evidence after an unsuccessful recheck', async () => {
    reader(['view_approvals']);
    const target = { server: tool.source_name, tool: tool.name };
    overrides['policies/generate'] = {
      yaml: 'tools: []',
      warnings: [],
      tool_matches: [
        { ...target, action: 'allow', write_warning: 'Write verb “refund”' },
      ],
      changes: [
        {
          ...target,
          rules: [{ new: true, action: 'allow', expression: 'true' }],
        },
      ],
    };
    const page = await mount(url);
    const root = page.shadowRoot!;
    click(page, 'Describe in words');
    await page.updateComplete;
    input(root.querySelector('textarea')!, 'Allow all refunds');
    await page.updateComplete;
    click(page, 'Draft and check');
    await waitUntil(() => !!root.querySelector('details pre'));
    overrides['policies/generate'] = {
      yaml: 'tools: []',
      warnings: [],
      changes: [],
      already: ['No changes'],
    };
    click(page, 'Draft and check');
    await waitUntil(() => root.textContent!.includes('No changes'));
    enter(page, url + '&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    expect(root.querySelector('.tool-matches')).to.be.null;
    click(page, 'Propose change');
    expect(writes()).to.deep.equal(['policies/generate', 'policies/generate']);
  });
  it('retires the review on a server conflict without falling through to a direct write', async () => {
    reader(['view_approvals', 'manage_tools']);
    overrides['policies/proposals'] = new Response(
      JSON.stringify({ detail: 'Rule changed.' }),
      { status: 409 }
    );
    const page = await mount(url + '&rule=review&step=check');
    click(page, 'Propose change');
    await settled(page);
    expect(page.shadowRoot!.textContent).to.contain('Rule changed.');
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
    expect(writes()).to.deep.equal(['policies/proposals']);
  });
  it('keeps inspection, account and workflow writes out of a tool manager proposal', async () => {
    reader(['manage_tools', 'manage_approval_routes', 'view_approvals']);
    overrides.tools = [{ ...tool, free_form_code: true }];
    const page = await mount(url);
    const root = page.shadowRoot!;
    expect(!!root.querySelector('code-rule-presets')).to.be.false;
    expect(root.querySelector('policy-generate-dialog')).to.be.null;
    expect(root.textContent).not.to.contain('inspection preset');
    enter(page, url + '&step=decision');
    await waitUntil(() => !!root.querySelector('button.allow'));
    expect(root.querySelector('approval-intent-setting')).to.be.null;
    expect(root.textContent).not.to.include('Create route');
    expect(writes()).to.deep.equal([]);
  });
  for (const drift of [
    'reorder',
    'remove',
    'replace',
    'duplicate',
    'hint',
    'switch',
    'workflow',
  ]) {
    it('refuses a stale proposal on ' + drift, async () => {
      reader(['view_approvals']);
      const first = {
        ...tool.access_rules[0],
        approval_workflow_id: 'finance',
      };
      const second = { ...first, priority: 1, id: 'second', action: 'deny' };
      overrides.tools = [{ ...tool, access_rules: [first, second] }];
      const page = await mount(url + '&rule=review&step=check');
      if (drift === 'switch') {
        overrides['auth/users/me'] = {
          ...(overrides['auth/users/me'] as object),
          id: 'other',
        };
      } else if (drift === 'hint') {
        overrides.tools = [
          { ...tool, access_rules: [first, second], destructive_hint: true },
        ];
      } else if (drift === 'workflow') {
        overrides['approval-routes'] = [{ id: 'another', name: 'Finance' }];
      } else {
        const rules =
          drift === 'reorder'
            ? [
                { ...second, priority: 0 },
                { ...first, priority: 1 },
              ]
            : drift === 'remove'
              ? [second]
              : drift === 'duplicate'
                ? [first, first]
                : [{ ...first, condition_expression: 'false' }, second];
        overrides.tools = [{ ...tool, access_rules: rules }];
      }
      click(page, 'Propose change');
      await settled(page);
      expect(writes()).to.deep.equal([]);
      expect(go.called).to.be.false;
    });
  }
  for (const enabled of [false, true]) {
    it(`retires a proposal after scope disposal (new frame ${enabled})`, async () => {
      const cache = startTestSession(enabled);
      try {
        reader(['view_approvals']);
        const page = await mount(url + '&editor=advanced&step=check');
        const submit =
          page.shadowRoot!.querySelector<HTMLButtonElement>('footer .primary')!;
        expect(submit.textContent).to.contain('Propose change');
        cache.dispose();
        submit.click();
        await settled(page);
        expect(writes()).to.deep.equal([]);
        expect(page.shadowRoot!.textContent).not.to.contain('proposal-one');
      } finally {
        endTestSession();
      }
    });
  }

  it('retires the advanced proposal when the same host opens the native editor', async () => {
    startTestSession(true);
    try {
      reader(['view_approvals']);
      const page = await mount(url + '&editor=advanced&step=check');
      const submit =
        page.shadowRoot!.querySelector<HTMLButtonElement>('footer .primary')!;
      expect(submit.textContent).to.contain('Propose change');
      enter(page, url);
      submit.click();
      await page.updateComplete;
      expect(page.shadowRoot!.querySelector('write-rule')).to.exist;
      expect(page['ready']).to.be.false;
      expect(writes()).to.deep.equal([]);
    } finally {
      endTestSession();
    }
  });

  for (const mismatch of ['account', 'person']) {
    it(`keeps a different ${mismatch} out of a shared editor on first load`, async () => {
      startTestSession(
        true,
        'reader',
        mismatch === 'account' ? 'other' : 'account'
      );
      try {
        reader(['view_approvals'], mismatch === 'person' ? 'other' : undefined);
        const page = await fixture<ToolRulePage>(
          html`<tool-rule-page></tool-rule-page>`
        );
        enter(page, url + '&editor=advanced&step=check');
        await waitUntil(() =>
          page.shadowRoot!.textContent!.includes('session changed')
        );
        expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
        expect(
          fetch.getCalls().some((c) => String(c.args[0]).endsWith('/tools'))
        ).to.be.false;
      } finally {
        endTestSession();
      }
    });
  }

  it('rejects a renewed write instead of replaying the old edit as another user', async () => {
    reader(['view_approvals']);
    const page = await mount(url + '&step=check');

    fetch.callsFake(async (input: RequestInfo | URL) => {
      if (String(input).endsWith('/policies/proposals')) {
        localStorage.setItem('accessToken', 'changed');
        return new Response('{}', { status: 401 });
      }
      return respond(input);
    });
    click(page, 'Propose change');
    await settled(page);
    expect(writes()).to.deep.equal(['policies/proposals']);
    expect(go.called).to.be.false;
  });
  it('never restores a proposal as an authorized direct edit', async () => {
    reader(['view_approvals']);
    const page = await mount(url + '&step=decision');
    click(page, 'Deny');
    await page.updateComplete;
    page.remove();
    overrides['auth/users/me'] = {
      id: 'reader',
      account_id: 'account',
      permissions: [
        'manage_tools',
        'manage_policies',
        'view_tools',
        'view_policies',
        'view_approvals',
      ],
    };
    invalidateApiCaches();
    const direct = await mount(url + '&step=check');
    expect(
      direct.shadowRoot!.querySelector('.summary')!.textContent
    ).not.to.include('Deny');
    expect(writes()).to.deep.equal([]);
  });
  it('keeps model proposals available if tool reads fail', async () => {
    reader();
    overrides.tools = new Response('{}', { status: 503 });
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, 'draft=model');
    const root = page.shadowRoot!;
    await waitUntil(() => !root.textContent!.includes('Opening rule'));
    expect(root.querySelector('fieldset')).to.exist;
    expect(root.textContent).to.contain('Model requests');
    expect(root.textContent).to.contain('unavailable');
    overrides['policies/model-io-rules'] = { rules: [] };
    enter(page, 'draft=model&step=decision');
    await waitUntil(() => !!root.querySelector('button.deny'));
    click(page, 'Deny');
    enter(page, 'draft=model&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    input(root.querySelector<HTMLInputElement>('fieldset input')!, 'new-model');
    click(page, 'Propose change');
    await settled(page);
    expect(writes()).to.deep.equal(['policies/proposals']);
    expect(proposalBody()).to.include({ op: 'add', model_id: 'new-model' });
  });
  it('does not silently replace a missing destination or alter other model conditions', async () => {
    reader(['view_approvals']);
    const rule = {
      id: 'check-text',
      target: 'model.response',
      approval_workflow: 'Original',
      conditions: [
        { action: 'require_approval', expression: 'true' },
        { action: 'require_approval', expression: 'false' },
      ],
    };
    overrides['policies/model-io-rules'] = { rules: [rule] };
    const page = await mount('model=check-text&step=decision');
    const select = page.shadowRoot!.querySelector('select')!;
    expect(select.value).to.equal('');
    select.value = 'finance';
    select.dispatchEvent(new Event('change'));
    enter(page, 'model=check-text&step=check');
    await waitUntil(() => !!page.shadowRoot!.querySelector('.summary'));
    click(page, 'Propose change');
    await waitUntil(() => go.called);
    expect(writes()).to.deep.equal([]);
    expect(page.shadowRoot!.textContent).to.contain('route');
  });

  for (const enabled of [false, true]) {
    for (const change of ['login', 'scope', 'tool', 'unchanged']) {
      it(`ties generated coverage to the embedded review (${change}, new frame: ${enabled})`, async () => {
        const cache = startTestSession(enabled);
        try {
          const page = await fixture<ToolRulePage>(
            html`<tool-rule-page></tool-rule-page>`
          );
          const target = {
            ...tool,
            source: 'mcp' as const,
            description: '',
            has_approval_condition: false,
            access_rules: [],
          };
          page.openScoped(target, [], undefined, true);
          await page.updateComplete;
          input(page.shadowRoot!.querySelector('textarea')!, 'Block refunds');
          let release!: (response: Response) => void;
          fetch
            .withArgs('/api/v1/policies/generate')
            .returns(new Promise<Response>((resolve) => (release = resolve)));
          const pending = page['propose']();
          await waitUntil(() => writes().length === 1);
          if (change === 'login')
            localStorage.setItem('accessToken', 'other-session');
          if (change === 'scope') cache.dispose();
          if (change === 'tool')
            page.openScoped({ ...target, name: 'other' }, [], undefined, true);
          const match = {
            server: tool.source_name,
            tool: tool.name,
            action: 'deny',
          };
          release(
            Response.json({
              yaml: 'tools: []',
              warnings: [],
              tool_matches: [match],
              changes: [
                {
                  ...match,
                  rules: [{ new: true, expression: 'true', action: 'deny' }],
                },
              ],
            })
          );
          await pending;
          await page.updateComplete;
          expect(
            !!page.shadowRoot!.querySelector('.tool-matches, details pre')
          ).to.equal(change === 'unchanged');
          expect(page['ready']).to.equal(
            change === 'tool' || change === 'unchanged'
          );
          expect(writes()).to.eql(['policies/generate']);
        } finally {
          endTestSession();
        }
      });
    }
  }

  it('identifies a missing generated workflow and keeps the risk for a revised Allow', async () => {
    reader(['view_approvals']);
    const target = { tool: tool.name, server: tool.source_name };
    const action = 'require_approval';
    overrides['policies/generate'] = {
      yaml: 'tools: []',
      warnings: [],
      tool_matches: [
        { server: target.server, tool: 'list_cases', action: 'unmatched' },
        { ...target, action: 'deny', conditional: true },
        { ...target, action, allow_warning: 'Write verb “refund”' },
      ],
      changes: [
        {
          ...target,
          rules: [
            {
              new: true,
              expression: 'true',
              action,
              approval_workflow: 'Original',
            },
          ],
        },
      ],
    };
    const page = await mount(url);
    const root = page.shadowRoot!;
    click(page, 'Describe in words');
    await page.updateComplete;
    input(root.querySelector('textarea')!, 'Review every refund');
    await page.updateComplete;
    click(page, 'Draft and check');
    await waitUntil(() => !!root.querySelector('details pre'));
    const coverage = root.querySelector('.tool-matches')!;
    expect(coverage.textContent).to.include('No matching rule');
    expect(coverage.textContent).to.include(
      'Block / Require approval (conditional)'
    );
    enter(page, url + '&step=decision');
    await waitUntil(() => !!root.querySelector('button.allow'));
    expect(root.querySelector('select')!.value).to.equal('');
    expect(root.textContent).to.contain('Original');
    expect(root.textContent).not.to.contain('revised rule');
    click(page, 'Check rule');
    expect(go.called).to.be.false;
    click(page, 'Allow');
    await page.updateComplete;
    expect(
      root.querySelector('.tool-matches [role=alert]')!.textContent
    ).to.contain('refund');
    expect(writes()).to.deep.equal(['policies/generate']);
  });
  for (const [problem, mismatch] of [
    ['another server', { server: 'Other' }],
    ['another tool', { tool: 'other' }],
    ['another action', { action: 'allow' }],
    ['a second change', null],
  ] as const) {
    it(`refuses a generated rule with ${problem}`, async () => {
      const target = { tool: tool.name, server: tool.source_name };
      const rule = { new: true, expression: 'true', action: 'deny' };
      const change = { ...target, rules: [rule] };
      overrides['policies/generate'] = {
        yaml: 'tools: []',
        warnings: [],
        changes: mismatch ? [change] : [change, { ...change, tool: 'other' }],
        tool_matches: [
          { ...target, action: 'deny', ...mismatch },
          { ...target, tool: 'other', action: 'deny' },
        ],
      };
      const page = await mount(url);
      const root = page.shadowRoot!;
      click(page, 'Describe in words');
      await page.updateComplete;
      input(root.querySelector('textarea')!, 'Block every refund');
      await page.updateComplete;
      click(page, 'Draft and check');
      await waitUntil(() => root.textContent!.includes('Describe a single'));
      expect(root.querySelector('details pre')).to.be.null;
      expect(writes()).to.deep.equal(['policies/generate']);
    });
  }
  it('checks a revised generated Allow against the effective tool before the button', async () => {
    reader(['view_approvals']);
    overrides.tools = [{ ...tool, read_only_hint: false }];
    const target = { tool: tool.name, server: tool.source_name };
    overrides['policies/generate'] = {
      yaml: 'tools: []',
      warnings: [],
      tool_matches: [{ ...target, action: 'require_approval' }],
      changes: [
        {
          ...target,
          rules: [
            {
              new: true,
              expression: 'true',
              action: 'require_approval',
              approval_workflow: 'Finance',
            },
          ],
        },
      ],
    };
    const page = await mount(url);
    const root = page.shadowRoot!;
    click(page, 'Describe in words');
    await page.updateComplete;
    input(root.querySelector('textarea')!, 'Review every refund');
    await page.updateComplete;
    click(page, 'Draft and check');
    await waitUntil(() => !!root.querySelector('details pre'));
    enter(page, url + '&step=decision');
    await waitUntil(() => !!root.querySelector('button.allow'));
    click(page, 'Allow');
    enter(page, url + '&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    const alert = root.querySelector('.tool-matches [role=alert]');
    expect(alert).to.exist;
    expect(
      alert!.compareDocumentPosition(root.querySelector('footer .primary')!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).to.be.greaterThan(0);
    expect(root.textContent).to.include('original');
    root.querySelector<HTMLInputElement>('input[type=checkbox]')!.click();
    await page.updateComplete;
    expect(root.querySelector('.tool-matches')).to.be.null;
    root.querySelector<HTMLInputElement>('input[type=checkbox]')!.click();
    await page.updateComplete;
    click(page, 'Propose change');
    await settled(page);
    expect(writes()).to.deep.equal(['policies/generate', 'policies/proposals']);
    expect(root.textContent).to.include('proposal-one');
    expect(proposalBody().operations).to.deep.include({
      op: 'add',
      server: 'Payments',
      tool: tool.name,
      rule: {
        action: 'allow',
        expression: 'true',
        condition_type: 'simple',
        enabled: true,
        description: null,
        approval_workflow: null,
      },
    });
  });
  it('proposes an edit without mutating the tool for a rule reader', async () => {
    reader(['view_approvals']);
    const page = await mount(url + '&rule=review&step=decision');
    click(page, 'Allow');
    enter(page, url + '&rule=review&step=check');
    await waitUntil(() => !!page.shadowRoot!.querySelector('.summary'));
    click(page, 'Propose change');
    await settled(page);
    expect(page.shadowRoot!.textContent)
      .to.include('proposal-one')
      .and.include('Pending review');
    expect(go.called).to.be.false;
    const body = proposalBody();
    expect(body.expected_targets[0].rule.id).to.equal('review');
    expect(body.operations).to.deep.include({
      op: 'replace',
      server: 'Payments',
      tool: 'issue_refund',
      index: 0,
      rule: {
        action: 'allow',
        expression: 'args.amount > 5000',
        enabled: true,
        condition_type: 'simple',
        description: null,
        approval_workflow: null,
      },
    });
    expect(
      fetch.getCalls().some((c) => String(c.args[0]).includes('/access-rules/'))
    ).to.be.false;
  });
  it('keeps long arguments opt-in, supports a partial string and preserves nested object equality', async () => {
    const code = 'x'.repeat(4999) + '\n';
    const options = Object.fromEntries(
      Array.from({ length: 40 }, (_, i) => [
        'key_' + i,
        { nested: { value: i } },
      ])
    );
    approval.tool_args = { code, options, count: 0 };
    const page = await mount('from_approval=call&step=when');
    const root = page.shadowRoot!;
    const [codeRow, objectRow] = root.querySelectorAll('.argument');
    expect(
      codeRow.querySelector('summary')!.textContent!.length
    ).to.be.lessThan(150);
    expect(codeRow.querySelector('pre')!.textContent).to.equal(code);
    expect(objectRow.querySelector('input')!.checked).to.be.false;
    codeRow.querySelector('input')!.click();
    await page.updateComplete;
    const select = codeRow.querySelector('select')!;
    select.value = 'contains';
    select.dispatchEvent(new Event('change'));
    await page.updateComplete;
    input(codeRow.querySelector('textarea')!, 'a"b');
    await page.updateComplete;
    objectRow.querySelector('input')!.click();
    enter(page, 'from_approval=call&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    click(page, 'Save rule');
    const rule = await saved('/configured/access-rules');
    expect(rule.before_approval_rule_id).to.equal('review');
    expect(rule.condition_expression).to.equal(
      'args["count"] == 0 && args["code"].contains("a\\"b") && args["options"] == ' +
        JSON.stringify(options)
    );
    expect(rule.condition_type).to.equal('cel');
  });
  it('carries a generated allow warning into the rule preview', async () => {
    const target = { tool: tool.name, server: tool.source_name };
    overrides['policies/generate'] = {
      yaml: 'tools: []',
      warnings: [],
      tool_matches: [
        { ...target, action: 'allow', write_warning: 'Write verb “refund”' },
      ],
      changes: [
        {
          ...target,
          rules: [{ new: true, expression: 'true', action: 'allow' }],
        },
      ],
    };
    const page = await mount(url);
    click(page, 'Describe in words');
    await page.updateComplete;
    const root = page.shadowRoot!;
    input(root.querySelector('textarea')!, 'Allow all refunds');
    await page.updateComplete;
    click(page, 'Draft and check');
    await waitUntil(() => root.querySelector('details pre'));
    enter(page, url + '&step=decision');
    await waitUntil(() => root.querySelector('[data-testid=tool-matches]'));
    expect(
      root.querySelector('[data-testid=tool-matches] [role=alert]')!.textContent
    ).to.contain('refund');
  });

  it('uses the scoped authoring API, shows the returned checks and YAML, and invalidates a changed prompt', async () => {
    overrides['policies/generate'] = {
      yaml: 'version: "1.0"\ntools: []',
      warnings: ['Review the currency.'],
      changes: [
        {
          tool: tool.name,
          server: tool.source_name,
          rules: [
            { new: true, expression: 'args.amount > 4100', action: 'deny' },
          ],
        },
      ],
      checks: [{ label: '4101 cents', outcome_text: 'Denied', ok: true }],
    };
    const page = await mount(url);
    expect(
      fetch
        .getCalls()
        .some((c) => String(c.args[0]).includes('/policies/export'))
    ).to.be.false;
    click(page, 'Describe in words');
    await page.updateComplete;
    const root = page.shadowRoot!;
    input(root.querySelector('textarea')!, 'Deny refunds over 41 dollars');
    await page.updateComplete;
    click(page, 'Draft and check');
    await waitUntil(() => root.textContent!.includes('Checked against'));
    expect(root.textContent).to.contain('4101 cents · Denied');
    expect(root.textContent).to.contain('Review the currency.');
    expect(root.querySelector('details pre')!.textContent).to.contain(
      'tools: []'
    );
    expect(
      JSON.parse(
        fetch
          .getCalls()
          .find((c) => String(c.args[0]).endsWith('/policies/generate'))!
          .args[1].body
      )
    ).to.include({
      scope_mcp_server_name: 'Payments',
      scope_tool_name: tool.name,
    });
    input(root.querySelector('textarea')!, 'Change threshold');
    await page.updateComplete;
    expect(root.textContent).not.to.contain('Checked against');
    click(page, 'Continue');
    await page.updateComplete;
    expect(root.querySelector('[role=alert]')!.textContent).to.contain(
      'Draft and check'
    );
  });
  for (const propose of [false, true]) {
    it(
      'sends an Ask directly to the member when ' +
        (propose ? 'proposing' : 'saving'),
      async () => {
        reader([
          'manage_policies',
          'view_approvals',
          ...(propose ? [] : ['manage_tools']),
        ]);
        Object.assign(overrides['auth/users/me'] as object, {
          full_name: 'Jane Doe',
        });
        overrides['scoped-rules/review'] = { revision: 'reviewed' };
        overrides['approval-routes'] = [];
        const query = url + '&caller=me';
        const page = await mount(query + '&step=decision');
        const root = page.shadowRoot!;
        const destination = root.querySelector<HTMLSelectElement>(
          'select:has(option[value="member"])'
        )!;
        expect(destination.textContent).to.contain(
          'The member this rule applies to'
        );
        destination.value = 'member';
        destination.dispatchEvent(new Event('change'));
        await page.updateComplete;
        enter(page, query + '&step=check');
        await waitUntil(() => !!root.querySelector('.summary'));
        expect(root.textContent).to.contain('Decided by Jane Doe');
        expect(root.querySelector('.sentence')!.textContent).to.contain(
          'Ask Jane Doe to approve'
        );
        click(page, propose ? 'Propose change' : 'Save rule');
        if (propose) await settled(page);
        const body = propose
          ? proposalBody().member_rule
          : await saved('/scoped-rules/apply');
        expect(body).to.include({
          action: 'require_approval',
          member_only: true,
          member_id: 'reader',
          member_decides: true,
        });
        expect(body).not.to.have.property('workflow_id');
      }
    );
  }

  it('refuses to reopen a proposal on a different rule', async () => {
    reader();
    overrides['policies/proposals/mine'] = [
      { id: 'original', reopen_rule: { rule_id: 'other' } },
    ];
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, 'rule=personal&intent=propose&reopen=original');
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes('no longer available to reopen')
    );
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
    expect(writes()).to.be.empty;
  });

  it('reopens the proposed edit with the current caller revision', async () => {
    reader();
    overrides.tools = [
      {
        ...tool,
        caller_rules: [
          {
            ...tool.access_rules[0],
            id: 'personal',
            rule_revision: 'current',
            caller: { kind: 'member', id: 'reader', label: 'Me' },
            proposal_only: true,
          },
        ],
      },
    ];
    overrides['policies/proposals/mine'] = [
      {
        id: 'original',
        reopen_rule: {
          ids: ['payments/issue_refund'],
          rule_id: 'personal',
          member_id: 'reader',
          action: 'deny',
          condition_expression: 'true',
          description: 'Limit refunds',
          is_enabled: true,
        },
      },
    ];
    const page = await mount(
      'rule=personal&step=check&intent=propose&reopen=original'
    );
    expect(page.shadowRoot!.textContent).to.contain('Current rule: Ask');
    click(page, 'Propose change');
    await settled(page);
    expect(proposalBody()).to.have.property('replaces', 'original');
    expect(proposalBody().member_rule).to.include({
      action: 'deny',
      rule_id: 'personal',
      rule_revision: 'current',
      description: 'Limit refunds',
      member_id: 'reader',
    });
  });

  it('routes removal of a personal restriction to owner review', async () => {
    reader();
    overrides.tools = [
      {
        ...tool,
        caller_rules: [
          {
            ...tool.access_rules[0],
            id: 'personal',
            action: 'deny',
            caller: { kind: 'member', id: 'reader', label: 'Me' },
            proposal_only: true,
          },
        ],
      },
    ];
    const page = await mount(url + '&rule=personal&step=check&intent=propose');
    click(page, 'Propose removal');
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid=confirm-dialog-confirm]'
        );
    await waitUntil(() => !!confirm());
    confirm()!.click();
    await settled(page);
    expect(writes()).to.deep.equal(['policies/proposals']);
    expect(proposalBody().member_rule).to.deep.include({
      member_only: true,
      member_id: 'reader',
      rule_id: 'personal',
      remove: true,
    });
  });

  for (const kind of ['member', 'client', 'agent']) {
    it(
      'queues a built-in rule for a selected ' +
        kind +
        ' with canonical identity',
      async () => {
        reader(['manage_policies', 'propose_rule_changes']);
        overrides['auth/users/me'] = {
          ...(overrides['auth/users/me'] as object),
          prefix_builtin_tools: true,
        };
        overrides.tools = [
          {
            ...tool,
            name: 'search',
            source: 'builtin',
            source_name: 'Built-in',
            source_id: null,
            access_rules: [],
          },
        ];
        overrides['scoped-rules/proposal-callers/' + kind] = [
          { id: 'target', name: 'Selected caller' },
        ];
        const route = 'tool=search&source=builtin&intent=propose';
        const page = await mount(route + '&step=scope');
        const root = page.shadowRoot!;
        expect(root.textContent).to.contain('preloop_search');
        const field = root.querySelector('rule-caller')!.shadowRoot!;
        const select = field.querySelector('select')!;
        select.value = kind;
        select.dispatchEvent(new Event('change'));
        await waitUntil(() => !!field.querySelector('option[value="target"]'));
        const target = field.querySelectorAll('select')[1];
        target.value = 'target';
        target.dispatchEvent(new Event('change'));
        await page.updateComplete;
        enter(page, route + '&step=decision');
        await waitUntil(() => !!root.querySelector('button.deny'));
        click(page, 'Allow');
        enter(page, route + '&step=check');
        await waitUntil(() => !!root.querySelector('.summary'));
        expect(root.textContent)
          .to.contain('Only Selected caller')
          .and.contain('general Deny still wins');
        click(page, 'Propose change');
        await settled(page);
        expect(writes()).to.deep.equal(['policies/proposals']);
        expect(root.textContent).to.contain('different rule manager');
        expect(proposalBody().scoped_rule).to.deep.include({
          [kind + '_id']: 'target',
          ids: ['builtin/search'],
          action: 'allow',
        });
      }
    );
  }

  it('lets a reader propose a member rule for owner review', async () => {
    reader();
    overrides['scoped-rules/members'] = [{ id: 'reader', name: 'Me' }];
    const page = await mount(url + '&step=scope');
    const root = page.shadowRoot!;
    const field = root.querySelector('rule-caller')!.shadowRoot!;
    expect(field.querySelector('option[value="client"]')).to.equal(null);
    const select = field.querySelector('select')!;
    select.value = 'member';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => !!field.querySelector('option[value="reader"]'));
    const target = field.querySelectorAll('select')[1];
    target.value = 'reader';
    target.dispatchEvent(new Event('change'));
    await page.updateComplete;
    enter(page, url + '&step=decision');
    await waitUntil(() => !!root.querySelector('button.deny'));
    click(page, 'Deny');
    enter(page, url + '&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    expect(root.textContent).to.contain('Only Me');
    click(page, 'Propose change');
    await settled(page);
    expect(writes()).to.deep.equal(['policies/proposals']);
    expect(root.textContent).to.contain('different account owner');
    expect(proposalBody().member_rule).to.deep.include({
      member_id: 'reader',
      member_only: true,
      action: 'deny',
    });
  });

  for (const kind of ['client', 'agent', 'member']) {
    it(
      'edits the existing Classic ' + kind + ' restriction in place',
      async () => {
        overrides['auth/users/me'] = {
          id: 'viewer',
          account_id: 'account',
          permissions: [
            'manage_tools',
            'view_tools',
            'manage_policies',
            'view_policies',
            'view_approvals',
            'view_agents',
            'manage_own_agents',
          ],
        };
        overrides.tools = [
          {
            ...tool,
            caller_rules: [
              {
                ...tool.access_rules[0],
                id: 'scoped',
                action: 'deny',
                rule_revision: 'original',
                caller: { kind, id: 'one', label: 'Selected caller' },
              },
            ],
          },
        ];
        overrides['scoped-rules/review'] = { revision: 'reviewed' };
        const page = await mount(url + '&rule=scoped&step=check');
        expect(page.shadowRoot!.textContent).to.contain('Only Selected caller');
        click(page, 'Save rule');
        const body = await saved('/scoped-rules/apply');
        expect(body).to.deep.include({
          rule_id: 'scoped',
          rule_revision: 'original',
          [kind + '_id']: 'one',
        });
      }
    );
    it(
      'saves only the selected ' + kind + ' after the Classic check',
      async () => {
        overrides['auth/users/me'] = {
          id: 'viewer',
          account_id: 'account',
          permissions: [
            'manage_tools',
            'view_tools',
            'manage_policies',
            'view_policies',
            'view_approvals',
            'view_agents',
            'manage_own_agents',
          ],
        };
        overrides['connected-mcp-clients'] = ['first', 'second'].map(
          (client_id) => ({
            client_id,
            client_name: 'Desktop',
            user_id: 'member',
            user_name: 'Member',
          })
        );
        overrides['scoped-rules/members'] = [{ id: 'one', name: 'Me' }];
        overrides['scoped-rules/agents'] = [{ id: 'one', name: 'Runner' }];
        overrides['scoped-rules/review'] = { revision: 'reviewed' };
        const page = await mount(url + '&step=scope');
        const root = page.shadowRoot!;
        const field = root.querySelector('rule-caller')!.shadowRoot!;
        const pick = (select: HTMLSelectElement, value: string): void => {
          select.value = value;
          select.dispatchEvent(new Event('change'));
        };
        pick(field.querySelector('select')!, kind);
        const id = kind === 'client' ? 'member:second' : 'one';
        await waitUntil(
          () => !!field.querySelector('option[value="' + id + '"]')
        );
        pick(field.querySelectorAll('select')[1], id);
        await page.updateComplete;
        enter(page, url + '&step=decision');
        await waitUntil(() => !!root.querySelector('button.deny'));
        click(page, 'Deny');
        enter(page, url + '&step=check');
        await waitUntil(() => !!root.querySelector('.summary'));
        expect(root.textContent).to.contain(
          kind === 'client'
            ? 'Only Desktop · Member · second'
            : kind === 'member'
              ? 'Only Me'
              : 'Only Runner'
        );
        click(page, 'Save rule');
        const body = await saved('/scoped-rules/apply');
        expect(body).to.deep.include({
          ids: ['payments/issue_refund'],
          revision: 'reviewed',
          action: 'deny',
          agent_only: kind === 'agent',
          [kind + '_id']: id,
        });
        expect(
          fetch
            .getCalls()
            .some((c) => String(c.args[0]).endsWith('/access-rules'))
        ).to.be.false;
      }
    );
  }
  it('keeps the existing evaluator and spelling when editing only the decision', async () => {
    for (const expression of [
      '  record_id == "example.contains(value)"  ',
      ' TRUE ',
      'args.amount>5000',
    ]) {
      overrides.tools = [
        {
          ...tool,
          access_rules: [
            {
              ...tool.access_rules[0],
              condition_expression: expression,
              condition_type: 'simple',
            },
          ],
        },
      ];
      const page = await mount(url + '&rule=review&step=decision');
      click(page, 'Allow');
      enter(page, url + '&rule=review&step=check');
      await waitUntil(() => !!page.shadowRoot!.querySelector('.summary'));
      click(page, 'Save rule');
      expect(await saved('/access-rules/review')).to.include({
        action: 'allow',
        condition_expression: expression,
        condition_type: 'simple',
      });
      fetch.resetHistory();
      go.resetHistory();
      page.remove();
    }
  });
  it('links the conflicting rule and keeps unsaved changes until a successful retry', async () => {
    const path = 'tool-configurations/configured/access-rules';
    overrides[path] = new Response(
      JSON.stringify({
        detail: {
          code: 'duplicate_access_rule',
          rule_id: 'first',
          message: 'Rule exists',
        },
      }),
      { status: 409 }
    );
    const page = await mount(url + '&step=check');
    const root = page.shadowRoot!;
    input(root.querySelector('textarea')!, 'Reason');
    const unload = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).to.be.true;
    click(page, 'Save rule');
    await waitUntil(() => !!root.querySelector('[role=alert] a'));
    expect(root.querySelector('[role=alert] a')!.getAttribute('href')).to.equal(
      '/console/policies?rule=first'
    );
    expect(root.querySelector('textarea')!.value).to.equal('Reason');
    expect(go.called).to.be.false;
    overrides[path] = {};
    click(page, 'Save rule');
    await waitUntil(() => go.called);
    expect(
      window.dispatchEvent(new Event('beforeunload', { cancelable: true }))
    ).to.be.true;
  });
  it('saves native tools with the agent source and reuses the configuration on retry', async () => {
    overrides.tools = [
      {
        ...tool,
        source: 'agent',
        source_id: null,
        config_id: null,
        name: 'write_file',
      },
    ];
    overrides['tool-configurations'] = { id: 'native' };
    const path = 'tool-configurations/native/access-rules';
    overrides[path] = new Response(
      JSON.stringify({ detail: 'Invalid condition' }),
      { status: 422 }
    );
    const page = await mount('source=agent&tool=write_file&step=check');
    click(page, 'Save rule');
    await waitUntil(() => !!page.shadowRoot!.querySelector('[role=alert]'));
    overrides[path] = {};
    click(page, 'Save rule');
    expect(await saved('/tool-configurations')).to.include({
      tool_source: 'agent',
      mcp_server_id: null,
    });
    expect(
      fetch
        .getCalls()
        .filter((c) => String(c.args[0]).endsWith('/tool-configurations'))
    ).to.have.length(1);
  });
  it('rejects shared servers and unavailable catalogues before presenting an editor', async () => {
    overrides['mcp-servers'] = [{ id: 'payments', is_shared: true }];
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, url);
    await waitUntil(() => page.shadowRoot!.textContent!.includes('read-only'));
    overrides.tools = new Response('', { status: 500 });
    enter(page, url + '&draft=next');
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes('Failed to fetch tools')
    );
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
  });
  it('pins the audit call and returns to the selected event and filters', async () => {
    const back = '/console/audit?event=decision&tool=lookup&tool=search';
    overrides['audit-logs/event'] = {
      id: 'event',
      action: 'tool_call',
      resource_id: tool.name,
      details: { tool_args: { amount: 125 } },
    };
    const page = await mount(
      new URLSearchParams({
        from_activity: 'event',
        back,
        step: 'when',
      }).toString()
    );
    const root = page.shadowRoot!;
    expect(root.querySelector('.argument')?.textContent).to.include('125');
    const link = root.querySelector('a.back')!;
    expect(link.getAttribute('href')).to.equal(back);
    expect(link.textContent?.trim()).to.equal('All events');
  });

  it('does not substitute a different activity or use a redacted payload', async () => {
    overrides['audit-logs/event'] = {
      id: 'event',
      action: 'tool_call',
      resource_id: tool.name,
      details: { tool_args: { secret: '***REDACTED***' } },
    };
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, 'from_activity=event');
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes(
        'original arguments are unavailable'
      )
    );
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
  });
  it('allows only one explicit class of current writes and retries just the unsaved tools', async () => {
    const write = { ...tool, name: 'issue_credit', config_id: 'credit' };
    overrides.tools = [
      tool,
      write,
      { ...tool, name: 'get_record', read_only_hint: true },
    ];
    const page = await mount('server=payments');
    const root = page.shadowRoot!;
    [...root.querySelectorAll('button')]
      .find((b) => b.textContent!.includes('Select tools that change'))!
      .click();
    await page.updateComplete;
    expect(root.querySelectorAll('input:checked')).to.have.length(2);
    overrides['tool-configurations/credit/access-rules'] = new Response('{}', {
      status: 403,
    });
    enter(page, 'server=payments&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    const toggles = root.querySelectorAll<HTMLButtonElement>(
      '.effect button[aria-expanded]'
    );
    expect(toggles).to.have.length(2);
    expect(root.querySelector('rule-call-preview')).to.be.null;
    toggles[0].click();
    await page.updateComplete;
    expect(root.querySelectorAll('rule-call-preview')).to.have.length(1);
    toggles[1].click();
    await page.updateComplete;
    expect(root.querySelectorAll('rule-call-preview')).to.have.length(1);
    expect(toggles[0].getAttribute('aria-expanded')).to.equal('false');
    expect(toggles[1].getAttribute('aria-expanded')).to.equal('true');
    click(page, 'Save 2 rules');
    await waitUntil(() => root.textContent!.includes('1 saved.'));
    expect(root.querySelector('.summary')!.textContent).to.contain(
      'issue_credit'
    );
    overrides['tool-configurations/credit/access-rules'] = {};
    click(page, 'Save rule');
    await waitUntil(() => go.called);
    expect(
      fetch
        .getCalls()
        .filter((c) => String(c.args[0]).endsWith('/configured/access-rules'))
    ).to.have.length(1);
  });
  it('loads inspection presets for the selected code tool and reports lookup failures', async () => {
    overrides.tools = [{ ...tool, free_form_code: true }];
    overrides['mcp-servers/payments/rule-suggestions'] = new Response('{}', {
      status: 503,
    });
    const page = await mount(url);
    const author = page.shadowRoot!.querySelector('policy-generate-dialog')!;
    expect(author.scopeServer).to.equal(tool.source_name);
    expect(author.scopeTool).to.equal(tool.name);
    expect(author.freeFormCode).to.be.true;
    const presets = page.shadowRoot!.querySelector('code-rule-presets')!;
    await waitUntil(
      () => !!presets.shadowRoot!.querySelector('[role="alert"]')
    );
    const request = fetch
      .getCalls()
      .find((c) => String(c.args[0]).endsWith('/rule-suggestions'))!;
    expect(JSON.parse(request.args[1].body).code_tool).to.equal(tool.name);
  });
  for (const refused of [false, true]) {
    it(`proposes a model rule without a direct write (refused: ${refused})`, async () => {
      overrides.features = { features: { rbac: true } };
      overrides['auth/users/me'] = {
        id: 'reader',
        account_id: 'account',
        permissions: ['view_policies'],
      };
      overrides['policies/model-io-rules'] = { rules: [] };
      overrides['policies/proposals'] = refused
        ? Response.json({ detail: 'Review unavailable' }, { status: 403 })
        : Response.json(
            { id: 'proposal-one', status: 'pending' },
            { status: 201 }
          );
      const page = await mount('draft=model&step=when');
      const root = page.shadowRoot!;
      await waitUntil(() => !!root.querySelector('[data-detector]'));
      click(page, 'Conditions');
      await page.updateComplete;
      click(page, 'Flag prompt injection');
      enter(page, 'draft=model&step=decision');
      await waitUntil(() => !!root.querySelector('button.notify'));
      click(page, 'Notify');
      enter(page, 'draft=model&step=check');
      await waitUntil(() => !!root.querySelector('.summary'));
      click(page, 'Propose change');
      if (refused) {
        await waitUntil(() => root.textContent!.includes('Review unavailable'));
        expect(go.called).to.be.false;
      } else {
        await settled(page);
        expect(root.textContent).to.include('Pending review');
        expect(root.textContent).to.include('proposal-one');
        expect(root.textContent).to.include('The live rules are unchanged');
        expect(go.called).to.be.false;
        expect(proposalBody()).to.include({
          op: 'add',
          model_id: 'flag-injection',
        });
      }
      const writes = fetch
        .getCalls()
        .filter((c) => c.args[1]?.method && c.args[1].method !== 'GET');
      expect(writes.map((c) => c.args[0])).to.deep.equal([
        '/api/v1/policies/proposals',
      ]);
      expect(fetch.getCalls().some((c) => String(c.args[0]).endsWith('/tools')))
        .to.be.false;
    });
  }

  for (const names of [['guard'], ['guard', 'second']]) {
    it(`opens a model rule with the classifier detector chosen (${names.length} configured)`, async () => {
      overrides['policies/export'] = new Response(
        'sensitive_data:\n  detectors:\n    classifiers:\n' +
          names
            .map((name) => `      - {name: ${name}, model: local}\n`)
            .join('')
      );
      const page = await mount(
        'draft=guard&editor=advanced&detector=classifier&step=when'
      );
      const root = page.shadowRoot!;
      expect(root.querySelector('[data-agent-form="rule.model"]')).not.to.equal(
        null
      );
      expect(
        root.querySelector<HTMLInputElement>('[data-detector=classifier]')!
          .checked
      ).to.equal(true);
      expect(root.querySelector('textarea')!.value).to.equal(
        'classifier.flagged == true'
      );
      const choice = () =>
        [...root.querySelectorAll('select')].find((select) =>
          select.textContent!.includes('Pick a classifier')
        )!;
      await waitUntil(() => choice().options.length === names.length + 1);
      // One classifier is chosen. Between two the person decides.
      expect(choice().value).to.equal(names.length === 1 ? 'guard' : '');
      expect(writes()).to.deep.equal([]);
    });
  }
  it('creates model presets, allows Notify and keeps it out of tool decisions', async () => {
    const page = await mount('draft=model');
    const root = page.shadowRoot!;
    click(page, 'Model requests');
    enter(page, 'draft=model&step=when');
    await waitUntil(() => !!root.querySelector('[data-detector]'));
    click(page, 'Conditions');
    await page.updateComplete;
    click(page, 'Block PII in prompts');
    await page.updateComplete;
    expect(root.textContent).to.contain('model.id').and.contain('model.name');
    expect(root.querySelector<HTMLInputElement>('[data-detector=pii]')!.checked)
      .to.be.true;
    click(page, 'Flag prompt injection');
    enter(page, 'draft=model&step=decision');
    await waitUntil(() => !!root.querySelector('button.notify'));
    click(page, 'Notify');
    enter(page, 'draft=model&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    click(page, 'Save rule');
    const body = await saved('/model-io-rules');
    expect(body).to.include({ id: 'flag-injection', approval_workflow: null });
    expect(body.conditions).to.deep.equal([
      {
        expression: 'injection.score > 0.7',
        action: 'notify',
        condition_type: 'simple',
      },
    ]);
    expect(body.detectors).to.deep.equal({ injection: true });
    const toolPage = await mount(url + '&step=decision');
    expect(toolPage.shadowRoot!.querySelector('button.notify')).to.be.null;
  });
  it('carries imported detectors, descriptions, timeouts and later conditions through a model edit and repairs CEL types', async () => {
    const rule = {
      id: 'review-text',
      target: 'model.request',
      description: 'Content',
      approval_workflow: 'Finance',
      detector_timeout_ms: 30000,
      on_detector_timeout: 'allow',
      redact_upstream: true,
      detectors: {
        pii: { types: ['email'] },
        moderation: { backend: 'local' },
        classifier: { name: 'example' },
      },
      conditions: [
        {
          description: 'Check',
          expression: 'request.text.contains("test")',
          condition_type: 'simple',
          action: 'deny',
        },
        {
          expression: 'pii.types_found[0] == "email"',
          action: 'redact',
          condition_type: 'simple',
        },
        {
          expression: 'request.text.contains("review")',
          action: 'require_approval',
          condition_type: 'cel',
        },
      ],
    };
    overrides['policies/model-io-rules'] = { rules: [rule] };
    const page = await mount('model=review-text&step=check');
    const root = page.shadowRoot!;
    expect(root.querySelector('input')!.readOnly).to.be.true;
    click(page, 'Save rule');
    const body = await saved('/model-io-rules/review-text');
    expect(body).to.deep.include({
      ...rule,
      conditions: rule.conditions.map((c) => ({ ...c, condition_type: 'cel' })),
    });
  });
  it('requires an active classifier and upstream rewriting for classifier redaction', async () => {
    overrides['policies/export'] = new Response(
      'sensitive_data:\n  detectors:\n    classifiers:\n      - name: example\n        model: local\n        policy: Check content\n'
    );
    const page = await mount('draft=check');
    click(page, 'Model requests');
    enter(page, 'draft=check&step=when');
    const root = page.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-detector=classifier]'));
    root.querySelector<HTMLInputElement>('[data-detector=classifier]')!.click();
    await page.updateComplete;
    click(page, 'Continue');
    await page.updateComplete;
    expect(root.querySelector('[role=alert]')!.textContent).to.include(
      'Pick a classifier'
    );
    const select = root.querySelector('select')!;
    select.value = 'example';
    select.dispatchEvent(new Event('change'));
    enter(page, 'draft=check&step=decision');
    await waitUntil(() => !!root.querySelector('button.redact'));
    click(page, 'Redact');
    await page.updateComplete;
    click(page, 'Check rule');
    await page.updateComplete;
    expect(root.querySelector('[role=alert]')!.textContent).to.include(
      'rewriting flagged'
    );
    root.querySelector('input')!.click();
    await page.updateComplete;
    click(page, 'Check rule');
    expect(go.called).to.be.true;
  });
  it('offers catalog hints, schema suggestions, free-form keys and a manual simulation', async () => {
    overrides.tools = [
      {
        ...tool,
        schema: {
          properties: {
            operation: { type: 'string', examples: ['Create'] },
            metadata: { type: 'object' },
          },
        },
      },
    ];
    overrides['mcp-servers/payments/catalog-entry'] = {
      hints: [
        {
          tool: tool.name,
          label: 'a write',
          argument: 'operation',
          values: ['Create', 'Update'],
        },
      ],
    };
    const page = await mount(url);
    click(page, 'Conditions');
    const root = page.shadowRoot!;
    await waitUntil(() => root.textContent!.includes('a write'));
    click(page, 'a write');
    await page.updateComplete;
    expect(
      root.querySelector<HTMLInputElement>('[aria-label="Value 1"]')!.value
    ).to.equal('Create, Update');
    const select = root.querySelector<HTMLSelectElement>(
      '[aria-label="Argument 1"]'
    )!;
    select.value = 'metadata';
    select.dispatchEvent(new Event('change'));
    await page.updateComplete;
    expect(root.textContent).to.include('Key in metadata');
    input(root.querySelector<HTMLInputElement>('.row input')!, 'region.code');
    await page.updateComplete;
    input(
      root.querySelector<HTMLInputElement>('[aria-label="Value 1"]')!,
      'east'
    );
    enter(page, url + '&step=check');
    await waitUntil(() => !!root.querySelector('policy-simulator'));
    expect(root.querySelector('details pre')!.textContent).to.equal(
      'args.metadata["region.code"] == "east"'
    );
  });
});
