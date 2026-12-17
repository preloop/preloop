import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches, invalidateUserProfileCache } from '../../../api';
import type { PreloopInviteDialog } from '../../../components/preloop-invite-dialog';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../../utils/console-preferences';
import './user-management-view';
import type { InvitationManagementView } from './invitation-management-view';
import type { UserManagementView } from './user-management-view';

const users = '/console/settings/users';
const invitations = '/console/settings/invitations';
const draftKey = 'invitationCheckout';
const pending = {
  id: 'pending',
  account_id: 'account',
  email: 'pending@example.com',
  status: 'pending',
  created_at: '2026-01-03T10:00:00Z',
  expires_at: '2026-01-10T10:00:00Z',
};

function delayed(): { wait: Promise<void>; release: () => void } {
  let release!: () => void;
  const wait = new Promise<void>((resolve) => (release = resolve));
  return { wait, release };
}

describe('Invitation access across the two settings pages', () => {
  const original = location.href;
  let permissions: string[];
  let list: ReturnType<typeof delayed> | undefined;
  let profile: ReturnType<typeof delayed> | undefined;
  let pages: string[];
  let actions: string[];
  let returnTo: string | undefined;
  let rows: (typeof pending)[];

  function resume(path: string): void {
    history.replaceState(null, '', path + '?invite=resume');
    sessionStorage.setItem(
      draftKey,
      JSON.stringify({
        id: 'member',
        account_id: 'account',
        created: Date.now(),
        emails: 'retry@example.com',
        roleIds: ['role'],
        teamIds: [],
      })
    );
  }

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'synthetic');
    history.replaceState(null, '', invitations);
    permissions = [
      'invite_users',
      'view_users',
      'view_teams',
      'manage_billing',
    ];
    list = profile = returnTo = undefined;
    actions = [];
    pages = [];
    rows = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      const body = JSON.parse(String(init?.body ?? '{}'));
      if (init?.method && init.method !== 'GET')
        actions.push(body.email ?? init.method);
      if (url.endsWith('/auth/users/me')) {
        const current = permissions;
        await profile?.wait;
        return Response.json({
          id: 'member',
          account_id: 'account',
          permissions: current,
        });
      }
      if (url.endsWith('/features'))
        return Response.json({
          features: { user_management: true, rbac: true },
        });
      if (url.endsWith('/roles'))
        return Response.json({ roles: [{ id: 'role', name: 'developer' }] });
      if (url.endsWith('/billing/create-checkout-session')) {
        returnTo = body.return_to;
        return Response.json({ detail: 'Unavailable' }, { status: 503 });
      }
      if (url.endsWith('/invitations') && body.email) {
        if (body.email === 'unknown@example.com')
          return new Response(null, { status: 503 });
        if (body.email === 'retry@example.com')
          return Response.json(
            { detail: { required_plan: 'team' } },
            { status: 402 }
          );
        rows.push({ ...pending, id: body.email, email: body.email });
        return Response.json({
          id: 'created',
          email: body.email,
          status: 'pending',
          email_sent: body.email !== 'unsent@example.com',
          email_error: 'Delivery unavailable',
        });
      }
      if (/\/(invitations|users|teams)\?/.test(url)) {
        pages.push(url);
        if (url.includes('/teams?'))
          return Response.json({ teams: [{ id: 'team', name: 'Support' }] });
        if (url.includes('/users?')) return Response.json({ users: [] });
        await list?.wait;
        return Response.json({ invitations: rows, total: rows.length });
      }
      throw new Error('Unexpected request');
    });
  });

  afterEach(() => {
    resetConsolePreferencesForTest();
    list?.release();
    profile?.release();
    sinon.restore();
    resetConfirmDialogForTests();
    localStorage.clear();
    sessionStorage.removeItem(draftKey);
    history.replaceState(null, '', original);
    invalidateApiCaches();
  });

  const dialog = (host: HTMLElement): PreloopInviteDialog | null =>
    host.shadowRoot!.querySelector<PreloopInviteDialog>(
      'preloop-invite-dialog'
    );

  async function mount(): Promise<InvitationManagementView> {
    return fixture<InvitationManagementView>(
      html`<invitation-management-view></invitation-management-view>`
    );
  }

  it('keeps the live dialog, choices, warning and refusal throughout a pending refresh', async () => {
    const host = await mount();
    const root = host.shadowRoot!;
    await waitUntil(() => root.querySelector('.empty-state'));
    root.querySelector<HTMLElement>('view-header sl-button')!.click();
    const editor = dialog(host)!;
    await waitUntil(() => editor.shadowRoot!.querySelector('sl-checkbox'));
    editor['emailsText'] =
      'sent@example.com unsent@example.com retry@example.com';
    editor['selectedRoleIds'] = ['role'];
    editor['selectedTeamIds'] = ['team'];
    list = delayed();
    await editor.handleSendInvitations();
    await host.updateComplete;
    expect(dialog(host) === editor, 'still mounted during refresh').to.equal(
      true
    );
    list.release();
    await waitUntil(() => root.querySelector('tbody tr'));
    expect(dialog(host) === editor, 'same editor after refresh').to.equal(true);
    expect(editor.open).to.equal(true);
    expect(editor['emailsText']).to.equal('retry@example.com');
    expect(editor['selectedRoleIds']).to.deep.equal(['role']);
    expect(editor['selectedTeamIds']).to.deep.equal(['team']);
    expect(editor.shadowRoot!.querySelector('.error-alert')?.textContent)
      .to.include('Created 2 (1 email not sent) · 1 failed')
      .and.include('Start Team trial')
      .and.include('retry@example.com');
    expect(editor.shadowRoot!.querySelector('.unsent-alert')?.textContent)
      .to.include('unsent@example.com')
      .and.include('Delivery unavailable');
    expect(
      pages.filter((url) => url.includes('status_filter=pending'))
    ).to.have.length(2);
    expect(actions).to.have.length(3);
    await editor.handleSendInvitations();
    expect(actions.slice(3)).to.deep.equal(['retry@example.com']);
  });

  it('keeps an uncertain result out of every retry after a mixed send', async () => {
    resume(invitations);
    const host = await mount();
    await waitUntil(() => dialog(host)?.open && !dialog(host)?.['isLoading']);
    const editor = dialog(host)!;
    editor['emailsText'] =
      'unknown@example.com retry@example.com unsent@example.com';
    await editor.handleSendInvitations();
    expect(editor['emailsText']).to.equal('retry@example.com');
    await editor.handleSendInvitations();
    await editor.updateComplete;
    expect(editor.shadowRoot!.textContent)
      .to.include('Could not confirm')
      .and.include('unknown@example.com')
      .and.include('unsent@example.com');
    editor['emailsText'] = 'UNKNOWN@example.com';
    await editor.handleSendInvitations();
    expect(actions).to.deep.equal([
      'unknown@example.com',
      'retry@example.com',
      'unsent@example.com',
      'retry@example.com',
    ]);
  });

  it('retains cumulative created and undelivered results across failed and successful retry', async () => {
    resume(invitations);
    const host = await mount();
    await waitUntil(() => dialog(host)?.open && !dialog(host)?.['isLoading']);
    const editor = dialog(host)!;
    editor['emailsText'] =
      'sent@example.com unsent@example.com retry@example.com';
    await editor.handleSendInvitations();
    await editor.handleSendInvitations();
    await editor.updateComplete;
    expect(editor['error']).to.include(
      'Created 2 (1 email not sent) · 1 failed'
    );
    expect(editor['emailsText']).to.equal('retry@example.com');
    const requests = window.fetch as sinon.SinonStub;
    requests.withArgs('/api/v1/invitations').resolves(
      Response.json({
        ...pending,
        id: 'last',
        email: 'retry@example.com',
        email_sent: true,
      })
    );
    await editor.handleSendInvitations();
    await editor.updateComplete;
    expect(editor.open).to.be.true;
    expect(editor['emailsText']).to.equal('');
    expect(editor.shadowRoot!.textContent)
      .to.include('Created 3')
      .and.include('unsent@example.com')
      .and.include('Delivery unavailable');
    expect(
      requests
        .getCalls()
        .filter((c) => c.args[0] === '/api/v1/invitations')
        .map((c) => JSON.parse(c.args[1].body).email)
    ).to.deep.equal([
      'sent@example.com',
      'unsent@example.com',
      'retry@example.com',
      'retry@example.com',
      'retry@example.com',
    ]);
  });

  for (const path of [users, invitations]) {
    it(`keeps the active editor and a single send through verified renewal on ${path}`, async () => {
      resume(path);
      const host =
        path === users
          ? await fixture<UserManagementView>(
              html`<user-management-view></user-management-view>`
            )
          : await mount();
      await waitUntil(() => dialog(host)?.open && !dialog(host)?.['isLoading']);
      const editor = dialog(host)!;
      editor['selectedTeamIds'] = ['team'];
      const gate = delayed();
      const send = (window.fetch as sinon.SinonStub)
        .withArgs('/api/v1/invitations')
        .callsFake(async () => {
          await gate.wait;
          return Response.json(
            { detail: { required_plan: 'team' } },
            { status: 402 }
          );
        });
      const pendingSend = editor.handleSendInvitations();
      await waitUntil(() => send.called);
      invalidateApiCaches('refresh');
      await new Promise((resolve) => setTimeout(resolve, 0));
      gate.release();
      await pendingSend;
      expect(dialog(host) === editor).to.equal(true);
      expect(editor.open).to.equal(true);
      expect(editor['emailsText']).to.equal('retry@example.com');
      expect(editor['selectedRoleIds']).to.deep.equal(['role']);
      expect(editor['selectedTeamIds']).to.deep.equal(['team']);
      expect(editor['teamRequired']).to.equal(true);
      expect(send.callCount).to.equal(1);
    });
  }

  it('lets an invite-only sender return and retry without fetching any directory', async () => {
    permissions = ['invite_users', 'manage_billing'];
    resume(invitations);
    const host = await mount();
    await waitUntil(() => host.shadowRoot!.querySelector('view-header'));
    expect(pages).to.deep.equal([]);
    expect(host.shadowRoot!.querySelector('sl-tab-group')).to.equal(null);
    await waitUntil(() => dialog(host)?.open && !dialog(host)?.['isLoading']);
    const editor = dialog(host)!;
    expect(editor['emailsText']).to.equal('retry@example.com');
    expect(editor['selectedRoleIds']).to.deep.equal(['role']);
    expect(sessionStorage.getItem(draftKey)).to.equal(null);
    expect(location.search).to.equal('');
    expect(actions).to.deep.equal([]);
    await editor.handleSendInvitations();
    await editor.updateComplete;
    editor
      .shadowRoot!.querySelector<HTMLElement>('.error-alert sl-button')!
      .click();
    await waitUntil(() => !!returnTo);
    expect(returnTo).to.equal(invitations + '?invite=resume');
    expect(pages).to.deep.equal([]);
    expect(actions).to.deep.equal(['retry@example.com', 'POST']);
  });

  it('keeps an invite-only return editable without starting unauthorized checkout', async () => {
    permissions = ['invite_users'];
    resume(invitations);
    const host = await mount();
    await waitUntil(() => dialog(host)?.open && !dialog(host)?.['isLoading']);
    const editor = dialog(host)!;
    await editor.handleSendInvitations();
    await editor['checkout']();
    expect(editor['error']).to.include('account owner');
    expect(editor['emailsText']).to.equal('retry@example.com');
    expect(sessionStorage.getItem(draftKey)).to.be.null;
    expect(actions).to.deep.equal(['retry@example.com']);
    expect(pages).to.deep.equal([]);
  });

  it('rechecks the same membership on a return that renews its session', async () => {
    permissions = ['invite_users'];
    resume(invitations);
    localStorage.setItem('refreshToken', 'synthetic');
    const requests = window.fetch as sinon.SinonStub;
    requests
      .withArgs('/api/v1/auth/users/me')
      .onFirstCall()
      .resolves(new Response(null, { status: 401 }));
    requests
      .withArgs('/api/v1/auth/refresh')
      .resolves(
        Response.json({ access_token: 'renewed', refresh_token: 'replacement' })
      );
    const host = await mount();
    await waitUntil(() => dialog(host)?.open);
    expect(localStorage.getItem('accessToken')).to.equal('renewed');
    expect(dialog(host)?.['emailsText']).to.equal('retry@example.com');
    expect(sessionStorage.getItem(draftKey)).to.equal(null);
    expect(pages).to.deep.equal([]);
    expect(actions).to.deep.equal([]);
  });

  it('does not replay editor option reads under a later account', async () => {
    resume(invitations);
    const requests = window.fetch as sinon.SinonStub;
    const options = requests.withArgs(sinon.match(/\/(teams\?|roles$)/));
    const gate = delayed();
    options.callsFake(async () => {
      await gate.wait;
      return new Response(null, { status: 401 });
    });
    const host = await mount();
    await waitUntil(() => options.callCount === 2);
    permissions = [];
    localStorage.setItem('accessToken', 'changed');
    window.dispatchEvent(new Event('auth-change'));
    gate.release();
    await new Promise((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(resolve))
    );
    expect(dialog(host)?.open ?? false).to.equal(false);
    expect(options.callCount).to.equal(2);
  });

  it('discards a return for a reader who lost invite permission, even after a later grant', async () => {
    permissions = ['view_users'];
    resume(users);
    const host = await fixture<UserManagementView>(
      html`<user-management-view></user-management-view>`
    );
    await waitUntil(() => pages.some((url) => url.includes('/invitations?')));
    expect(dialog(host)?.open ?? false).to.equal(false);
    expect(sessionStorage.getItem(draftKey)).to.equal(null);
    expect(location.search).to.equal('');
    permissions = ['view_users', 'invite_users'];
    window.dispatchEvent(new Event('auth-change'));
    await waitUntil(() =>
      host.shadowRoot!.querySelector('view-header sl-button:not([disabled])')
    );
    expect(dialog(host)?.open ?? false).to.equal(false);
    expect(actions).to.deep.equal([]);
  });

  it('denies list reads and consumes no draft behind a missing shell slot', async () => {
    resume(users);
    const shell = document.createElement('div');
    shell.attachShadow({ mode: 'open' });
    const host = document.createElement(
      'user-management-view'
    ) as UserManagementView;
    shell.append(host);
    await fixture(shell);
    await new Promise((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(resolve))
    );
    expect(pages).to.deep.equal([]);
    expect(dialog(host)?.open ?? false).to.equal(false);
    expect(sessionStorage.getItem(draftKey)).to.exist;
    shell.shadowRoot!.append(document.createElement('slot'));
    await waitUntil(() => dialog(host)?.open);
    expect(sessionStorage.getItem(draftKey)).to.equal(null);
    expect(actions).to.deep.equal([]);
  });

  for (const choice of [null, false, true]) {
    it(`recovers Roles and pending invitations on a restored grant (frame=${choice})`, async () => {
      if (choice !== null) setNewConsoleForTest(choice);
      permissions = ['invite_users'];
      const pathname = '/console/people/roles/';
      history.replaceState(null, '', pathname);
      const host = await fixture<UserManagementView>(
        html`<user-management-view
          .location=${{ pathname }}
        ></user-management-view>`
      );
      const root = host.shadowRoot!;
      await waitUntil(() => !host['isLoading']);
      expect(pages).to.deep.equal([]);
      expect(root.querySelector('details, a, preloop-invite-dialog')).to.be
        .null;

      permissions = ['view_users'];
      list = delayed();
      rows = Array.from({ length: 32 }, (_, i) => ({
        ...pending,
        id: 'pending-' + i,
      }));
      invalidateApiCaches('refresh');
      const disclosure = (): HTMLElement | null =>
        root.querySelector('details.people-options[open] summary');
      await waitUntil(() => disclosure());
      list.release();
      await waitUntil(() =>
        root
          .querySelector('invitation-management-view')
          ?.shadowRoot?.querySelector('tbody tr')
      );
      expect(disclosure()!.getBoundingClientRect().bottom).to.be.at.most(
        innerHeight
      );
      const link = root.querySelector('view-header a');
      expect(link?.getAttribute('href')).to.equal(
        (choice ? '/console/people/invitations' : invitations) + '?tab=accepted'
      );
      expect(
        pages.filter((url) => url.includes('status_filter=pending'))
      ).to.have.length(1);
      expect(dialog(host)).to.be.null;
      expect(actions).to.deep.equal([]);
    });
  }

  it('does not fetch users or consume into a denied Users outlet', async () => {
    permissions = ['invite_users'];
    resume(users);
    const host = await fixture<UserManagementView>(
      html`<user-management-view></user-management-view>`
    );
    await waitUntil(() => !host['isLoading']);
    expect(pages).to.deep.equal([]);
    expect(dialog(host)?.open ?? false).to.equal(false);
    expect(sessionStorage.getItem(draftKey)).to.equal(null);
  });

  it('ignores a stale permission result after scope loss', async () => {
    resume(invitations);
    const old = (profile = delayed());
    const host = await mount();
    permissions = [];
    profile = undefined;
    window.dispatchEvent(new Event('auth-change'));
    old.release();
    await new Promise((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(resolve))
    );
    expect(pages).to.deep.equal([]);
    expect(dialog(host)?.open ?? false).to.equal(false);
    expect(sessionStorage.getItem(draftKey)).to.equal(null);
    expect(actions).to.deep.equal([]);
  });

  it('drops late pending results and closes an open editor on access loss', async () => {
    rows = [pending];
    const host = await mount();
    await waitUntil(() => host.shadowRoot!.querySelector('tbody tr'));
    host
      .shadowRoot!.querySelector<HTMLElement>('view-header sl-button')!
      .click();
    await waitUntil(() => dialog(host)?.open);
    const editor = dialog(host)!;
    list = delayed();
    const late = host.fetchInvitations();
    permissions = [];
    window.dispatchEvent(new Event('auth-change'));
    list.release();
    await late;
    await host.updateComplete;
    expect(host.shadowRoot!.textContent).not.to.include(pending.email);
    expect(dialog(host)?.open ?? false).to.equal(false);
    editor['emailsText'] = 'retry@example.com';
    editor['selectedRoleIds'] = ['role'];
    await editor.handleSendInvitations();
    expect(actions).to.deep.equal([]);
  });

  it('rejects rows from another account even on a current request', async () => {
    rows = [{ ...pending, account_id: 'another' }];
    const host = await mount();
    await waitUntil(() => !host['isLoading']);
    expect(host.shadowRoot!.textContent).not.to.include(pending.email);
    expect(host['invitations']).to.be.empty;
  });

  it('keeps a late checkout reply from redirecting after losing scope', async () => {
    resume(users);
    const host = await fixture<UserManagementView>(
      html`<user-management-view></user-management-view>`
    );
    await waitUntil(() => dialog(host)?.open && !dialog(host)?.['isLoading']);
    const editor = dialog(host)!;
    await editor.handleSendInvitations();
    let finish!: (value: Response) => void;
    (window.fetch as sinon.SinonStub)
      .withArgs('/api/v1/billing/create-checkout-session')
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const trial = editor['checkout']();
    await waitUntil(() => !!sessionStorage.getItem(draftKey));
    permissions = [];
    window.dispatchEvent(new Event('auth-change'));
    finish(Response.json({ action: 'redirect', url: '#unexpected' }));
    await trial;
    expect(location.hash).to.equal('');
    expect(sessionStorage.getItem(draftKey)).to.equal(null);
  });

  it('does not replay a refused send after the account changes', async () => {
    resume(invitations);
    const host = await mount();
    await waitUntil(() => dialog(host)?.open && !dialog(host)?.['isLoading']);
    const requests = window.fetch as sinon.SinonStub;
    const sends = requests.withArgs('/api/v1/invitations');
    let finish!: (value: Response) => void;
    sends
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const sent = dialog(host)!.handleSendInvitations();
    await waitUntil(() => sends.calledOnce);
    permissions = [];
    localStorage.setItem('accessToken', 'changed');
    window.dispatchEvent(new Event('auth-change'));
    finish(new Response(null, { status: 401 }));
    await sent;
    expect(sends.callCount).to.equal(1);
  });

  it('rechecks the current profile before sending a previously restored draft', async () => {
    resume(invitations);
    const host = await mount();
    await waitUntil(() => dialog(host)?.open && !dialog(host)?.['isLoading']);
    permissions = ['view_users'];
    invalidateUserProfileCache();
    await dialog(host)!.handleSendInvitations();
    expect(actions).to.deep.equal([]);
    expect(dialog(host)?.open ?? false).to.equal(false);
  });

  it('never retries a late pending read with the next membership', async () => {
    const host = await mount();
    await waitUntil(() => !host['isLoading']);
    const reads = (window.fetch as sinon.SinonStub).withArgs(
      sinon.match(/\/invitations\?/)
    );
    let finish!: (value: Response) => void;
    reads
      .onSecondCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const read = host.fetchInvitations();
    await waitUntil(() => reads.callCount === 2);
    permissions = ['invite_users'];
    localStorage.setItem('accessToken', 'changed');
    window.dispatchEvent(new Event('auth-change'));
    finish(new Response(null, { status: 401 }));
    await read;
    expect(reads.callCount).to.equal(2);
  });

  it('suppresses an old resend warning even when access changes while parsing the reply', async () => {
    rows = [pending];
    const host = await mount();
    await waitUntil(() => host.shadowRoot!.querySelector('tbody tr'));
    const reading = delayed();
    const gate = delayed();
    const response = new Response(null, { status: 429 });
    const copy = response.clone();
    sinon.stub(response, 'clone').returns(copy);
    sinon.stub(copy, 'json').callsFake(async () => {
      reading.release();
      await gate.wait;
      return { detail: 'Old request' };
    });
    (window.fetch as sinon.SinonStub)
      .withArgs('/api/v1/invitations/pending/resend')
      .resolves(response);
    const toast = sinon.spy();
    window.addEventListener('show-toast', toast);
    try {
      const resend = host.handleResendInvitation(host['invitations'][0]);
      await reading.wait;
      permissions = [];
      window.dispatchEvent(new Event('auth-change'));
      gate.release();
      await resend;
      expect(toast.called).to.equal(false);
    } finally {
      window.removeEventListener('show-toast', toast);
    }
  });

  it('rechecks access when a cancellation confirmation resolves', async () => {
    rows = [pending];
    const host = await mount();
    await waitUntil(() => host.shadowRoot!.querySelector('tbody tr'));
    const confirmation = host.handleCancelInvitation(host['invitations'][0]);
    permissions = ['view_users'];
    invalidateUserProfileCache();
    await answerConfirmDialog(true);
    await confirmation;
    expect(actions).to.deep.equal([]);
  });
});
