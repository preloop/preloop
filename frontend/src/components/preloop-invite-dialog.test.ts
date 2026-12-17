import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../api';
import { takeInviteDraft } from './invitation-checkout';
import './preloop-invite-dialog';
import type { PreloopInviteDialog } from './preloop-invite-dialog';

describe('PreloopInviteDialog', () => {
  let fetchStub: sinon.SinonStub;

  function json(data: unknown, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  function createFetchStub(
    opts: {
      failFor?: string[];
      refusal?: object;
      rbac?: boolean;
      rolesFail?: boolean;
      unsent?: Record<string, string>;
    } = {}
  ) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        if (url.endsWith('/auth/users/me'))
          return json({ id: 'owner', account_id: 'one' });
        if (url.includes('/billing/create-checkout-session'))
          return json({ detail: 'Retry checkout later.' }, 503);
        if (url.includes('/api/v1/features')) {
          return json({ features: { rbac: opts.rbac !== false } });
        }
        if (url.includes('/api/v1/teams')) {
          return json({ teams: [], total: 0 });
        }
        if (url.includes('/api/v1/roles')) {
          if (opts.rolesFail) return json({}, 503);
          return json({
            roles: [
              {
                id: 'role-1',
                name: 'team_admin',
                is_system_role: false,
                permissions: ['create_flows'],
              },
            ],
          });
        }
        if (url.includes('/api/v1/invitations') && method === 'POST') {
          const body = JSON.parse(String(init?.body || '{}'));
          if (opts.refusal) return json({ detail: opts.refusal }, 402);
          if (opts.failFor?.includes(body.email)) {
            return json({ detail: 'User is already a member' }, 400);
          }
          const reason = opts.unsent?.[body.email];
          return json({
            id: `inv-${body.email}`,
            email: body.email,
            email_sent: reason === undefined,
            email_error: reason ?? null,
          });
        }
        return json({ detail: `Unhandled: ${method} ${url}` }, 500);
      });
  }

  const posts = () =>
    fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]).includes('/api/v1/invitations') &&
          call.args[1]?.method === 'POST'
      )
      .map((call) => JSON.parse(String(call.args[1].body)).email);

  async function mount(): Promise<PreloopInviteDialog> {
    const element = await fixture<PreloopInviteDialog>(
      html`<preloop-invite-dialog open></preloop-invite-dialog>`
    );
    await waitUntil(() => (element as any).roles.length === 1, 'roles load');
    await element.updateComplete;
    return element;
  }

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });

  afterEach(() => {
    fetchStub?.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  // protects=an admin learns the invitation exists but its email did not go
  it('uses the Find address for one opening and leaves roles unselected', async () => {
    fetchStub = createFetchStub();
    const dialog = await fixture<PreloopInviteDialog>(
      html`<preloop-invite-dialog
        open
        .initialEmail=${'One@example.com'}
      ></preloop-invite-dialog>`
    );
    await waitUntil(() => dialog['roles'].length === 1);
    const email = () => dialog.shadowRoot!.querySelector('sl-textarea')!.value;
    expect(email()).to.equal('One@example.com');
    expect(dialog['selectedRoleIds']).to.eql([]);
    dialog.open = false;
    await dialog.updateComplete;
    dialog.initialEmail = '';
    dialog.open = true;
    await dialog.updateComplete;
    expect(email()).to.equal('');
    expect(posts()).to.be.empty;
  });

  // protects=the host's "keep open" signal and a clean reopen; fails_when=
  // partial is false for unsent email or the warning survives a close by the
  // host setting open=false; no_claim=server stubbed.
  it('asks the host to stay open and forgets the warning once closed', async () => {
    fetchStub = createFetchStub({
      unsent: {
        'jane@example.com': 'The mail server did not accept the message.',
      },
    });
    const element = await mount();
    const events: CustomEvent[] = [];
    element.addEventListener('invitations-sent', (e) =>
      events.push(e as CustomEvent)
    );
    (element as any).emailsText = 'jane@example.com';
    (element as any).selectedRoleIds = ['role-1'];
    await element.handleSendInvitations();
    expect(events[0].detail.partial).to.equal(true);
    element.open = false;
    await element.updateComplete;
    element.open = true;
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('sl-alert[variant="warning"]')).to
      .not.exist;
  });

  // out; fails_when=dialog shows "Sent" and auto-closes; no_claim=server stubbed.
  it('warns when an invitation is created but its email was not sent', async () => {
    const reason =
      'The mail server does not offer STARTTLS; set SMTP_SECURITY to match it.';
    fetchStub = createFetchStub({ unsent: { 'jane@example.com': reason } });
    const element = await mount();
    (element as any).emailsText = 'jane@example.com\njohn@example.com';
    (element as any).selectedRoleIds = ['role-1'];
    await element.handleSendInvitations();
    await element.updateComplete;
    const warning = element.shadowRoot!.querySelector(
      'sl-alert[variant="warning"]'
    );
    expect(warning, 'warning alert').to.exist;
    expect(warning!.textContent).to.contain('jane@example.com');
    expect(warning!.textContent).to.contain(reason);
    expect(warning!.textContent).to.contain('not sent');
    expect(warning!.textContent).not.to.contain('john@example.com');
    await new Promise((resolve) => setTimeout(resolve, 1700));
    expect(element.open, 'stays open so the warning can be read').to.equal(
      true
    );
  });

  it('reads teams and roles when it first opens, not while closed', async () => {
    fetchStub = createFetchStub();
    const element = await fixture<PreloopInviteDialog>(
      html`<preloop-invite-dialog></preloop-invite-dialog>`
    );
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.includes('/teams') || url.includes('/roles')),
      'closed dialog'
    ).to.deep.equal([]);

    element.open = true;
    await waitUntil(() => (element as any).roles.length === 1, 'roles load');
    element.open = false;
    await element.updateComplete;
    element.open = true;
    await element.updateComplete;
    const lists = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/teams') || url.includes('/roles'));
    expect(lists).to.have.length(2);
  });

  it('invites in OSS without a role request and offers a role upgrade', async () => {
    fetchStub = createFetchStub({ rbac: false });
    const element = await fixture<PreloopInviteDialog>(
      html`<preloop-invite-dialog open></preloop-invite-dialog>`
    );
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/api/v1/roles'))
    ).to.equal(false);
    expect(element.shadowRoot!.querySelector('.role-list')).to.equal(null);
    const upgrade = sinon.spy();
    window.addEventListener('show-upgrade-modal', upgrade);
    try {
      (
        element.shadowRoot!.querySelector(
          '[data-testid="upgrade-invitation-roles"]'
        ) as HTMLElement
      ).click();
      expect(upgrade.calledOnce).to.equal(true);
      expect(upgrade.firstCall.args[0].detail.feature).to.equal('rbac');
    } finally {
      window.removeEventListener('show-upgrade-modal', upgrade);
    }
    (element as any).emailsText = 'jane@example.com';
    await element.handleSendInvitations();
    expect(posts()).to.deep.equal(['jane@example.com']);
    const post = fetchStub
      .getCalls()
      .find((call) => call.args[1]?.method === 'POST')!;
    expect(JSON.parse(String(post.args[1].body))).not.to.have.property(
      'role_ids'
    );
  });

  it('keeps sending disabled when the role catalogue fails', async () => {
    fetchStub = createFetchStub({ rolesFail: true });
    const element = await fixture<PreloopInviteDialog>(
      html`<preloop-invite-dialog open></preloop-invite-dialog>`
    );
    await waitUntil(() => element.shadowRoot!.querySelector('[role="alert"]'));
    expect(
      element
        .shadowRoot!.querySelector('sl-button[variant="primary"]')
        ?.hasAttribute('disabled')
    ).to.equal(true);
    await element.handleSendInvitations();
    expect(posts()).to.deep.equal([]);
  });

  it('sends each address with the checked custom role and forgets access on close', async () => {
    fetchStub = createFetchStub();
    const element = await mount();
    const root = element.shadowRoot!;
    const box = root.querySelector<HTMLInputElement>('sl-checkbox')!;
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    const field = root.querySelector<HTMLTextAreaElement>('sl-textarea')!;
    field.value = 'first@example.com, second@example.com';
    field.dispatchEvent(new Event('sl-input'));
    await element.handleSendInvitations();
    const payloads = fetchStub
      .getCalls()
      .filter((call) => call.args[1]?.method === 'POST')
      .map((call) => JSON.parse(call.args[1].body));
    expect(payloads).to.deep.equal([
      { email: 'first@example.com', role_ids: ['role-1'] },
      { email: 'second@example.com', role_ids: ['role-1'] },
    ]);
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    element.open = false;
    await element.updateComplete;
    expect(box.checked).to.equal(false);
  });

  it('labels roles by their display names', async () => {
    fetchStub = createFetchStub();
    const element = await mount();
    const option = element.shadowRoot!.querySelector('.role-name');
    expect(option?.textContent?.trim()).to.equal('Team admin');
  });

  it('reports addresses that are not emails instead of dropping them', async () => {
    fetchStub = createFetchStub();
    const element = await mount();
    (element as any).emailsText = 'jane@example.com, bob';
    (element as any).selectedRoleIds = ['role-1'];
    await (element as any).handleSendInvitations();
    await element.updateComplete;

    expect(posts()).to.have.length(0);
    const alert = element.shadowRoot!.querySelector('sl-alert[role="alert"]');
    expect(alert?.textContent).to.contain('bob');
    expect(alert?.textContent).to.contain('not an email address');
  });

  for (const refusal of [
    { code: 'seat_limit_reached', plan_id: 'free', upgrade_plan_id: 'pro' },
    { code: 'upgrade_required', feature: 'rbac' },
  ]) {
    it('offers Team inline for ' + refusal.code, async () => {
      fetchStub = createFetchStub({ refusal });
      const element = await mount();
      const email = '  member@example.com ';
      element['emailsText'] = email;
      element['selectedRoleIds'] = ['role-1'];
      const modal = sinon.spy();
      window.addEventListener('show-upgrade-modal', modal);
      try {
        await element.handleSendInvitations();
        await element.updateComplete;
      } finally {
        window.removeEventListener('show-upgrade-modal', modal);
      }
      expect(modal.called).to.equal(false);
      expect(element.open).to.equal(true);
      expect(element['emailsText']).to.equal(email);
      const root = element.shadowRoot!;
      const alert = root.querySelector('.error-alert')!;
      expect(alert.textContent).to.contain(
        'Inviting teammates needs the Team plan'
      );
      expect(alert.textContent).not.to.contain(refusal.code);
      const trial = alert.querySelector<HTMLElement>('sl-button')!;
      expect(trial.textContent).to.contain('Start Team trial');
      trial.click();
      await waitUntil(() =>
        root.textContent?.includes('Retry checkout later.')
      );
      const checkout = fetchStub
        .getCalls()
        .find((call) =>
          String(call.args[0]).endsWith('create-checkout-session')
        )!;
      expect(JSON.parse(checkout.args[1].body)).to.deep.equal({
        plan_id: 'team',
        interval: 'month',
        return_to: '/console/settings/users?invite=resume',
      });
      expect(element['emailsText']).to.equal(email);
    });
  }

  it('retains the checkout draft for a reload after a temporary profile failure', async () => {
    fetchStub = createFetchStub();
    fetchStub.onFirstCall().resolves(json({}, 503));
    const original = location.href;
    const draft = {
      id: 'owner',
      account_id: 'one',
      created: Date.now(),
      emails: 'member@example.com',
      roleIds: [],
      teamIds: [],
    };
    try {
      history.replaceState(
        history.state,
        '',
        '/console/settings/users?invite=resume'
      );
      sessionStorage.setItem('invitationCheckout', JSON.stringify(draft));
      expect(await takeInviteDraft().catch(() => null)).to.equal(null);
      expect(location.search).to.equal('?invite=resume');
      expect(await takeInviteDraft()).to.deep.equal(draft);
      expect(sessionStorage.getItem('invitationCheckout')).to.equal(null);
    } finally {
      history.replaceState(history.state, '', original);
      sessionStorage.removeItem('invitationCheckout');
    }
  });

  it('restores a checkout draft only for its owner and never sends it automatically', async () => {
    fetchStub = createFetchStub();
    const original = location.href;
    const draft = {
      id: 'owner',
      account_id: 'one',
      created: Date.now(),
      emails: 'member@example.com',
      roleIds: ['role-1'],
      teamIds: [],
    };
    const resume = async (account: string): Promise<PreloopInviteDialog> => {
      history.replaceState(
        history.state,
        '',
        '/console/settings/users?invite=resume'
      );
      sessionStorage.setItem(
        'invitationCheckout',
        JSON.stringify({ ...draft, account_id: account })
      );
      return fixture<PreloopInviteDialog>(
        html`<preloop-invite-dialog resume="users"></preloop-invite-dialog>`
      );
    };
    try {
      const wrong = await resume('another');
      const restored = await resume('one');
      await waitUntil(() => restored.open);
      expect(wrong.open).to.equal(false);
      expect(restored['emailsText']).to.equal(draft.emails);
      expect(restored['selectedRoleIds']).to.deep.equal(draft.roleIds);
      expect(posts()).to.deep.equal([]);
      expect(sessionStorage.getItem('invitationCheckout')).to.equal(null);
      expect(location.search).to.equal('');
    } finally {
      history.replaceState(history.state, '', original);
      sessionStorage.removeItem('invitationCheckout');
    }
  });

  it('rejects invalid, expired, future and foreign drafts without opening or sending', async () => {
    fetchStub = createFetchStub();
    const original = location.href;
    const valid = {
      id: 'owner',
      account_id: 'one',
      created: Date.now(),
      emails: 'member@example.com',
      roleIds: [],
      teamIds: [],
    };
    try {
      for (const raw of [
        '{',
        'null',
        JSON.stringify({ ...valid, id: 'other' }),
        JSON.stringify({ ...valid, created: Date.now() - 3_600_000 }),
        JSON.stringify({ ...valid, created: Date.now() + 60_000 }),
        JSON.stringify({ ...valid, roleIds: [null] }),
        JSON.stringify({ ...valid, teamIds: [''] }),
      ]) {
        history.replaceState(
          null,
          '',
          '/console/settings/users?invite=resume#list'
        );
        sessionStorage.setItem('invitationCheckout', raw);
        expect(await takeInviteDraft()).to.equal(null);
        expect(sessionStorage.getItem('invitationCheckout')).to.equal(null);
        expect(location.search + location.hash).to.equal('#list');
      }
      expect(posts()).to.deep.equal([]);
    } finally {
      history.replaceState(null, '', original);
      sessionStorage.removeItem('invitationCheckout');
    }
  });

  it('leaves the draft for the active host and never takes a replacement', async () => {
    fetchStub = createFetchStub();
    const original = location.href;
    const draft = JSON.stringify({
      id: 'owner',
      account_id: 'one',
      created: Date.now(),
      emails: 'member@example.com',
      roleIds: [],
      teamIds: [],
    });
    try {
      history.replaceState(null, '', '/console/settings/users?invite=resume');
      sessionStorage.setItem('invitationCheckout', draft);
      await fixture<PreloopInviteDialog>(
        html`<preloop-invite-dialog></preloop-invite-dialog>`
      );
      expect(await takeInviteDraft('invitations')).to.equal(null);
      history.replaceState(
        null,
        '',
        '/console/settings/users?invite=resume#unrelated'
      );
      expect(await takeInviteDraft()).to.equal(null);
      history.replaceState(
        null,
        '',
        '/console/settings/users?invite=resume&other=1'
      );
      expect(await takeInviteDraft()).to.equal(null);
      history.replaceState(null, '', '/console/settings/users?invite=resume');
      expect(sessionStorage.getItem('invitationCheckout')).to.equal(draft);
      const old = takeInviteDraft();
      sessionStorage.setItem('invitationCheckout', 'replacement');
      expect(await old).to.equal(null);
      expect(sessionStorage.getItem('invitationCheckout')).to.equal(
        'replacement'
      );
      expect(location.search).to.equal('?invite=resume');
    } finally {
      history.replaceState(null, '', original);
      sessionStorage.removeItem('invitationCheckout');
    }
  });

  it('withholds sending when restored access choices are no longer available', async () => {
    fetchStub = createFetchStub();
    const original = location.href;
    try {
      history.replaceState(null, '', '/console/settings/users?invite=resume');
      sessionStorage.setItem(
        'invitationCheckout',
        JSON.stringify({
          id: 'owner',
          account_id: 'one',
          created: Date.now(),
          emails: 'member@example.com',
          roleIds: ['missing'],
          teamIds: ['missing'],
        })
      );
      const element = await fixture<PreloopInviteDialog>(
        html`<preloop-invite-dialog resume="users"></preloop-invite-dialog>`
      );
      await waitUntil(() => element.open && !element['isLoading']);
      await element.handleSendInvitations();
      expect(posts()).to.deep.equal([]);
      expect(element.shadowRoot!.textContent).to.contain('Review');
    } finally {
      history.replaceState(null, '', original);
      sessionStorage.removeItem('invitationCheckout');
    }
  });

  it('ignores a late refusal after the editor has been reopened', async () => {
    fetchStub = createFetchStub();
    const element = await mount();
    element['emailsText'] = 'member@example.com';
    element['selectedRoleIds'] = ['role-1'];
    let finish!: (response: Response) => void;
    fetchStub
      .withArgs('/api/v1/invitations')
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const sent = element.handleSendInvitations();
    await waitUntil(() => posts().length === 1);
    element.open = false;
    await element.updateComplete;
    element.open = true;
    element['emailsText'] = 'another@example.com';
    await element.updateComplete;
    finish(json({ detail: { required_plan: 'team' } }, 402));
    await sent;
    await element.updateComplete;
    expect(element['emailsText']).to.equal('another@example.com');
    expect(!!element.shadowRoot!.querySelector('.error-alert')).to.equal(false);
  });

  it('keeps an ordinary refusal visible without a checkout action', async () => {
    fetchStub = createFetchStub({ failFor: ['member@example.com'] });
    const element = await mount();
    element['emailsText'] = 'member@example.com';
    element['selectedRoleIds'] = ['role-1'];
    await element.handleSendInvitations();
    await element.updateComplete;
    const alert = element.shadowRoot!.querySelector('.error-alert')!;
    await waitUntil(() => alert.getBoundingClientRect().height > 0);
    expect(alert.textContent).to.contain('User is already a member');
    expect(alert.querySelector('sl-button')).not.to.exist;
    expect(element.open).to.equal(true);
    expect(element['emailsText']).to.equal('member@example.com');
  });

  it('reports each failed address and keeps only those for a retry', async () => {
    fetchStub = createFetchStub({ failFor: ['john@example.com'] });
    const element = await mount();
    const sent = sinon.spy();
    element.addEventListener('invitations-sent', sent);
    (element as any).emailsText =
      'jane@example.com\njohn@example.com\nalex@example.com';
    (element as any).selectedRoleIds = ['role-1'];
    await (element as any).handleSendInvitations();
    await element.updateComplete;

    // Every address was attempted, even after one failed.
    expect(posts()).to.have.members([
      'jane@example.com',
      'john@example.com',
      'alex@example.com',
    ]);
    const alert = element.shadowRoot!.querySelector('sl-alert[role="alert"]');
    expect(alert?.textContent).to.contain('Sent 2 · 1 failed');
    expect(alert?.textContent).to.contain(
      'john@example.com: User is already a member'
    );
    expect((element as any).emailsText).to.equal('john@example.com');
    // The list behind the dialog refreshes for the two that went out,
    // and the dialog stays open because the send was only partial.
    expect(sent.calledOnce).to.equal(true);
    expect(sent.firstCall.args[0].detail.partial).to.equal(true);
    expect((element as any).successMessage).to.equal(null);
  });

  it('confirms a fully successful send', async () => {
    fetchStub = createFetchStub();
    const element = await mount();
    (element as any).emailsText = 'jane@example.com, jane@example.com';
    (element as any).selectedRoleIds = ['role-1'];
    await (element as any).handleSendInvitations();
    await element.updateComplete;

    // The duplicate is invited once.
    expect(posts()).to.deep.equal(['jane@example.com']);
    expect((element as any).successMessage).to.equal('Sent 1 invitation.');
  });

  // protects=the founder's question: which role lets a person onboard their
  // own agents. fails_when=the warning reads permission objects as strings
  // (it then fires for every role, Owner included) or names flows as the
  // reason. no_claim=server stubbed; enforcement is covered by backend tests.
  describe('agent access warning', () => {
    const perms = (...names: string[]) =>
      names.map((name, index) => ({ id: `p-${index}`, name, description: '' }));
    const roles = [
      { id: 'owner', name: 'owner', permissions: perms('manage_agents') },
      {
        id: 'developer',
        name: 'developer',
        permissions: perms('manage_own_agents', 'report_discovery'),
      },
      { id: 'editor', name: 'editor', permissions: perms('manage_agents') },
      {
        id: 'executor',
        name: 'executor',
        permissions: perms('execute_flows', 'view_agents'),
      },
      { id: 'viewer', name: 'viewer', permissions: perms('view_agents') },
    ];

    async function mountWithRoles(): Promise<PreloopInviteDialog> {
      fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL) => {
          const url = typeof input === 'string' ? input : input.toString();
          if (url.endsWith('/auth/users/me'))
            return json({ id: 'owner', account_id: 'one' });
          if (url.includes('/billing/create-checkout-session'))
            return json({ detail: 'Retry checkout later.' }, 503);
          if (url.includes('/api/v1/features'))
            return json({ features: { rbac: true } });
          if (url.includes('/api/v1/teams'))
            return json({ teams: [], total: 0 });
          if (url.includes('/api/v1/roles')) return json({ roles });
          return json({ detail: 'Unhandled' }, 500);
        });
      const element = await fixture<PreloopInviteDialog>(
        html`<preloop-invite-dialog open></preloop-invite-dialog>`
      );
      await waitUntil(() => (element as any).roles.length === roles.length);
      return element;
    }

    async function select(element: PreloopInviteDialog, ids: string[]) {
      (element as any).selectedRoleIds = ids;
      await element.updateComplete;
      return element.shadowRoot!.querySelector(
        '[data-testid="invite-agent-access-warning"]'
      );
    }

    it('stays quiet for roles that can onboard agents', async () => {
      const element = await mountWithRoles();
      expect(await select(element, ['owner'])).to.not.exist;
      expect(await select(element, ['developer'])).to.not.exist;
      expect(await select(element, ['editor', 'executor'])).to.not.exist;
    });

    it('names the real consequence and offers Developer', async () => {
      const element = await mountWithRoles();
      const alert = await select(element, ['executor', 'viewer']);
      expect(alert).to.exist;
      const text = alert!.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain("can't onboard agents");
      expect(text).to.contain('Developer');
      expect(text).to.not.contain('flows');
    });
  });
});
