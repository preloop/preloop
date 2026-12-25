import { render } from 'lit';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  applyGrant,
  emptyDraft,
  planSteps,
  revokeGrant,
  scopeDecisions,
  validate,
  withReadMode,
} from '../services/grant-access';
import type { ToolSet } from '../services/tool-sets';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import { GrantAccessWizard } from './grant-access-wizard';
import './grant-access-wizard';
import { ToolSetsPanel } from './tool-sets-panel';
import './tool-sets-panel';

type Call = { method: string; path: string; body?: Record<string, unknown> };

const SET: ToolSet = {
  id: 'set-1',
  slug: 'support',
  name: 'Support',
  description: '',
  enabled: true,
  include_builtins: false,
  members: [{ mcp_server_id: 'desk', tool_name: null }],
  rules: [],
  bound_callers: [],
};
const TOOLS = [
  {
    name: 'desk_read',
    source: 'mcp',
    source_id: 'desk',
    upstream_name: 'read',
    source_name: 'Desk',
    is_enabled: true,
    read_only_hint: true,
  },
  {
    name: 'desk_reply',
    source: 'mcp',
    source_id: 'desk',
    upstream_name: 'reply',
    source_name: 'Desk',
    is_enabled: true,
  },
  { name: 'search', source: 'builtin', is_enabled: true },
];
const SECRET = 'agt_synthetic-test-value';

/** Route fetch by method and path; `fail` maps "METHOD path-suffix" to status. */
function stubApi(fail: Record<string, number> = {}): Call[] {
  const calls: Call[] = [];
  sinon.stub(window, 'fetch').callsFake(async (input, init) => {
    const url = new URL(String(input), window.location.origin);
    const method = init?.method ?? 'GET';
    const path = url.pathname.replace(/^.*\/api\/v1/, '');
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    calls.push({ method, path, body });
    const failure = Object.entries(fail).find(([k]) =>
      `${method} ${path}`.endsWith(k)
    );
    if (failure)
      return new Response(JSON.stringify({ detail: 'Synthetic failure' }), {
        status: failure[1],
      });
    const json = (value: unknown, status = 200) =>
      new Response(JSON.stringify(value), { status });
    if (path === '/effective-access/choices')
      return json({
        subjects: [],
        tools: [{ id: 'desk/read', name: 'read', detail: 'Desk' }],
      });
    if (path === '/effective-access/schema')
      return json({
        revision: 's1',
        fields: [{ name: 'item', types: ['string'], required: true }],
        additional: false,
      });
    if (path === '/effective-access/preview')
      return json({
        scope: body?.assign ? 'proposed' : 'saved',
        outcome: 'blocked',
        controlling: {
          key: 'credential',
          outcome: 'block',
          label: 'Sign-in',
          detail: 'Sign-in required',
        },
        credential: { upstream: { mode: 'none', auth_type: 'oauth' } },
        signin: [{ server_id: 'desk', server_name: 'Desk', pending: false }],
        if_signed_in: body?.assign ? 'approval_required' : 'allowed',
        approval_route: body?.assign
          ? { workflow_name: 'Support review' }
          : null,
        stages: [],
        assignments: [],
        unknowns: [],
      });
    if (path === '/access-bindings/preview')
      return json({
        revision: 'checked',
        current: 'Original',
        current_id: 'old',
        proposed: 'Support',
      });
    if (path === '/effective-access/samples') return json({ samples: [] });
    if (path === '/tool-sets/mine')
      return json({ can_manage: true, assignments: [] });
    if (path === '/tool-sets/directory')
      return json(
        url.searchParams.has('count')
          ? { matched: 0, total: 0 }
          : { items: [], nextCursor: null }
      );
    if (path === '/tools/summary') return json(TOOLS);
    if (path === '/mcp-servers') return json([{ id: 'desk', name: 'Desk' }]);
    if (path === '/tool-sets/callers')
      return json([
        {
          kind: 'users',
          id: 'u-1',
          user_id: 'u-1',
          name: 'Jane Doe',
          tool_set_id: null,
        },
        {
          kind: 'agents',
          id: 'a-1',
          user_id: null,
          name: 'Example agent',
          tool_set_id: null,
        },
      ]);
    if (path === '/tool-sets' && method === 'GET') return json([SET]);
    if (path === '/tool-sets' && method === 'POST')
      return json({ ...body, id: 'set-new', bound_callers: [] });
    if (path.startsWith('/tool-sets/'))
      return new Response(null, { status: 204 });
    if (path === '/roles')
      return json({
        roles: [
          {
            id: 'r-dev',
            name: 'Developer',
            description: 'Builds things.',
            is_system_role: true,
            permissions: [{ id: 'p', name: 'manage_own_agents' }],
          },
        ],
        total: 1,
      });
    if (path.startsWith('/teams'))
      return json({ teams: [], total: 0, skip: 0, limit: 100 });
    if (path === '/users/u-1/roles' && method === 'GET') return json([]);
    if (path === '/users/u-1/roles') return new Response(null, { status: 201 });
    if (path.startsWith('/users/u-1/roles/'))
      return new Response(null, { status: 204 });
    if (path === '/invitations' || path === '/invitations/reviewed/create')
      return json(
        {
          id: 'inv-1',
          account_id: 'account',
          invited_by: 'operator',
          scope_digest: 'digest',
          no_tools: false,
          tool_set_id: body?.tool_set_id,
          workflow_id: null,
          role_ids: 'r-dev',
          team_ids: null,
          email_sent: true,
          email: body?.email,
          status: 'pending',
          expires_at: '2026-12-21T00:00:00Z',
        },
        201
      );
    if (path.startsWith('/invitations/'))
      return new Response(null, { status: 204 });
    if (path === '/agents' && method === 'POST')
      return json({ id: 'a-new' }, 201);
    if (/\/agents\/[^/]+\/credentials$/.test(path))
      return json(
        {
          credential: {
            id: 'c-1',
            api_key_id: 'k-1',
            name: 'grant-access',
            scopes: [],
            status: 'active',
            created_at: '',
          },
          token: SECRET,
        },
        201
      );
    if (/\/credentials\//.test(path))
      return json({ id: 'c-1', status: 'revoked' });
    return json({}, 404);
  });
  return calls;
}

const mutations = (calls: Call[]) =>
  calls.filter((c) => c.method !== 'GET').map((c) => `${c.method} ${c.path}`);

describe('Grant access adapter', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  for (const status of [200, 401, 403, 404, 405, 429, 503]) {
    it(`keeps reviewed invitations on their own path after HTTP ${status}`, async () => {
      const path = 'POST /invitations/reviewed/create';
      const calls = stubApi({ [path]: status });
      const draft = {
        ...emptyDraft('person', 'set-1'),
        inviteEmail: 'invite@example.com',
        roleId: 'r-dev',
      };
      const result = await applyGrant(draft, SET, undefined, {});
      expect(result.error).to.be.a('string');
      expect(result.progress.invitationId).to.be.undefined;
      expect(mutations(calls)).to.deep.equal([path]);
      if (status === 200 || status >= 500) {
        expect(result.progress.invitationUnconfirmed).to.be.true;
        const retry = await applyGrant(draft, SET, result.progress, {});
        expect(retry.error).to.contain('Check People');
        expect(mutations(calls)).to.deep.equal([path]);
      }
    });
  }

  it('binds a new agent at creation and limits its credential before showing it', async () => {
    const calls = stubApi();
    const draft = { ...emptyDraft('agent', 'set-1'), newAgentName: 'Helper' };
    const result = await applyGrant(draft, SET);
    expect(result.error).to.equal(undefined);
    expect(result.token).to.equal(SECRET);
    expect(mutations(calls)).to.deep.equal([
      'POST /agents',
      'POST /agents/a-new/credentials',
      'PUT /tool-sets/keys/k-1',
    ]);
    expect(calls[0].body).to.deep.include({ tool_set_id: 'set-1' });
  });

  it('revokes the credential and withholds the token when it cannot be limited, then retries safely', async () => {
    let calls = stubApi({ 'PUT /tool-sets/keys/k-1': 500 });
    const draft = { ...emptyDraft('agent', 'set-1'), agentId: 'a-1' };
    const failed = await applyGrant(draft, SET);
    expect(failed.token).to.equal(undefined);
    expect(failed.error).to.contain('revoked');
    expect(mutations(calls)).to.deep.equal([
      'PUT /tool-sets/principals/agents/a-1',
      'POST /agents/a-1/credentials',
      'PUT /tool-sets/keys/k-1',
      'DELETE /agents/a-1/credentials/c-1',
    ]);
    sinon.restore();
    calls = stubApi();
    const retried = await applyGrant(draft, SET, failed.progress);
    expect(retried.token).to.equal(SECRET);
    // The binding already landed, so the retry does not repeat it.
    expect(mutations(calls)).to.deep.equal([
      'POST /agents/a-1/credentials',
      'PUT /tool-sets/keys/k-1',
    ]);
  });

  it('restricts an existing member before adding the role, and revoke never unbinds', async () => {
    const calls = stubApi();
    const draft = {
      ...emptyDraft('person', 'set-1'),
      memberId: 'u-1',
      roleId: 'r-dev',
    };
    const result = await applyGrant(draft, SET);
    expect(mutations(calls)).to.deep.equal([
      'PUT /tool-sets/principals/users/u-1',
      'POST /users/u-1/roles',
    ]);
    calls.length = 0;
    expect(await revokeGrant(result.progress)).to.deep.equal([]);
    expect(mutations(calls)).to.deep.equal(['DELETE /users/u-1/roles/r-dev']);
  });

  it('stops before the role when the restricting binding is forbidden', async () => {
    const calls = stubApi({ 'PUT /tool-sets/principals/users/u-1': 403 });
    const draft = {
      ...emptyDraft('person', 'set-1'),
      memberId: 'u-1',
      roleId: 'r-dev',
    };
    const result = await applyGrant(draft, SET);
    expect(result.error).to.equal('Synthetic failure');
    expect(mutations(calls)).to.deep.equal([
      'PUT /tool-sets/principals/users/u-1',
    ]);
  });

  it('stops before adding a role if the form closes during the read', async () => {
    const calls = stubApi();
    const result = await applyGrant(
      { ...emptyDraft('person', SET.id), memberId: 'u-1', roleId: 'r-dev' },
      SET,
      undefined,
      {
        revision: 'checked',
        current: () => !calls.some((c) => c.path.endsWith('/roles')),
      }
    );
    expect(result.error).to.contain('Access changed');
    expect(mutations(calls)).to.deep.equal([
      'PUT /tool-sets/principals/users/u-1',
    ]);
  });

  it('withholds a late credential and limits cleanup to the issuing account', async () => {
    const calls = stubApi();
    for (const same of [true, false]) {
      calls.length = 0;
      const result = await applyGrant(
        { ...emptyDraft('agent', SET.id), agentId: 'a-1' },
        SET,
        undefined,
        {
          revision: 'checked',
          current: () => !calls.some((c) => c.path.endsWith('/credentials')),
          sameSession: () => same,
        }
      );
      expect(result.token).to.be.undefined;
      expect(result.error).to.contain('Access changed');
      expect(mutations(calls)).to.deep.equal([
        'PUT /tool-sets/principals/agents/a-1',
        'POST /agents/a-1/credentials',
        ...(same ? ['DELETE /agents/a-1/credentials/c-1'] : []),
      ]);
    }
  });

  it('creates a new scope with no assignment and invites without binding a pending person', async () => {
    const calls = stubApi();
    const draft = {
      ...emptyDraft('person'),
      newScope: { ...SET, name: 'Triage', slug: 'triage' },
      inviteEmail: 'jane.doe@example.com',
      roleId: 'r-dev',
    };
    const result = await applyGrant(draft, null);
    expect(mutations(calls)).to.deep.equal([
      'POST /tool-sets',
      'POST /invitations',
    ]);
    expect(calls.find((c) => c.path === '/invitations')!.body).to.deep.equal({
      email: 'jane.doe@example.com',
      role_ids: ['r-dev'],
      team_ids: [],
    });
    expect(result.progress.invitationId).to.equal('inv-1');
  });

  it('says whose sign-in each chosen server uses (#3356)', async () => {
    stubApi();
    const el = await fixture<GrantAccessWizard>(
      html`<grant-access-wizard></grant-access-wizard>`
    );
    const set = {
      ...SET,
      members: [
        { mcp_server_id: 'desk', tool_name: null },
        { mcp_server_id: 'pay', tool_name: null },
        { mcp_server_id: 'wiki', tool_name: null },
      ],
    };
    el['sets'] = [set];
    el['draft'] = { ...el['draft'], toolSetId: set.id, newScope: null };
    el.servers = [
      { id: 'desk', name: 'Desk', connection_mode: 'shared' },
      { id: 'pay', name: 'Payments', connection_mode: 'per_member' },
      { id: 'wiki', name: 'Wiki' },
    ];
    const said = el['signInSentence']();
    expect(said).to.contain(
      'Each person signs in to Payments with their own account'
    );
    expect(said).to.contain("Desk uses the account's shared connection");
    expect(said).to.contain('sign in to Wiki themselves depends');
    el.servers = [{ id: 'desk', name: 'Desk', connection_mode: 'shared' }];
    el['sets'] = [SET];
    expect(el['signInSentence']()).not.to.contain('own account');
  });

  it('requires an explicit role, a tool and confirmed connections', () => {
    expect(validate(emptyDraft('person', 'set-1'), [])).to.include(
      'Choose a role explicitly.'
    );
    const empty = {
      ...emptyDraft('person'),
      newScope: { ...SET, members: [] },
    };
    expect(validate(empty, [])).to.include(
      'Select at least one tool for the new tool set.'
    );
    const agent = { ...emptyDraft('agent', 'set-1'), agentId: 'a-1' };
    expect(validate(agent, ['Desk'])[0]).to.contain('Desk');
    expect(
      validate({ ...agent, confirmedConnections: ['Desk'] }, ['Desk'])
    ).to.deep.equal([]);
  });

  it('keeps the built-in poller out of selectable tool counts only', () => {
    const name = 'get_approval_status';
    const rows = scopeDecisions({ ...SET, read_only: true }, [
      { name, source: 'builtin' },
      { ...TOOLS[1], name },
    ]);
    expect(rows).to.have.length(1);
    expect(rows[0]).to.deep.include({ server: 'Desk', included: false });
  });

  it('distinguishes strict read-only from reads allowed with approval for changes', () => {
    const strict = scopeDecisions(
      withReadMode(SET, 'strict_read_only', TOOLS),
      TOOLS
    );
    expect(strict.find((d) => d.tool === 'desk_reply')).to.deep.include({
      included: false,
      source: 'Strict read-only excludes writes',
    });
    const approve = scopeDecisions(
      withReadMode(SET, 'approve_changes', TOOLS),
      TOOLS
    );
    expect(approve.find((d) => d.tool === 'desk_reply')).to.deep.include({
      included: true,
      restriction: 'require_approval',
    });
    expect(approve.find((d) => d.tool === 'desk_read')).to.deep.include({
      included: true,
      restriction: 'inherited',
    });
    expect(approve.find((d) => d.tool === 'search')).to.deep.include({
      included: false,
      source: 'Not selected',
    });
  });
});

describe('Grant access review fixes', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('gates selected and all-included built-in writes under approval mode', () => {
    const builtinTools = [
      ...TOOLS,
      {
        name: 'list_items',
        source: 'builtin',
        is_enabled: true,
        read_only_hint: true,
      },
    ];
    const picked = withReadMode(
      { ...SET, members: [{ mcp_server_id: null, tool_name: 'search' }] },
      'approve_changes',
      builtinTools
    );
    expect(picked.rules).to.deep.include({
      mcp_server_id: null,
      tool_name: 'search',
      decision: 'require_approval',
    });
    const all = withReadMode(
      { ...SET, members: [], include_builtins: true },
      'approve_changes',
      builtinTools
    );
    expect(all.rules).to.deep.equal([
      {
        mcp_server_id: null,
        tool_name: 'search',
        decision: 'require_approval',
      },
    ]);
  });

  it('shows a reassignment in the plan and restores the previous tool set on revoke', async () => {
    const calls = stubApi();
    const draft = {
      ...emptyDraft('agent', 'set-1'),
      agentId: 'a-1',
      previousToolSetId: 'set-old',
      previousToolSetName: 'Ops',
    };
    expect(planSteps(draft, 'Support', '')[0].label).to.contain(
      'replacing their assignment to Ops'
    );
    const result = await applyGrant(draft, SET);
    calls.length = 0;
    expect(await revokeGrant(result.progress)).to.deep.equal([]);
    expect(mutations(calls)).to.deep.equal([
      'DELETE /agents/a-1/credentials/c-1',
      'PUT /tool-sets/principals/agents/a-1',
    ]);
    expect(calls[1].body).to.deep.equal({ tool_set_id: 'set-old' });
  });

  it('keeps an unrevoked credential for cleanup and revokes it before retrying', async () => {
    let calls = stubApi({
      'PUT /tool-sets/keys/k-1': 500,
      'DELETE /agents/a-1/credentials/c-1': 500,
    });
    const draft = { ...emptyDraft('agent', 'set-1'), agentId: 'a-1' };
    const failed = await applyGrant(draft, SET);
    expect(failed.error).to.contain('revoking it failed');
    expect(failed.error).not.to.contain('so it was revoked');
    expect(failed.progress.credentialId).to.equal('c-1');
    sinon.restore();
    calls = stubApi();
    const retried = await applyGrant(draft, SET, failed.progress);
    expect(retried.token).to.equal(SECRET);
    expect(mutations(calls)).to.deep.equal([
      'DELETE /agents/a-1/credentials/c-1',
      'POST /agents/a-1/credentials',
      'PUT /tool-sets/keys/k-1',
    ]);
  });
});

describe('Grant access wizard', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  afterEach(() => resetConsolePreferencesForTest());

  const mount = () =>
    fixture<GrantAccessWizard>(
      html`<grant-access-wizard
        .tools=${TOOLS}
        .servers=${[{ id: 'desk', name: 'Desk' }]}
        .sets=${[SET]}
        .initialSetId=${'set-1'}
      ></grant-access-wizard>`
    );
  const button = (el: GrantAccessWizard, label: string) =>
    Array.from(el.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')).find(
      (b) => b.textContent?.trim() === label
    );
  const choose = async (
    el: GrantAccessWizard,
    label: string,
    value: string
  ) => {
    const field = el.shadowRoot!.querySelector<
      HTMLSelectElement | HTMLInputElement
    >(`[aria-label="${label}"]`)!;
    field.value = value;
    field.dispatchEvent(
      new Event(field instanceof HTMLSelectElement ? 'change' : 'input')
    );
    await el.updateComplete;
  };
  const loaded = (el: GrantAccessWizard) =>
    waitUntil(
      () =>
        (el as unknown as { roles: unknown[]; callers: unknown[] }).roles
          .length > 0 &&
        (el as unknown as { callers: unknown[] }).callers.length > 0
    );
  const go = async (el: GrantAccessWizard, label: string) => {
    button(el, label)!.click();
    await el.updateComplete;
  };

  describe('Guided access from the New Tools directory', () => {
    const open = async (): Promise<GrantAccessWizard> => {
      setNewConsoleForTest(true);
      const session = {
        enabled: true,
        permissions: ['view_tools', 'view_mcp_servers'],
        cache: new ConsoleReadCache({
          person: 'operator',
          effectivePerson: 'operator',
          account: 'account',
          scope: 'account',
          accessRevision: '1',
        }),
      };
      setConsoleSession(session);
      const panel = await fixture<ToolSetsPanel>(
        html`<tool-sets-panel
          .session=${session}
          address="/console/tools?setup=access&set=set-1"
        ></tool-sets-panel>`
      );
      const root =
        panel.shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
      const wizard = (): GrantAccessWizard | null =>
        root.querySelector('grant-access-wizard');
      await waitUntil(() =>
        wizard()?.shadowRoot?.querySelector('input[name=path]')
      );
      expect(root.querySelector('sl-dialog')).to.be.null;
      return wizard()!;
    };
    const ready = async (el: GrantAccessWizard): Promise<void> =>
      waitUntil(
        () =>
          el.shadowRoot!.querySelector('what-this-allows') &&
          !(button(el, 'Apply') as HTMLButtonElement)?.disabled
      );
    const memberPlan = async (): Promise<GrantAccessWizard> => {
      const el = await open();
      await go(el, 'Next');
      expect(el.shadowRoot!.querySelector('select')?.value).to.equal(SET.id);
      await go(el, 'Next');
      await choose(el, 'Member', 'u-1');
      expect((button(el, 'Next') as HTMLButtonElement).disabled).to.be.true;
      await choose(el, 'Role', 'r-dev');
      await go(el, 'Next');
      await ready(el);
      return el;
    };
    afterEach(() => setConsoleSession(null));

    it('rechecks authority before applying even a fresh plan', async () => {
      const failures: Record<string, number> = {};
      const calls = stubApi(failures);
      const el = await memberPlan();
      failures['GET /tool-sets/mine'] = 403;
      await go(el, 'Apply');
      await waitUntil(() => !button(el, 'Apply'));
      expect(el.shadowRoot!.textContent).to.contain('account administrator');
      expect(mutations(calls)).to.deep.equal([
        'POST /access-bindings/preview',
        'POST /effective-access/samples',
      ]);
    });

    it('saves a new selection unbound and waits for a separate, reviewed invitation', async () => {
      const calls = stubApi();
      const el = await open();
      const root = el.shadowRoot!;
      await go(el, 'Next');
      await choose(el, 'Tool set', '+');
      await choose(el, 'New tool set name', 'Read only');
      expect((button(el, 'Next') as HTMLButtonElement).disabled).to.be.true;
      root.querySelectorAll<HTMLInputElement>('[name=read-mode]')[1].click();
      root.querySelector<HTMLInputElement>('.tools input')!.click();
      await el.updateComplete;
      await go(el, 'Next');
      await choose(el, 'Invite email', 'invite@example.com');
      await choose(el, 'Role', 'r-dev');
      await go(el, 'Next');
      expect(mutations(calls)).to.be.empty;
      await go(el, 'Create tool set');
      await ready(el);
      expect(mutations(calls)).to.deep.equal([
        'POST /tool-sets',
        'POST /effective-access/samples',
      ]);
      expect(calls.find((c) => c.method === 'POST')!.body).to.deep.include({
        members: [{ mcp_server_id: 'desk', tool_name: 'read' }],
        read_only: true,
        include_builtins: false,
      });
      expect(
        calls.find((c) => c.path.endsWith('/samples'))!.body?.invitee
      ).to.deep.equal({ tool_set_id: 'set-new', team_ids: [] });
      await go(el, 'Apply');
      await waitUntil(() => root.textContent!.includes('apply on acceptance'));
      expect(
        calls.find((c) => c.path === '/invitations/reviewed/create')!.body
      ).to.deep.include({
        tool_set_id: 'set-new',
        role_ids: ['r-dev'],
      });
      expect(
        mutations(calls).filter((m) => m === 'POST /tool-sets')
      ).to.have.length(1);
      expect(calls.some((c) => c.method === 'PUT')).to.be.false;
    });

    it('keeps the agent path available without the optional roles endpoint', async () => {
      const calls = stubApi({ 'GET /roles': 404 });
      const el = await open();
      await go(el, 'Next');
      await go(el, 'Next');
      expect(el.shadowRoot!.textContent).to.contain('No roles are available');
      expect((button(el, 'Next') as HTMLButtonElement).disabled).to.be.true;
      await go(el, 'Back');
      await go(el, 'Back');
      el.shadowRoot!.querySelectorAll<HTMLInputElement>(
        'input[name=path]'
      )[1].click();
      await go(el, 'Next');
      await go(el, 'Next');
      expect(el.shadowRoot!.querySelector('select[aria-label=Agent]')).to.exist;
      expect(mutations(calls)).to.be.empty;
    });

    it('reviews a changed binding again, resumes after a role failure and keeps the limit on revoke', async () => {
      const stale = 'PUT /tool-sets/principals/users/u-1';
      const role = 'POST /users/u-1/roles';
      const failures: Record<string, number> = { [stale]: 409 };
      const calls = stubApi(failures);
      const el = await memberPlan();
      expect(calls.filter((c) => c.method === 'PUT')).to.be.empty;
      await go(el, 'Apply');
      await waitUntil(() => button(el, 'Review again'));
      expect(mutations(calls)).not.to.include(role);
      delete failures[stale];
      failures[role] = 503;
      await go(el, 'Review again');
      await ready(el);
      await go(el, 'Apply');
      await waitUntil(() => button(el, 'Undo completed steps'));
      delete failures[role];
      await go(el, 'Review again');
      await ready(el);
      await go(el, 'Apply');
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('Assignment saved')
      );
      for (const call of calls.filter((c) => c.method === 'PUT'))
        expect(call.body).to.deep.equal({
          tool_set_id: SET.id,
          revision: 'checked',
        });
      expect(mutations(calls).filter((m) => m === role)).to.have.length(2);
      await go(el, 'Revoke');
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('Review previous assignment')
      );
      expect(mutations(calls).at(-1)).to.equal('DELETE /users/u-1/roles/r-dev');
    });

    it('limits a new agent credential, withholds it on failure and retries without another registration', async () => {
      const limit = 'PUT /tool-sets/keys/k-1';
      const failures: Record<string, number> = { [limit]: 500 };
      const calls = stubApi(failures);
      const el = await open();
      const root = el.shadowRoot!;
      root.querySelectorAll<HTMLInputElement>('input[name=path]')[1].click();
      await go(el, 'Next');
      expect(root.textContent).to.contain('desk_read');
      await go(el, 'Next');
      await choose(el, 'New agent name', 'Service');
      expect((button(el, 'Next') as HTMLButtonElement).disabled).to.be.true;
      root.querySelector<HTMLInputElement>('input[type=checkbox]')!.click();
      await el.updateComplete;
      await go(el, 'Next');
      expect(mutations(calls)).to.be.empty;
      await go(el, 'Apply');
      await waitUntil(() => button(el, 'Retry'));
      expect(root.querySelector('[data-secret]')).to.be.null;
      expect(mutations(calls).at(-1)).to.equal(
        'DELETE /agents/a-new/credentials/c-1'
      );
      delete failures[limit];
      await go(el, 'Retry');
      await waitUntil(() => root.querySelector('[data-secret]'));
      expect(root.textContent).to.include('/mcp/v1/sets/support');
      expect(
        mutations(calls).filter((m) => m === 'POST /agents')
      ).to.have.length(1);
      expect(mutations(calls).at(-1)).to.equal(limit);
      setConsoleSession(null);
      await el.updateComplete;
      expect(root.querySelector('[data-secret]')).to.be.null;
    });
  });

  it('requires a new comparison on stale assignments before adding a role', async () => {
    setNewConsoleForTest(true);
    const calls = stubApi({ 'PUT /tool-sets/principals/users/u-1': 409 });
    const el = await mount();
    await loaded(el);
    await go(el, 'Next');
    await go(el, 'Next');
    await choose(el, 'Member', 'u-1');
    await choose(el, 'Role', 'r-dev');
    await go(el, 'Next');
    await waitUntil(
      () =>
        el.shadowRoot!.querySelector('what-this-allows') &&
        !(button(el, 'Apply') as HTMLButtonElement)?.disabled
    );
    await go(el, 'Apply');
    await waitUntil(() => !!button(el, 'Review again'));
    expect(calls.find((c) => c.method === 'PUT')?.body).to.deep.equal({
      tool_set_id: 'set-1',
      revision: 'checked',
    });
    expect(calls.some((c) => c.path.endsWith('/u-1/roles'))).to.be.false;
    expect(el.shadowRoot!.querySelector('what-this-allows')).not.to.exist;
    await go(el, 'Review again');
    await waitUntil(() => !!el.shadowRoot!.querySelector('what-this-allows'));
    expect(calls.filter((c) => c.path.endsWith('/preview'))).to.have.length(2);
    expect(calls.filter((c) => c.method === 'PUT')).to.have.length(1);
  });

  it('retires Apply on an unconfirmed invitation and never offers Undo', async () => {
    setNewConsoleForTest(true);
    const calls = stubApi({ 'POST /invitations/reviewed/create': 502 });
    const el = await mount();
    await loaded(el);
    await go(el, 'Next');
    await go(el, 'Next');
    await choose(el, 'Invite email', 'invite@example.com');
    await choose(el, 'Role', 'r-dev');
    await go(el, 'Next');
    await waitUntil(
      () => !(button(el, 'Apply') as HTMLButtonElement)?.disabled
    );
    await go(el, 'Apply');
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Check People'));
    for (const label of ['Apply', 'Retry', 'Undo completed steps', 'Back'])
      expect(button(el, label)).not.to.exist;
    expect(calls.filter((c) => c.path.includes('invitations'))).to.have.length(
      1
    );
    const closed = sinon.spy();
    el.addEventListener('grant-access-closed', closed);
    await go(el, 'Cancel');
    expect(closed.firstCall.args[0].detail.applied).to.equal(false);
  });

  it('cannot switch a pending review to an ordinary invitation', async () => {
    setNewConsoleForTest(true);
    const calls = stubApi();
    const el = await mount();
    await loaded(el);
    await go(el, 'Next');
    await go(el, 'Next');
    await choose(el, 'Invite email', 'invite@example.com');
    await choose(el, 'Role', 'r-dev');
    await go(el, 'Next');
    await waitUntil(
      () => !(button(el, 'Apply') as HTMLButtonElement)?.disabled
    );
    setNewConsoleForTest(false);
    await go(el, 'Apply');
    expect(el.shadowRoot!.textContent).to.include('Access changed');
    expect(calls.some((c) => c.path.includes('invitations'))).to.be.false;
  });

  it('sends the exact invitation scope shown in the shared preview', async () => {
    setNewConsoleForTest(true);
    const calls = stubApi();
    const el = await mount();
    await loaded(el);
    await go(el, 'Next');
    await go(el, 'Next');
    await choose(el, 'Invite email', 'invite@example.com');
    await choose(el, 'Role', 'r-dev');
    await go(el, 'Next');
    await waitUntil(
      () =>
        el.shadowRoot!.querySelector('what-this-allows') &&
        !(button(el, 'Apply') as HTMLButtonElement)?.disabled
    );
    expect(
      calls.find((c) => c.path.endsWith('/samples'))?.body?.invitee
    ).to.deep.equal({ tool_set_id: 'set-1', team_ids: [] });
    await go(el, 'Apply');
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('apply on acceptance')
    );
    expect(
      calls.find((c) => c.path === '/invitations/reviewed/create')?.body
    ).to.deep.include({
      tool_set_id: 'set-1',
    });
    expect(calls.some((c) => c.method === 'PUT')).to.be.false;
  });

  it('clears approval mode after editing a new selection and switching back', async () => {
    stubApi();
    const el = await mount();
    await loaded(el);
    await go(el, 'Next');
    await choose(el, 'Tool set', '+');
    const root = el.shadowRoot!;
    const modes = root.querySelectorAll<HTMLInputElement>(
      'input[name="read-mode"]'
    );
    modes[2].click();
    await el.updateComplete;
    root.querySelectorAll<HTMLInputElement>('.tools input')[1].click();
    await el.updateComplete;
    await choose(el, 'New tool set name', 'Support');
    const scope = () => (el as unknown as { scope: ToolSet }).scope;
    expect(scope().rules).to.have.length(1);
    modes[0].click();
    await el.updateComplete;
    expect(scope().members).to.have.length(1);
    expect(scope().rules).to.deep.equal([]);
    expect(scope().approve_changes).to.equal(false);
    expect(
      withReadMode(
        { ...scope(), approve_changes: true },
        'strict_read_only',
        TOOLS
      ).approve_changes
    ).to.equal(false);
  });

  it('walks the agent journey, shows the secret once with a copyable endpoint', async () => {
    const calls = stubApi();
    const el = await mount();
    const root = el.shadowRoot!;
    await loaded(el);
    root.querySelectorAll<HTMLInputElement>('input[name="path"]')[1].click();
    await el.updateComplete;
    await go(el, 'Next');
    expect(root.textContent).to.contain('excluded');
    expect(
      root.querySelector('[aria-label="Tool decisions"]')!.textContent
    ).to.contain('search');
    await go(el, 'Next');
    expect(root.textContent).to.contain('No model configuration');
    expect(
      (button(el, 'Next') as HTMLButtonElement & { disabled: boolean }).disabled
    ).to.equal(true);
    await choose(el, 'New agent name', 'Helper');
    root
      .querySelector<HTMLInputElement>(
        'fieldset:last-of-type input[type="checkbox"]'
      )!
      .click();
    await el.updateComplete;
    await go(el, 'Next');
    expect(mutations(calls)).to.deep.equal([]);
    expect(root.querySelector('[aria-label="Plan"]')!.textContent).to.contain(
      'Register agent Helper'
    );
    expect(
      root.querySelector('[data-preview="unknown"]')!.textContent
    ).to.contain('unknown');
    await go(el, 'Apply');
    await waitUntil(() => !!root.querySelector('[data-secret]'));
    expect(root.querySelector('[data-secret]')!.textContent).to.equal(SECRET);
    expect(root.textContent).to.contain('/mcp/v1/sets/support');
    expect(JSON.stringify({ ...localStorage })).not.to.contain(SECRET);
    expect(JSON.stringify({ ...sessionStorage })).not.to.contain(SECRET);
    expect(window.location.href).not.to.contain(SECRET);
    await go(el, 'Done');
    expect(root.querySelector('[data-secret]')).to.equal(null);
  });

  it('shows a pending invitation as not active', async () => {
    const calls = stubApi();
    const el = await mount();
    await loaded(el);
    await go(el, 'Next');
    await go(el, 'Next');
    await choose(el, 'Invite email', 'jane.doe@example.com');
    await choose(el, 'Role', 'r-dev');
    expect(el.shadowRoot!.textContent).to.contain('manage own agents');
    await go(el, 'Next');
    await go(el, 'Apply');
    const text = () => el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    await waitUntil(() => text().includes('Invitation pending'));
    expect(text()).to.contain('Not active');
    expect(mutations(calls)).to.deep.equal(['POST /invitations']);
  });

  it('cancels without changing anything', async () => {
    const calls = stubApi();
    const el = await mount();
    const closed = new Promise<CustomEvent>((resolve) =>
      el.addEventListener('grant-access-closed', (e) =>
        resolve(e as CustomEvent)
      )
    );
    await go(el, 'Cancel');
    expect((await closed).detail).to.deep.equal({ applied: false });
    expect(mutations(calls)).to.deep.equal([]);
  });

  it('explains a forbidden caller and offers no way forward', async () => {
    stubApi({ 'GET /tool-sets/callers': 403 });
    const el = await mount();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('account administrator')
    );
    expect(button(el, 'Next')).to.equal(undefined);
  });

  it('hands the documented contract to a registered effective preview', async () => {
    const tag = 'effective-access-preview';
    if (!customElements.get(tag))
      customElements.define(tag, class extends HTMLElement {});
    const calls = stubApi();
    const el = await mount();
    await loaded(el);
    await go(el, 'Next');
    await go(el, 'Next');
    await choose(el, 'Member', 'u-1');
    await choose(el, 'Role', 'r-dev');
    await go(el, 'Next');
    const preview = el.shadowRoot!.querySelector(tag) as HTMLElement &
      Record<string, unknown>;
    expect(preview.subject).to.deep.equal({ kind: 'member', id: 'u-1' });
    expect(preview.toolSetId).to.equal('set-1');
    expect(preview.assign).to.equal(true);
    expect(preview.collapsed).to.equal(true);
    expect(preview.toolId).to.equal('');
    expect(preview.arguments).to.deep.equal({});
  });

  it('compares a fixed member’s saved and proposed checks without applying the plan', async () => {
    setNewConsoleForTest(true);
    try {
      const calls = stubApi();
      const el = await mount();
      await loaded(el);
      await go(el, 'Next');
      await go(el, 'Next');
      await choose(el, 'Member', 'u-1');
      await choose(el, 'Role', 'r-dev');
      await go(el, 'Next');
      await waitUntil(() =>
        el
          .shadowRoot!.querySelector('what-this-allows')
          ?.shadowRoot?.querySelector('effective-access-preview')
      );
      const blocks = el
        .shadowRoot!.querySelector('what-this-allows')!
        .shadowRoot!.querySelectorAll('effective-access-preview');
      expect(blocks.length).to.equal(1);
      const root = blocks[0].shadowRoot!;
      root.querySelector('sl-button')!.click();
      await waitUntil(() => root.querySelector('form'));
      expect(root.querySelector('[aria-label=Who]')).to.equal(null);
      const tool = root.querySelector('select')!;
      tool.value = 'desk/read';
      tool.dispatchEvent(new Event('change'));
      await waitUntil(() => root.querySelector('input[name=item]'));
      const item = root.querySelector<HTMLInputElement>('input[name=item]')!;
      item.value = 'true';
      item.dispatchEvent(new Event('input'));
      root.querySelector('form')!.requestSubmit();
      await waitUntil(() => root.querySelector('.result'));
      const posts = calls.filter((c) => c.method === 'POST');
      expect(posts.map((c) => c.path)).to.deep.equal([
        '/access-bindings/preview',
        '/effective-access/samples',
        '/effective-access/preview',
        '/effective-access/preview',
      ]);
      const checks = posts.slice(2);
      expect(checks.length).to.equal(2);
      for (const check of checks) {
        expect(check.path).to.equal('/effective-access/preview');
        expect(check.body).to.deep.include({
          arguments: { item: 'true' },
          subject: { kind: 'member', id: 'u-1' },
        });
      }
      expect(checks.map((c) => c.body?.tool_set_id)).to.deep.equal([
        'set-1',
        null,
      ]);
      expect(
        [...root.querySelectorAll('[data-outcome]')].map((e) =>
          e.textContent?.trim()
        )
      ).to.deep.equal(['Refused', 'Allowed', 'Refused', 'Held']);
      expect(root.textContent).to.contain('Support review would be asked');
      expect(root.querySelector('a')).to.equal(null);
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('opens from the tool set panel on ?setup=access', async () => {
    stubApi();
    const before = window.location.href;
    window.history.replaceState(null, '', '?setup=access');
    try {
      const el = await fixture<ToolSetsPanel>(
        html`<tool-sets-panel .tools=${TOOLS}></tool-sets-panel>`
      );
      await waitUntil(
        () => !!el.shadowRoot!.querySelector('grant-access-wizard')
      );
    } finally {
      window.history.replaceState(null, '', before);
    }
  });
});

describe('Grant tool set availability', () => {
  afterEach(() => resetConsolePreferencesForTest());

  const disabled = { ...SET, enabled: false };
  const replacement = { ...SET, id: 'set-2', name: 'Reports' };

  // Detached projections keep the directory and preview reads out of these checks.
  function project(frame: string, step: 'scope' | 'details' | 'plan') {
    const wizard = new GrantAccessWizard();
    const root = document.createElement('div');
    setNewConsoleForTest(frame === 'New');
    if (frame === 'New') {
      wizard.session = {
        enabled: true,
        permissions: ['view_tools'],
        cache: new ConsoleReadCache({
          person: 'member',
          effectivePerson: 'member',
          account: 'account',
          scope: 'account',
          accessRevision: '1',
        }),
      };
    }
    wizard.sets = [disabled, replacement];
    wizard.servers = [{ id: 'desk', name: 'Desk' }];
    wizard['step'] = step;
    wizard['draft'] = {
      ...emptyDraft('person', SET.id),
      previousToolSetId: SET.id,
      previousToolSetName: SET.name,
      memberId: 'member',
      roleId: 'role',
    };
    wizard['callers'] = [
      {
        kind: 'users',
        id: 'member',
        user_id: null,
        name: 'Member',
        tool_set_id: SET.id,
      },
    ];
    wizard['roles'] = [
      {
        id: 'role',
        name: 'Viewer',
        description: null,
        is_system_role: true,
        permissions: [],
      },
    ];
    const draw = () => {
      render(wizard.render(), root);
      return root.querySelector('sl-button[variant="primary"]')!;
    };
    return { wizard, root, draw };
  }

  for (const frame of ['Classic', 'New']) {
    it(`keeps disabled and missing drafts blocked without choosing a substitute in ${frame}`, () => {
      const { wizard, root, draw } = project(frame, 'scope');
      const next = draw();
      const select = root.querySelector('select')!;
      expect(select.value).to.equal(SET.id);
      expect(select.selectedOptions[0].disabled).to.be.true;
      expect(select.selectedOptions[0].textContent).to.include('Disabled');
      expect(next.hasAttribute('disabled')).to.be.true;
      expect(select.getAttribute('aria-describedby')).to.equal(
        root.querySelector('.issues')?.id
      );
      expect(root.querySelector('.issues')?.textContent).to.include('disabled');
      expect(root.querySelector('[data-reassign]')?.textContent).to.include(
        SET.name
      );

      wizard.sets = [replacement];
      expect(draw().hasAttribute('disabled')).to.be.true;
      expect(select.value).to.equal('');
      expect(root.querySelector('.issues')?.textContent).to.include(
        'no longer available'
      );
      expect(wizard['draft'].toolSetId).to.equal(SET.id);

      wizard['draft'] = { ...wizard['draft'], toolSetId: replacement.id };
      expect(draw().hasAttribute('disabled')).to.be.false;
      expect(select.value).to.equal(replacement.id);
      expect(select.hasAttribute('aria-describedby')).to.be.false;
      expect(root.querySelector('[data-reassign]')?.textContent)
        .to.include(SET.name)
        .and.include('replaces');
      wizard.sets = [{ ...replacement, enabled: false }];
      expect(draw().hasAttribute('disabled')).to.be.true;
      expect(select.selectedOptions[0].disabled).to.be.true;
    });

    it(`requires an eligible set at details and review in ${frame}`, () => {
      for (const step of ['details', 'plan'] as const) {
        const { wizard, root, draw } = project(frame, step);
        expect(draw().hasAttribute('disabled')).to.be.true;
        expect(root.querySelector('.issues')?.textContent).to.include(
          'disabled'
        );
        wizard.sets = [];
        expect(draw().hasAttribute('disabled')).to.be.true;
        expect(root.querySelector('.issues')?.textContent).to.include(
          'no longer available'
        );
        expect(root.querySelector('[data-reassign]')?.textContent).to.include(
          SET.name
        );
        wizard.sets = [disabled, replacement];
        wizard['draft'] = { ...wizard['draft'], toolSetId: replacement.id };
        const needsReview = frame === 'New' && step === 'plan';
        expect(draw().hasAttribute('disabled')).to.equal(needsReview);
        if (step === 'details') {
          expect(root.querySelector('[data-reassign]')?.textContent)
            .to.include(SET.name)
            .and.include('replaces');
        } else {
          expect(root.querySelector('ol')?.textContent).to.include(
            'replacing their assignment to Support'
          );
        }
      }
    });

    it(`keeps undo available when a partial plan loses its set in ${frame}`, () => {
      const { wizard, draw, root } = project(frame, 'plan');
      wizard['error'] = 'Role unavailable';
      wizard['progress'] = { done: ['scope', 'bind'] };
      const action = draw();
      expect(action.textContent?.trim()).to.equal(
        frame === 'New' ? 'Review again' : 'Retry'
      );
      expect(action.hasAttribute('disabled')).to.be.true;
      expect(root.querySelector('ol')?.textContent).to.include('(done)');
      const undo = root.querySelector('sl-button[variant="danger"]')!;
      expect(undo.textContent?.trim()).to.equal('Undo completed steps');
      expect(undo.hasAttribute('disabled')).to.be.false;
    });

    it(`preserves inline creation and server checks in ${frame}`, () => {
      const { wizard, draw } = project(frame, 'scope');
      wizard.servers = [];
      wizard['draft'] = emptyDraft('person', replacement.id);
      expect(draw().hasAttribute('disabled')).to.equal(frame === 'New');
      wizard['draft'] = emptyDraft('person');
      expect(draw().hasAttribute('disabled')).to.be.true;
      wizard['draft'] = {
        ...wizard['draft'],
        newScope: { ...SET, members: [], include_builtins: true },
      };
      expect(draw().hasAttribute('disabled')).to.be.false;
    });
  }
});
