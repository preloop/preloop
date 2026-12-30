import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { invalidateApiCaches } from '../api';
import { setConsoleSession } from '../console-session';
import { InvitePerson, NO_TOOLS, invitationBody } from './invite-person';
import './invite-person';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import type { Role } from '../types';

const permissions = [
  'invite_users',
  'view_users',
  'view_teams',
  'view_approvals',
];
const profile = { id: 'm', person_id: 'p', account_id: 'a', permissions };
const roles: Role[] = [
  {
    id: 'r-admin',
    name: 'admin',
    description: null,
    is_system_role: true,
    permissions: [],
  },
  {
    id: 'r-exec',
    name: 'executor',
    description: null,
    is_system_role: true,
    permissions: ['view_tools'],
  },
];

const sets = [
  {
    id: 'set-support',
    name: 'Support tools',
    slug: 'support-tools',
    description: 'Refunds and replies',
    enabled: true,
    include_builtins: false,
    members: [{ mcp_server_id: 'srv-1', tool_name: 'refund' }],
    rules: [
      {
        mcp_server_id: 'srv-1',
        tool_name: 'refund',
        decision: 'require_approval',
      },
    ],
    bound_callers: [],
  },
];

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

/** Route the dialog's reads; record writes. */
function stubApi(
  options: {
    rbac?: boolean;
    sendStatus?: number;
    planId?: string;
    delayed?: Promise<Response>;
    emailSent?: boolean;
    mail?: boolean;
    setsStatus?: number;
    canManage?: boolean;
    privateSet?: boolean;
    samples?: unknown[];
    planLimit?: boolean;
  } = {}
) {
  const writes: { url: string; body: unknown }[] = [];
  sinon.stub(window, 'fetch').callsFake(async (input, init) => {
    const url = String(input);
    if (
      init?.method === 'POST' &&
      (url.endsWith('/invitations') ||
        url.endsWith('/invitations/reviewed/create'))
    ) {
      const sent = JSON.parse(String(init.body));
      writes.push({ url, body: sent });
      if (options.delayed) return options.delayed;
      if (options.sendStatus === 402)
        return json(
          {
            detail: {
              code: 'seat_limit_reached',
              plan_id: options.planId ?? 'free',
            },
          },
          402
        );
      return options.sendStatus && options.sendStatus >= 400
        ? json(
            { detail: 'A pending invitation already exists for this email' },
            options.sendStatus
          )
        : json(
            {
              id: 'inv-1',
              account_id: 'a',
              invited_by: 'm',
              scope_digest: 'scope',
              no_tools: !!sent.no_tools,
              tool_set_id: sent.tool_set_id ?? 'empty',
              role_ids: sent.role_ids?.join(',') || null,
              team_ids: sent.team_ids?.join(',') || null,
              workflow_id: sent.workflow_id ?? null,
              email: 'invite@example.com',
              status: 'pending',
              email_sent: options.emailSent ?? true,
              email_error: options.emailSent === false ? 'SMTP refused' : null,
            },
            201
          );
    }
    if (url.endsWith('/invitations/inv-1/link')) {
      writes.push({ url, body: null });
      return json({
        url: 'https://console.example.com/invitations/accept?token=synthetic',
        expires_at: '2026-12-31T00:00:00Z',
      });
    }
    if (url.includes('/resend')) {
      writes.push({ url, body: null });
      return options.delayed ?? json({ email_sent: true });
    }
    if (url.includes('/effective-access/samples'))
      return json({ samples: options.samples ?? [] });
    if (url.includes('/effective-access/choices'))
      return json({
        subjects: [],
        tools: [{ id: 'srv-1/refund', name: 'refund', detail: 'Payments' }],
      });
    if (url.includes('/effective-access/schema'))
      return json({ fields: [], revision: 'schema', additional: false });
    if (url.includes('/effective-access/preview')) {
      writes.push({ url, body: JSON.parse(String(init?.body)) });
      return json({
        scope: 'proposed',
        outcome: 'blocked',
        controlling: {
          key: 'tool_set',
          label: 'Tool set',
          outcome: 'block',
          detail: 'No tools: Outside selection',
        },
        credential: { upstream: { mode: 'pending_signin' } },
        signin: [
          { server_id: 'srv-1', server_name: 'Payments', pending: true },
        ],
        if_signed_in: 'blocked',
        assignments: [],
        stages: [],
        unknowns: [],
        approval_route: null,
      });
    }
    if (url.endsWith('/tools/summary'))
      return json([{ name: 'reply', server: 'Helpdesk', source_id: 'srv-2' }]);
    if (url.endsWith('/mcp-servers'))
      return json([{ id: 'srv-2', name: 'Helpdesk' }]);
    if (url.endsWith('/auth/users/me')) return json(profile);
    if (url.includes('/features'))
      return json({
        features: {
          user_management: true,
          team_management: true,
          rbac: options.rbac ?? true,
          email_delivery: options.mail ?? true,
        },
      });
    if (url.endsWith('/tool-sets/mine'))
      return json({
        can_manage: options.canManage ?? options.setsStatus !== 403,
        assignments: [],
      });
    if (url.includes('/roles'))
      return options.planLimit
        ? json({ detail: { code: 'upgrade_required', feature: 'rbac' } }, 402)
        : json({ roles, total: 2 });
    if (url.includes('/teams'))
      return json({ teams: [{ id: 't-1', name: 'Support' }], total: 1 });
    if (url.includes('/tool-sets'))
      return options.setsStatus
        ? json({ detail: 'Forbidden' }, options.setsStatus)
        : json(
            options.privateSet
              ? [
                  ...sets,
                  { ...sets[0], id: 'own', name: 'Agent own', private: true },
                ]
              : sets
          );
    if (url.includes('/approval-routes'))
      return json([{ id: 'wf-1', name: 'Support review' }]);
    return json({});
  });
  return writes;
}

async function openDialog(): Promise<InvitePerson> {
  const el = await fixture<InvitePerson>(
    html`<invite-person open></invite-person>`
  );
  await waitUntil(() => el.shadowRoot!.querySelector('input[type="email"]'));
  // Choices arrive together; teams render under More options.
  await waitUntil(() => el.shadowRoot!.textContent!.includes('More options'));
  return el;
}

function root(el: InvitePerson): ShadowRoot {
  return el.shadowRoot!;
}

function primary(el: InvitePerson): HTMLElement {
  return root(el).querySelector('sl-button[variant="primary"]')!;
}

async function fillPerson(el: InvitePerson, role = 'Member'): Promise<void> {
  const email = root(el).querySelector<HTMLInputElement>(
    'input[type="email"]'
  )!;
  email.value = 'invite@example.com';
  email.dispatchEvent(new Event('input'));
  const radio = [...root(el).querySelectorAll<HTMLLabelElement>('label.choice')]
    .find((l) => l.textContent!.trim().startsWith(role))!
    .querySelector('input')!;
  radio.click();
  await el.updateComplete;
}

describe('invite-person workflow selection', () => {
  const first = { id: 'first', name: 'First review' };
  const chosen = { id: 'chosen', name: 'Change review' };
  const draft = {
    emails: '',
    roleIds: ['r-exec'],
    teamIds: [],
    person: {
      role: 'approver' as const,
      workflowId: chosen.id,
      toolSet: NO_TOOLS,
    },
  };
  let el: InvitePerson;

  beforeEach(async () => {
    el = await fixture<InvitePerson>(html`<invite-person></invite-person>`);
  });

  function person(): void {
    el['rolesEnforced'] = true;
    el['roles'] = roles;
    el['sets'] = [];
    el['workflows'] = [first, chosen];
  }

  function expectSelection(id: string, label: string): void {
    const select = root(el).querySelector('select')!;
    expect(el['workflowId']).to.equal(id);
    expect(select.value).to.equal(id);
    expect(select.selectedOptions[0]?.label).to.equal(label);
  }

  it('shows the reviewed workflow on the first Person render', async () => {
    person();
    el['restoreChoices'](draft, []);
    await el.updateComplete;
    expect(root(el).querySelector('input[value="approver"]:checked')).to.exist;
    expectSelection(chosen.id, chosen.name);
  });

  for (const via of ['Tools', 'Member']) {
    it(`keeps an explicit workflow when returning via ${via}`, async () => {
      person();
      await el.updateComplete;
      expect(root(el).querySelector('input[name="role"]:checked')).to.be.null;
      const role = (value: string): HTMLInputElement =>
        root(el).querySelector(`input[value="${value}"]`)!;
      role('approver').click();
      await el.updateComplete;
      expectSelection('', 'Choose a route');
      const select = root(el).querySelector('select')!;
      select.value = chosen.id;
      select.dispatchEvent(new Event('change'));
      await el.updateComplete;
      expectSelection(chosen.id, chosen.name);

      if (via === 'Tools') el['step'] = 1;
      else role('member').click();
      await el.updateComplete;
      expect(root(el).querySelector('select')).to.be.null;
      if (via === 'Tools') el['step'] = 0;
      else role('approver').click();
      await el.updateComplete;
      expectSelection(chosen.id, chosen.name);
    });
  }

  it('tracks the ID as options arrive, move and disappear', async () => {
    person();
    el['restoreChoices'](draft, []);
    el['workflows'] = [];
    await el.updateComplete;
    const select = root(el).querySelector('select')!;
    expect(select.value).to.equal('');
    el['workflows'] = [first, chosen];
    await el.updateComplete;
    expectSelection(chosen.id, chosen.name);
    el['workflows'] = [chosen, first];
    await el.updateComplete;
    expectSelection(chosen.id, chosen.name);
    el['workflows'] = [first];
    await el.updateComplete;
    expect(select.value).to.equal('');
    expect(select.selectedOptions[0]?.label).to.equal('Choose a route');
  });

  for (const missing of ['role', 'workflow']) {
    it(`requires review when the saved ${missing} is unavailable`, async () => {
      person();
      if (missing === 'workflow') el['workflows'] = [first];
      el['restoreChoices'](
        missing === 'role' ? { ...draft, roleIds: ['other'] } : draft,
        []
      );
      await el.updateComplete;
      expect(root(el).querySelector('[role="alert"]')?.textContent).to.contain(
        'Access choices changed'
      );
      expect(root(el).querySelector('input[name="role"]:checked')).to.be.null;
      expect(root(el).querySelector('select')).to.be.null;
      expect(el['workflowId']).to.equal('');
    });
  }
});

describe('invite-person', () => {
  beforeEach(() => {
    setConsoleSession({
      enabled: true,
      permissions,
      cache: new ConsoleReadCache({
        account: 'a',
        person: 'p',
        effectivePerson: 'm',
        scope: 'account',
        accessRevision: 'one',
      }),
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('names the plan limit instead of blaming roles', async () => {
    localStorage.setItem('accessToken', 'inert');
    stubApi({ planLimit: true });
    const el = await fixture<InvitePerson>(
      html`<invite-person open></invite-person>`
    );
    await waitUntil(() => root(el).querySelector('[role=alert]'));
    const body = root(el).textContent!.replace(/\s+/g, ' ');
    expect(body).to.include('The Team plan adds members and roles.');
    expect(body).not.to.include('account admin');
    expect(body).not.to.include('Retry');
    expect(root(el).querySelector('sl-button[href$="/settings/plan"]')).to
      .exist;
  });

  it('does not infer agent access from an admin name or missing permissions', async () => {
    localStorage.setItem('accessToken', 'local');
    stubApi();
    const el = await openDialog();
    await fillPerson(el, 'Admin');
    expect(el.roleLimit).to.equal('This role cannot connect agents.');
  });

  it('explains access before selection and offers Developer for own agents', async () => {
    localStorage.setItem('accessToken', 'local');
    stubApi();
    const el = await openDialog();
    const developer = {
      ...roles[1]!,
      name: 'developer',
      id: 'r-dev',
      permissions: ['manage_own_agents'],
    };
    el['roles'] = [...roles, developer];
    el.requestUpdate();
    await el.updateComplete;
    expect(root(el).querySelector('input[name="role"]:checked')).to.be.null;
    const meaning = (role: string): string =>
      root(el)
        .querySelector(`input[value="${role}"]`)!
        .closest('label')!
        .querySelector('small')!.textContent!;
    expect(meaning('developer')).to.include('manages their own agents');
    expect(meaning('developer')).to.include(
      'Cannot run flows or decide approvals'
    );
    expect(meaning('member')).to.include('Executor');
    expect(meaning('member')).to.include('runs flows, views costs');
    expect(meaning('member')).to.include(
      'decide requests routed to them or their team'
    );
    expect(meaning('member')).to.include('no people or teams are named');
    expect(meaning('approver')).to.include(
      'Same Executor permissions as Member'
    );
    expect(meaning('approver')).to.include('selected approval route');
    await fillPerson(el, 'Developer');
    expect(el.roleLimit).to.equal('');
    expect(
      invitationBody({
        email: 'dev@example.com',
        role: 'developer',
        roles: [...roles, developer],
        rolesEnforced: true,
        teamIds: [],
        toolSet: NO_TOOLS,
        workflowId: '',
      }).role_ids
    ).to.deep.equal(['r-dev']);
  });

  it('never selects a custom namesake as a system role', () => {
    const custom = { ...roles[1]!, id: 'custom', is_system_role: false };
    const draft = {
      email: 'member@example.com',
      role: 'member' as const,
      rolesEnforced: true,
      teamIds: [],
      toolSet: NO_TOOLS,
      workflowId: '',
    };
    expect(
      invitationBody({ ...draft, roles: [custom, ...roles] }).role_ids
    ).to.deep.equal(['r-exec']);
    expect(() => invitationBody({ ...draft, roles: [custom] })).to.throw(
      'requires a role'
    );
  });

  it('builds the exact invitation body from labels', () => {
    expect(
      invitationBody({
        email: ' invite@example.com ',
        role: 'approver',
        roles,
        rolesEnforced: true,
        toolSet: 'set-support',
        workflowId: 'wf-1',
        teamIds: ['t-1'],
      })
    ).to.deep.equal({
      email: 'invite@example.com',
      team_ids: ['t-1'],
      role_ids: ['r-exec'],
      tool_set_id: 'set-support',
      workflow_id: 'wf-1',
    });
    const none = invitationBody({
      email: 'a@example.com',
      role: 'admin',
      roles,
      rolesEnforced: true,
      toolSet: NO_TOOLS,
      workflowId: 'wf-1',
      teamIds: [],
    });
    expect(none).to.include({ no_tools: true });
    expect(none).to.deep.include({ role_ids: ['r-admin'] });
    // A workflow only travels with the Approver label.
    expect(none).to.not.have.property('workflow_id');
    // Without role controls no role is promised.
    expect(
      invitationBody({
        email: 'a@example.com',
        role: 'member',
        roles,
        rolesEnforced: false,
        toolSet: 'set-support',
        workflowId: '',
        teamIds: [],
      })
    ).to.not.have.property('role_ids');
  });

  it('tests No tools with proposed teams and never promotes sign-in above refusal', async () => {
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'test');
    try {
      const calls = stubApi();
      const el = await openDialog();
      await fillPerson(el);
      root(el).querySelector<HTMLInputElement>('input[type=checkbox]')!.click();
      primary(el).click();
      await el.updateComplete;
      const sets =
        root(el).querySelectorAll<HTMLInputElement>('input[name=set]');
      sets[sets.length - 1].click();
      await el.updateComplete;
      primary(el).click();
      await waitUntil(
        () =>
          !!root(el)
            .querySelector('what-this-allows')
            ?.shadowRoot?.querySelector('effective-access-preview')
      );
      const sample = root(el)
        .querySelector('what-this-allows')!
        .shadowRoot!.querySelector('effective-access-preview')!;
      const body = sample.shadowRoot!;
      body.querySelector('sl-button')!.click();
      await waitUntil(() => body.querySelector('form'));
      const tool = body.querySelector('select')!;
      tool.value = 'srv-1/refund';
      tool.dispatchEvent(new Event('change'));
      await sample.updateComplete;
      await waitUntil(
        () =>
          !body
            .querySelector('sl-button[type=submit]')
            ?.hasAttribute('disabled')
      );
      body.querySelector('form')!.requestSubmit();
      await waitUntil(() => body.querySelector('.result'));
      expect(calls.length).to.equal(1);
      expect(calls[0].url).to.match(/effective-access\/preview$/);
      expect(calls[0].body).to.deep.include({
        subject: { kind: 'invitee', id: 'new' },
        invitee: { no_tools: true, team_ids: ['t-1'] },
        arguments: {},
      });
      expect(JSON.stringify(calls[0].body)).not.to.include('@');
      expect(body.querySelectorAll('[data-outcome]')).to.have.length(1);
      expect(body.textContent).to.contain('Refused');
      expect(body.textContent).not.to.contain('signs in');
      expect(body.textContent).not.to.contain('Saved access');
      expect(primary(el).textContent?.trim()).to.equal('Send invite');
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  async function review(): Promise<InvitePerson> {
    localStorage.setItem('accessToken', 'local');
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    root(el).querySelector<HTMLInputElement>('input[name="set"]')!.click();
    primary(el).click();
    await el.updateComplete;
    await waitUntil(() => !primary(el).hasAttribute('disabled'));
    return el;
  }

  it('never offers a person the private selection of an agent', async () => {
    stubApi({ privateSet: true });
    localStorage.setItem('accessToken', 'local');
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Support tools');
    expect(root(el).textContent).not.to.contain('Agent own');
  });

  it('does not send an invitation the review says is refused', async () => {
    const stage = {
      key: 'private_selection',
      label: 'Tool set',
      outcome: 'block',
      detail: 'This tool selection belongs to one agent',
    };
    // Reached through a team, which no list on this page can filter.
    const writes = stubApi({
      samples: [
        {
          tool_id: 'srv-1/refund',
          tool_name: 'refund',
          server_name: 'Payments',
          arguments: {},
          preview: {
            scope: 'proposed',
            outcome: 'blocked',
            controlling: stage,
            stages: [stage],
            assignments: [],
            credential: {},
            unknowns: [],
            signin: [],
            approval_route: null,
          },
        },
      ],
    });
    localStorage.setItem('accessToken', 'local');
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    root(el).querySelector<HTMLInputElement>('input[name="set"]')!.click();
    primary(el).click();
    await el.updateComplete;
    await waitUntil(() =>
      root(el).textContent!.includes('belongs to one agent')
    );
    expect(root(el).textContent).to.contain('Go back');
    expect(primary(el).hasAttribute('disabled')).to.be.true;
    await el.send();
    expect(writes).to.be.empty;
  });

  it('offers plan changes instead of a second trial on a paid plan', async () => {
    stubApi({ sendStatus: 402, planId: 'pro' });
    const el = await review();
    await el.send();
    await el.updateComplete;
    expect(root(el).querySelector('.error a')?.getAttribute('href')).to.contain(
      '/plan'
    );
    expect(root(el).textContent).not.to.include('Start Team trial');
  });
  for (const status of [402, 503]) {
    it(`requires explicit retry after refusal and stops on uncertainty (${status})`, async () => {
      const writes = stubApi({ sendStatus: status });
      const el = await review();
      await el.send();
      await el.updateComplete;
      expect(root(el).textContent).to.include('Step 3 of 4');
      expect(writes.length).to.equal(1);
      if (status === 402) {
        expect(root(el).textContent).to.include('Ask a billing manager');
        expect(root(el).activeElement?.getAttribute('role')).to.equal('alert');
      } else expect(root(el).textContent).to.include('Check People');
      await el.send();
      expect(writes.length).to.equal(status === 402 ? 2 : 1);
      if (status === 402) expect(writes[1]).to.deep.equal(writes[0]);
    });
  }

  it('never falls back to an ordinary invitation when set authority changes', async () => {
    const options = { canManage: true, sendStatus: 403 };
    const writes = stubApi(options);
    const el = await review();
    options.canManage = false;
    await el.send();
    expect(writes).to.be.empty;
    expect(root(el).textContent).to.include('must review the tool access');
  });

  it('never falls back to an ordinary invitation when review is unavailable', async () => {
    const writes = stubApi({
      delayed: Promise.resolve(json({ detail: 'Not Found' }, 404)),
    });
    const el = await review();
    await el.send();
    expect(root(el).textContent).to.include('reviewed access are unavailable');
    expect(root(el).textContent).not.to.include('Awaiting acceptance');
    expect(writes.map((w) => w.url)).to.deep.equal([
      '/api/v1/invitations/reviewed/create',
    ]);
  });

  for (const problem of [
    'HTML',
    'legacy receipt',
    'different set',
    'different workflow',
    'different role',
  ]) {
    it(`keeps an ambiguous ${problem} response out of Verify and blocks a second send`, async () => {
      const partial = {
        id: 'pending',
        email: 'invite@example.com',
        status: 'pending',
        email_sent: true,
      };
      const reply =
        problem === 'HTML'
          ? new Response('<html></html>')
          : json(
              problem === 'legacy receipt'
                ? partial
                : {
                    ...partial,
                    scope_digest: 'scope',
                    no_tools: false,
                    team_ids: null,
                    tool_set_id:
                      problem === 'different set' ? 'other' : 'set-support',
                    workflow_id:
                      problem === 'different workflow' ? 'other' : null,
                    role_ids: problem === 'different role' ? 'other' : 'r-exec',
                  },
              201
            );
      const writes = stubApi({ delayed: Promise.resolve(reply) });
      const el = await review();
      const sent = sinon.spy();
      el.addEventListener('invite-person-sent', sent);
      await el.send();
      await el.send();
      expect(writes).to.have.length(1);
      expect(sent.called).to.be.false;
      expect(root(el).textContent).to.include('Check People');
    });
  }

  for (const action of ['send', 'resend'] as const) {
    it(`blocks hidden ${action} and ignores the last opening's reply`, async () => {
      let finish!: (response: Response) => void;
      const writes = stubApi({
        delayed: new Promise<Response>((resolve) => (finish = resolve)),
      });
      const el = await review();
      if (action === 'resend')
        el['sent'] = {
          id: 'existing',
          email: 'member@example.com',
          status: 'pending',
          email_sent: false,
        };
      el.hidden = true;
      await el[action]();
      expect(writes.length).to.equal(0);
      el.hidden = false;
      const pending = el[action]();
      await waitUntil(() => writes.length === 1);
      el.open = false;
      await el.updateComplete;
      el.open = true;
      await el.updateComplete;
      finish(json({ detail: 'Previous refusal' }, 400));
      await pending;
      expect(el['sending']).to.equal(false);
      expect(el['sent']).to.equal(null);
      expect(el['email']).to.equal('');
      expect(el['sendError']).to.equal('');
      expect(writes.length).to.equal(1);
    });
  }

  it('walks Person, Tools, Review and Verify with one primary each', async () => {
    localStorage.setItem('accessToken', 'test');
    const writes = stubApi();
    const el = await openDialog();
    expect(root(el).textContent).to.contain('Step 1 of 4');
    expect(
      root(el).querySelectorAll('sl-button[variant="primary"]').length
    ).to.equal(1);
    expect(root(el).textContent).to.contain('Billing depends on owner rights.');

    primary(el).click();
    await el.updateComplete;
    expect(root(el).querySelector('[role="alert"]')!.textContent).to.contain(
      'Enter a valid address.'
    );

    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Step 2 of 4');
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Choose a tool set or No tools.');

    root(el).querySelector<HTMLInputElement>('input[name="set"]')!.click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('refund on Payments');
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Step 3 of 4');
    expect(primary(el).textContent!.trim()).to.equal('Send invite');
    await waitUntil(() => !primary(el).hasAttribute('disabled'));

    primary(el).click();
    await waitUntil(() => root(el).textContent!.includes('Step 4 of 4'));
    expect(writes[0]!.url).to.equal('/api/v1/invitations/reviewed/create');
    expect(writes[0]!.body).to.deep.equal({
      email: 'invite@example.com',
      team_ids: [],
      role_ids: ['r-exec'],
      tool_set_id: 'set-support',
    });
    expect(root(el).textContent).to.contain('Awaiting acceptance');
    // Delivery is never reported as verified access.
    expect(root(el).textContent).to.contain('Delivery is not access');
  });

  it('creates a tool set in place and returns with it selected (#3356)', async () => {
    localStorage.setItem('accessToken', 'test');
    const writes = stubApi();
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Step 2 of 4');
    root(el).querySelector<HTMLElement>('[data-create-set]')!.click();
    await waitUntil(
      () => root(el).querySelector('tool-sets-panel'),
      'the tool set editor opens inside the invite'
    );
    const editor = root(el).querySelector('tool-sets-panel');
    expect(editor!.hasAttribute('create-only')).to.be.true;
    expect(root(el).textContent).to.contain('Step 2 of 4');
    const created = {
      ...sets[0],
      id: 'set-helpdesk',
      name: 'Helpdesk replies',
      slug: 'helpdesk-replies',
      members: [{ mcp_server_id: 'srv-2', tool_name: 'reply' }],
      rules: [],
    };
    editor!.dispatchEvent(
      new CustomEvent('tool-set-created', { detail: created })
    );
    await el.updateComplete;
    expect(root(el).querySelector('tool-sets-panel')).not.to.exist;
    const chosen = [
      ...root(el).querySelectorAll<HTMLLabelElement>('label.choice'),
    ].find((label) => label.textContent!.includes('Helpdesk replies'))!;
    expect(chosen.querySelector('input')!.checked).to.be.true;
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Step 3 of 4');
    await waitUntil(() => !primary(el).hasAttribute('disabled'));
    primary(el).click();
    await waitUntil(() => root(el).textContent!.includes('Step 4 of 4'));
    const sent = writes.find((w) => w.url.endsWith('/reviewed/create'))!;
    expect((sent.body as { tool_set_id: string }).tool_set_id).to.equal(
      'set-helpdesk'
    );
  });

  it('keeps the draft when the in-place tool set is cancelled (#3356)', async () => {
    localStorage.setItem('accessToken', 'test');
    stubApi();
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    root(el).querySelector<HTMLInputElement>('input[name="set"]')!.click();
    root(el).querySelector<HTMLElement>('[data-create-set]')!.click();
    await waitUntil(() => root(el).querySelector('tool-sets-panel'));
    const editor = root(el).querySelector('tool-sets-panel');
    editor!.dispatchEvent(new CustomEvent('tool-set-cancel'));
    await waitUntil(() => !root(el).querySelector('tool-sets-panel'));
    expect(el['toolSet']).to.equal('set-support');
    expect(el['email']).to.equal('invite@example.com');
  });

  it('lets a delegated inviter send a plain invitation without planning tools', async () => {
    localStorage.setItem('accessToken', 'test');
    const writes = stubApi({ setsStatus: 403 });
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Step 2 of 4');
    expect(root(el).textContent).to.contain('No tool set is planned');
    expect(root(el).querySelector('input[name="set"]')).to.equal(null);
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Step 3 of 4');
    // No preview of access the inviter cannot plan.
    expect(root(el).querySelector('what-this-allows')).to.equal(null);
    expect(primary(el).hasAttribute('disabled')).to.be.false;
    primary(el).click();
    await waitUntil(() => root(el).textContent!.includes('Step 4 of 4'));
    const reads = (window.fetch as sinon.SinonStub)
      .getCalls()
      .map((c) => String(c.args[0]));
    expect(reads.some((u) => u.includes('/effective-access/'))).to.be.false;
    expect(writes[0]!.url).to.equal('/api/v1/invitations');
    expect(writes).to.have.length(1);
    expect(writes[0]!.body).to.deep.equal({
      email: 'invite@example.com',
      team_ids: [],
      role_ids: ['r-exec'],
    });
  });

  it('re-checks tool-set authority on reopen and never keeps plain mode', async () => {
    localStorage.setItem('accessToken', 'test');
    stubApi({ setsStatus: 403 });
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('No tool set is planned');
    // The role gains tool-set authority while the dialog is closed.
    el.open = false;
    await el.updateComplete;
    (window.fetch as sinon.SinonStub).restore();
    stubApi();
    el.open = true;
    await el.updateComplete;
    await waitUntil(() => root(el).textContent!.includes('More options'));
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    await waitUntil(() => root(el).querySelector('input[name="set"]'));
    expect(root(el).textContent).not.to.contain('No tool set is planned');
    // Without a choice the step still refuses to continue.
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('Choose a tool set or No tools.');
  });

  it('does not let a later handoff inherit plain mode', async () => {
    localStorage.setItem('accessToken', 'test');
    const writes = stubApi({ setsStatus: 403 });
    const el = await openDialog();
    el.handoffStep = 'agents';
    await el.updateComplete;
    await waitUntil(() =>
      root(el).textContent!.includes('You cannot send an invitation here')
    );
    expect(writes).to.have.length(0);
  });

  it('asks an admin to invite approvers when tools cannot be planned', async () => {
    localStorage.setItem('accessToken', 'test');
    stubApi({ setsStatus: 403 });
    const el = await openDialog();
    await fillPerson(el, 'Approver');
    primary(el).click();
    await el.updateComplete;
    expect(root(el).querySelector('[role="alert"]')!.textContent).to.contain(
      'An account admin invites approvers.'
    );
    expect(root(el).textContent).to.contain('Step 1 of 4');
  });

  it('requires a workflow for Approver', async () => {
    localStorage.setItem('accessToken', 'test');
    stubApi();
    const el = await openDialog();
    await fillPerson(el, 'Approver');
    expect(root(el).querySelector('select')).to.not.equal(null);
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain(
      'Choose the route this approver decides for.'
    );
  });

  it('offers a direct user when the server cannot send email', async () => {
    localStorage.setItem('accessToken', 'test');
    invalidateApiCaches();
    permissions.push('manage_users');
    stubApi({ mail: false });
    const el = await openDialog();
    await waitUntil(() =>
      root(el).querySelector('[data-testid=invite-direct]')
    );
    const link = root(el).querySelector<HTMLAnchorElement>(
      '[data-testid=invite-direct] a'
    )!;
    expect(link.getAttribute('href')).to.equal('/console/people?dialog=create');
    await fillPerson(el);
    const drafts: unknown[] = [];
    el.addEventListener('invite-create-direct', (e) => {
      drafts.push((e as CustomEvent).detail);
      e.preventDefault();
    });
    link.click();
    expect(drafts).to.deep.equal([{ email: 'invite@example.com' }]);
    permissions.pop();
    invalidateApiCaches();
  });

  it('ends with a link to share when the server cannot send email', async () => {
    localStorage.setItem('accessToken', 'test');
    invalidateApiCaches();
    permissions.push('manage_users');
    const writes = stubApi({ mail: false, emailSent: false });
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    root(el).querySelector<HTMLInputElement>('input[name="set"]')!.click();
    await el.updateComplete;
    primary(el).click();
    await waitUntil(
      () =>
        primary(el).textContent!.trim() === 'Create invitation' &&
        !primary(el).hasAttribute('disabled')
    );
    primary(el).click();
    await waitUntil(() => root(el).querySelector('invitation-link'));
    expect(root(el).textContent).to.contain('share the link yourself');
    expect(root(el).textContent).not.to.contain('Retry delivery');
    const share = root(el).querySelector('invitation-link')!;
    await share.updateComplete;
    // The link is a credential: nothing asks for it before the person does.
    expect(writes.some((w) => w.url.endsWith('/link'))).to.equal(false);
    share.shadowRoot!.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => share.shadowRoot!.querySelector('input'));
    expect(share.shadowRoot!.querySelector('input')!.value).to.equal(
      'https://console.example.com/invitations/accept?token=synthetic'
    );
    const drafts: unknown[] = [];
    el.addEventListener('invite-create-direct', (e) => {
      drafts.push((e as CustomEvent).detail);
      e.preventDefault();
    });
    root(el)
      .querySelector<HTMLAnchorElement>('[data-testid=invite-direct] a')!
      .click();
    expect(drafts).to.deep.equal([
      {
        email: 'invite@example.com',
        invitation: { id: 'inv-1', access: 'Member · Support tools' },
      },
    ]);
    permissions.pop();
    invalidateApiCaches();
  });

  it('retries delivery against the same invitation', async () => {
    localStorage.setItem('accessToken', 'test');
    const writes = stubApi({ emailSent: false });
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    root(el).querySelector<HTMLInputElement>('input[name="set"]')!.click();
    await el.updateComplete;
    primary(el).click();
    await waitUntil(
      () =>
        primary(el).textContent!.trim() === 'Send invite' &&
        !primary(el).hasAttribute('disabled')
    );
    primary(el).click();
    await waitUntil(() => root(el).textContent!.includes('SMTP refused'));
    const retry = [...root(el).querySelectorAll('sl-button')].find((b) =>
      b.textContent!.includes('Retry delivery')
    )!;
    retry.click();
    await waitUntil(() =>
      writes.some((w) => w.url.endsWith('/invitations/inv-1/resend'))
    );
    expect(
      writes.filter((w) => w.url.endsWith('/invitations/reviewed/create'))
        .length
    ).to.equal(1);
  });

  it('keeps the draft and reports a rejected send', async () => {
    localStorage.setItem('accessToken', 'test');
    stubApi({ sendStatus: 400 });
    const el = await openDialog();
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    root(el).querySelector<HTMLInputElement>('input[name="set"]')!.click();
    await el.updateComplete;
    primary(el).click();
    await waitUntil(
      () =>
        primary(el).textContent!.trim() === 'Send invite' &&
        !primary(el).hasAttribute('disabled')
    );
    primary(el).click();
    await waitUntil(() =>
      root(el).textContent!.includes('A pending invitation already exists')
    );
    expect(root(el).textContent).to.contain('Step 3 of 4');
  });

  it('explains missing role controls instead of promising a limited role', async () => {
    localStorage.setItem('accessToken', 'test');
    stubApi({ rbac: false });
    const el = await openDialog();
    expect(root(el).textContent).to.contain(
      'This account has no role controls'
    );
  });

  it('shows the error state with a retry when choices fail to load', async () => {
    localStorage.setItem('accessToken', 'test');
    stubApi({ setsStatus: 500 });
    const el = await fixture<InvitePerson>(
      html`<invite-person open></invite-person>`
    );
    await waitUntil(() =>
      root(el).textContent!.includes(
        'Could not load available roles and tool sets.'
      )
    );
  });

  it('blocks an ineligible role and never repeats an uncertain handoff send', async () => {
    localStorage.setItem('accessToken', 'test');
    const writes = stubApi({ sendStatus: 503 });
    const el = await openDialog();
    el.handoffStep = 'agents';
    el.handoffPermission = 'manage_agents';
    await fillPerson(el);
    primary(el).click();
    await el.updateComplete;
    expect(root(el).textContent).to.contain('This person needs more access');
    el.handoffPermission = 'view_tools';
    primary(el).click();
    await el.updateComplete;
    root(el).querySelector<HTMLInputElement>('input[name="set"]')!.click();
    await el.updateComplete;
    primary(el).click();
    await waitUntil(
      () =>
        primary(el).textContent!.trim() === 'Send invite' &&
        !primary(el).hasAttribute('disabled')
    );
    const sent = sinon.spy();
    el.addEventListener('invite-person-sent', sent);
    primary(el).click();
    await waitUntil(() => root(el).textContent!.includes('Check People'));
    await el.send();
    expect(sent.called).to.be.false;
    expect(writes.length).to.equal(1);
  });
});
