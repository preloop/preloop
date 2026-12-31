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
    localStorage.setItem('accessToken', syntheticSession('member', 1));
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

  const directorySettled = (host: HTMLElement): boolean =>
    !host.shadowRoot!.querySelector('.loading sl-spinner');

  async function mount(): Promise<InvitationManagementView> {
    return fixture<InvitationManagementView>(
      html`<invitation-management-view></invitation-management-view>`
    );
  }

  async function openEditor(path: string): Promise<{
    host: UserManagementView | InvitationManagementView;
    editor: PreloopInviteDialog;
  }> {
    history.replaceState(null, '', path + '?classic=1');
    const host =
      path === users
        ? await fixture<UserManagementView>(
            html`<user-management-view></user-management-view>`
          )
        : await mount();
    await waitUntil(() => dialog(host));
    host
      .shadowRoot!.querySelector<HTMLElement>('view-header sl-button')!
      .click();
    const editor = dialog(host)!;
    await waitUntil(() => editor.shadowRoot!.querySelector('sl-checkbox'));
    editor['emailsText'] = 'retry@example.com';
    editor['selectedRoleIds'] = ['role'];
    editor['selectedTeamIds'] = ['team'];
    await editor.updateComplete;
    return { host, editor };
  }

  for (const path of [users, invitations]) {
    it(
      'suspends access while preserving the mounted editor on renewal in ' +
        path,
      async () => {
        const { host, editor } = await openEditor(path);
        profile = delayed();
        invalidateApiCaches('refresh');
        await host.updateComplete;
        await editor.updateComplete;
        expect(
          dialog(host) === editor && editor.open,
          'same mounted editor'
        ).to.equal(true);
        expect(
          editor.shadowRoot!.querySelector(
            'sl-button[slot=footer][variant=primary]:not([disabled])'
          )
        ).to.be.null;
        await editor.handleSendInvitations();
        expect(actions).to.deep.equal([]);
        profile.release();
        await waitUntil(() => !editor['isLoading'] && directorySettled(host));
        expect(dialog(host) === editor && editor.open).to.equal(true);
        expect(editor['emailsText']).to.equal('retry@example.com');
        expect(editor['selectedRoleIds']).to.deep.equal(['role']);
        expect(editor['selectedTeamIds']).to.deep.equal(['team']);
        expect(actions).to.deep.equal([]);
      }
    );
  }

  it('finishes the explicit Send once when the preflight profile lookup renews', async () => {
    const { host, editor } = await openEditor(invitations);
    localStorage.setItem('refreshToken', 'original');
    invalidateUserProfileCache();
    const requests = window.fetch as sinon.SinonStub;
    requests
      .withArgs('/api/v1/auth/users/me')
      .onSecondCall()
      .resolves(new Response(null, { status: 401 }));
    requests.withArgs('/api/v1/auth/refresh').resolves(
      Response.json({
        access_token: syntheticSession('member', 2),
        refresh_token: 'next',
      })
    );
    await editor.handleSendInvitations();
    await editor.updateComplete;
    expect(dialog(host) === editor && editor.open).to.equal(true);
    expect(actions).to.deep.equal(['retry@example.com']);
    expect(editor.shadowRoot!.textContent).to.include('Start Team trial');
    const post = requests.withArgs('/api/v1/invitations').firstCall;
    expect(JSON.parse(post.args[1].body)).to.deep.equal({
      email: 'retry@example.com',
      role_ids: ['role'],
      team_ids: ['team'],
    });
  });

  it('offers an explicit retry after Send receives a 401 and never replays the refused POST', async () => {
    const { host, editor } = await openEditor(users);
    const requests = window.fetch as sinon.SinonStub;
    const sends = requests.withArgs('/api/v1/invitations');
    localStorage.setItem('refreshToken', 'original');
    sends.onFirstCall().resolves(new Response(null, { status: 401 }));
    requests.withArgs('/api/v1/auth/refresh').resolves(
      Response.json({
        access_token: syntheticSession('member', 2),
        refresh_token: 'next',
      })
    );
    await editor.handleSendInvitations();
    await editor.updateComplete;
    expect(sends.callCount).to.equal(1);
    expect(dialog(host) === editor && editor.open).to.equal(true);
    expect(editor['emailsText']).to.equal('retry@example.com');
    expect(editor['selectedRoleIds']).to.deep.equal(['role']);
    expect(editor['selectedTeamIds']).to.deep.equal(['team']);
    await editor.handleSendInvitations();
    expect(sends.callCount).to.equal(2);
  });

  it('settles mixed replies once after a renewal interrupting Send', async () => {
    const { host, editor } = await openEditor(invitations);
    editor['emailsText'] = 'retry@example.com unsent@example.com';
    const gate = delayed();
    const send = (window.fetch as sinon.SinonStub).withArgs(
      '/api/v1/invitations'
    );
    send.onFirstCall().callsFake(async () => {
      await gate.wait;
      return Response.json({ detail: 'Refused' }, { status: 400 });
    });
    const sending = editor.handleSendInvitations();
    await waitUntil(() => send.callCount === 2);
    profile = delayed();
    invalidateApiCaches('refresh');
    gate.release();
    await host.updateComplete;
    expect(editor['isSending']).to.equal(true);
    profile.release();
    await sending;
    await editor.updateComplete;
    expect(dialog(host) === editor && editor.open).to.equal(true);
    expect(send.callCount).to.equal(2);
    expect(editor['emailsText']).to.equal('retry@example.com');
    expect(editor.shadowRoot!.textContent).to.include(
      'Created 1 (1 email not sent) · 1 failed'
    );
  });

  it('keeps prior delivery failures on a failed and then successful manual retry', async () => {
    const { host, editor } = await openEditor(invitations);
    editor['emailsText'] = 'unsent@example.com retry@example.com';
    await editor.handleSendInvitations();
    await editor.handleSendInvitations();
    await editor.updateComplete;
    expect(editor.shadowRoot!.textContent).to.include(
      'Created 1 (1 email not sent) · 1 failed'
    );
    expect(
      editor.shadowRoot!.querySelector('.unsent-alert')?.textContent
    ).to.include('unsent@example.com');
    const send = (window.fetch as sinon.SinonStub).withArgs(
      '/api/v1/invitations'
    );
    send.resolves(
      Response.json({
        ...pending,
        id: 'retry',
        email: 'retry@example.com',
        email_sent: true,
      })
    );
    await editor.handleSendInvitations();
    await host.updateComplete;
    await editor.updateComplete;
    expect(dialog(host) === editor && editor.open).to.equal(true);
    expect(editor.shadowRoot!.textContent).to.include(
      'Created 2 (1 email not sent) · 0 failed'
    );
    expect(
      editor.shadowRoot!.querySelector('.unsent-alert')?.textContent
    ).to.include('unsent@example.com');
    expect(editor['emailsText']).to.equal('');
    expect(
      send.getCalls().map((call) => JSON.parse(call.args[1].body).email)
    ).to.deep.equal([
      'unsent@example.com',
      'retry@example.com',
      'retry@example.com',
      'retry@example.com',
    ]);
  });

  function syntheticSession(sub: string, version: number): string {
    return 'test.' + btoa(JSON.stringify({ sub, version })) + '.test';
  }

  async function replaceSession(sub: string): Promise<void> {
    // A second browsing context writes localStorage. The browser delivers
    // the actual storage event to this page and runs the API listener.
    const frame = document.createElement('iframe');
    document.body.append(frame);
    try {
      const changed = new Promise<void>((resolve) =>
        window.addEventListener('auth-change', () => resolve(), { once: true })
      );
      frame.contentWindow!.localStorage.setItem(
        'accessToken',
        syntheticSession(sub, 2)
      );
      await changed;
    } finally {
      frame.remove();
    }
  }

  for (const choice of [null, false, true]) {
    it(`rechecks mixed outcomes across a real storage renewal and drops them on replacement (frame=${choice})`, async () => {
      if (choice !== null) setNewConsoleForTest(choice);
      localStorage.setItem('accessToken', syntheticSession('person', 1));
      const { host, editor } = await openEditor(invitations);
      editor['emailsText'] = 'unsent@example.com retry@example.com';
      await editor.handleSendInvitations();
      const reads = (window.fetch as sinon.SinonStub).withArgs(
        '/api/v1/auth/users/me'
      );
      profile = delayed();
      await replaceSession('person');
      await waitUntil(() => reads.callCount === 2);
      await host.updateComplete;
      expect(host.shadowRoot!.querySelector('tbody tr')).to.be.null;
      expect(editor['isLoading']).to.equal(true);
      await editor['checkout']();
      profile.release();
      await waitUntil(() => !editor['isLoading'] && directorySettled(host));
      expect(dialog(host) === editor && editor.open).to.equal(true);
      expect(editor['selectedRoleIds']).to.deep.equal(['role']);
      expect(editor['selectedTeamIds']).to.deep.equal(['team']);
      expect(editor.shadowRoot!.textContent)
        .to.include('Created 1 (1 email not sent) · 1 failed')
        .and.include('Start Team trial');
      expect(editor['emailsText']).to.equal('retry@example.com');
      await replaceSession('another');
      await waitUntil(() => reads.callCount === 3 && directorySettled(host));
      expect(editor.isConnected).to.equal(false);
      expect(dialog(host)?.open).to.equal(false);
      await editor['checkout']();
      await editor.handleSendInvitations();
      expect(actions).to.deep.equal([
        'unsent@example.com',
        'retry@example.com',
      ]);
    });
  }

  for (const loss of [
    'membership',
    'account',
    'person',
    'invite',
    'reader',
    'team grant',
    'feature disabled',
    'profile failure',
    'features failure',
    'enrollment',
  ]) {
    it(
      'retires old controls and ignores a pending reply after renewed ' + loss,
      async () => {
        localStorage.setItem('accessToken', syntheticSession('person', 1));
        const { host, editor } = await openEditor(users);
        const posts = (window.fetch as sinon.SinonStub).withArgs(
          '/api/v1/invitations'
        );
        const gate = delayed();
        posts.callsFake(async () => {
          await gate.wait;
          return Response.json({ email_sent: false });
        });
        const sent = sinon.spy();
        editor.addEventListener('invitations-sent', sent);
        const pendingSend = editor.handleSendInvitations();
        await waitUntil(() => posts.calledOnce);
        const requests = window.fetch as sinon.SinonStub;
        const reads = requests.withArgs('/api/v1/auth/users/me');
        reads.callsFake(async () =>
          Response.json(
            {
              id: loss === 'membership' ? 'changed' : 'member',
              account_id: loss === 'account' ? 'changed' : 'account',
              person_id: loss === 'person' ? 'changed' : undefined,
              enroll_only: loss === 'enrollment',
              permissions:
                loss === 'invite'
                  ? ['view_users']
                  : loss === 'team grant'
                    ? permissions.filter((p) => p !== 'view_teams')
                    : loss === 'reader'
                      ? ['invite_users']
                      : permissions,
            },
            { status: loss === 'profile failure' ? 503 : 200 }
          )
        );
        if (loss === 'feature disabled')
          requests.withArgs('/api/v1/features').callsFake(async () =>
            Response.json({
              features: { user_management: false, rbac: true },
            })
          );
        if (loss === 'features failure')
          requests
            .withArgs('/api/v1/features')
            .resolves(new Response(null, { status: 503 }));
        await replaceSession('person');
        await waitUntil(() => reads.callCount === 2 && directorySettled(host));
        gate.release();
        await pendingSend;
        expect(
          host.shadowRoot!.querySelector(
            'view-header sl-button:not([disabled])'
          )
        ).to.be.null;
        expect(dialog(host)).to.be.null;
        expect(editor.open).to.equal(false);
        expect(sent.called).to.equal(false);
        await editor.handleSendInvitations();
        expect(posts.calledOnce).to.equal(true);
      }
    );
  }

  it('retires the editor if role enforcement is withdrawn during renewal', async () => {
    const { editor } = await openEditor(invitations);
    (window.fetch as sinon.SinonStub)
      .withArgs('/api/v1/features')
      .callsFake(async () =>
        Response.json({
          features: { user_management: true, rbac: false },
        })
      );
    invalidateApiCaches('refresh');
    await waitUntil(() => !editor['isLoading']);
    expect(editor.open).to.equal(false);
    await editor.handleSendInvitations();
    expect(actions).to.deep.equal([]);
  });

  for (const change of [
    'teams',
    'team label',
    'role permissions',
    'role label',
  ]) {
    it(`requires explicit review if a refresh changes ${change}`, async () => {
      const { editor } = await openEditor(invitations);
      const requests = window.fetch as sinon.SinonStub;
      if (change.startsWith('team'))
        requests.withArgs(sinon.match(/\/teams\?/)).callsFake(async () =>
          Response.json({
            teams: change === 'teams' ? [] : [{ id: 'team', name: 'Updated' }],
          })
        );
      else
        requests.withArgs('/api/v1/roles').callsFake(async () =>
          Response.json({
            roles: [
              {
                id: 'role',
                name: change === 'role label' ? 'updated' : 'developer',
                permissions: change === 'role label' ? [] : ['manage_users'],
              },
            ],
          })
        );
      const previous = pages.slice();
      invalidateApiCaches('refresh');
      await waitUntil(() => !editor['isLoading']);
      expect(editor.open).to.equal(true);
      expect(editor['selectedRoleIds']).to.deep.equal([]);
      expect(editor['selectedTeamIds']).to.deep.equal([]);
      expect(editor.shadowRoot!.textContent).to.include('Confirm access');
      await editor.handleSendInvitations();
      expect(
        pages.slice(previous.length).filter((url) => url.includes('/teams?'))
      ).to.have.length(change.startsWith('team') ? 0 : 1);
      expect(actions).to.deep.equal([]);
      const confirm = [
        ...editor.shadowRoot!.querySelectorAll<HTMLElement>('sl-button'),
      ].find((item) => item.textContent?.includes('Confirm access'))!;
      confirm.click();
      await editor.updateComplete;
      expect(editor['reviewAccess']).to.equal(false);
      expect(actions).to.deep.equal([]);
      editor['selectedRoleIds'] = ['role'];
      await editor.handleSendInvitations();
      expect(actions).to.deep.equal(['retry@example.com']);
    });
  }

  it('keeps Send and checkout unavailable through a failed option recheck and an explicit retry', async () => {
    const { editor } = await openEditor(invitations);
    await editor.handleSendInvitations();
    const roles = (window.fetch as sinon.SinonStub).withArgs('/api/v1/roles');
    roles.onSecondCall().resolves(new Response(null, { status: 503 }));
    invalidateApiCaches('refresh');
    await waitUntil(() => editor['loadFailed']);
    await editor.handleSendInvitations();
    await editor['checkout']();
    expect(actions).to.deep.equal(['retry@example.com']);
    expect(editor.shadowRoot!.querySelector('sl-checkbox')).to.be.null;
    await editor.loadData();
    await editor.updateComplete;
    expect(editor['loadFailed']).to.equal(false);
    expect(editor['selectedRoleIds']).to.deep.equal(['role']);
    expect(editor['selectedTeamIds']).to.deep.equal(['team']);
    expect(actions).to.deep.equal(['retry@example.com']);
  });

  it('does not reopen or apply old outcomes if closed and reopened while rechecking', async () => {
    const { host, editor } = await openEditor(invitations);
    const gate = delayed();
    const roles = (window.fetch as sinon.SinonStub).withArgs('/api/v1/roles');
    roles.onSecondCall().callsFake(async () => {
      await gate.wait;
      return Response.json({ roles: [{ id: 'old', name: 'old' }] });
    });
    invalidateApiCaches('refresh');
    await waitUntil(() => roles.calledTwice);
    const validation = editor['validation'];
    editor
      .shadowRoot!.querySelector<HTMLElement>(
        'sl-button[slot=footer][variant=default]'
      )!
      .click();
    await host.updateComplete;
    await editor.updateComplete;
    host
      .shadowRoot!.querySelector<HTMLElement>('view-header sl-button')!
      .click();
    await waitUntil(() => editor.open && !editor['isLoading']);
    editor['emailsText'] = 'new@example.com';
    gate.release();
    await validation;
    expect(editor['emailsText']).to.equal('new@example.com');
    expect(editor['roles'].map((role) => role.id)).to.deep.equal(['role']);
    expect(editor['selectedRoleIds']).to.deep.equal([]);
    expect(actions).to.deep.equal([]);
  });

  for (const expired of [false, true]) {
    it(`checks the same stored return during the editor's profile renewal (expired=${expired})`, async () => {
      resume(users);
      const started = Date.now();
      const clock = sinon.stub(Date, 'now').returns(started);
      const requests = window.fetch as sinon.SinonStub;
      const features = delayed();
      const reads = requests.withArgs('/api/v1/auth/users/me');
      requests
        .withArgs('/api/v1/features')
        .onFirstCall()
        .callsFake(async () => {
          await features.wait;
          return Response.json({
            features: { user_management: true, rbac: true },
          });
        });
      localStorage.setItem('refreshToken', 'original');
      reads.onSecondCall().resolves(new Response(null, { status: 401 }));
      requests.withArgs('/api/v1/auth/refresh').callsFake(async () => {
        if (expired) clock.returns(started + 3600000);
        return Response.json({
          access_token: syntheticSession('member', 2),
          refresh_token: 'next',
        });
      });
      const host = await fixture<UserManagementView>(
        html`<user-management-view></user-management-view>`
      );
      await waitUntil(() => reads.calledOnce);
      invalidateUserProfileCache();
      features.release();
      await waitUntil(
        () => !sessionStorage.getItem(draftKey) && !host['isLoading']
      );
      expect(localStorage.getItem('accessToken')).to.equal(
        syntheticSession('member', 2)
      );
      expect(dialog(host)?.open).to.equal(!expired);
      if (!expired) {
        const editor = dialog(host)!;
        await waitUntil(() => !editor['isLoading']);
        expect(editor['emailsText']).to.equal('retry@example.com');
        expect(editor['selectedRoleIds']).to.deep.equal(['role']);
        invalidateApiCaches('refresh');
        await waitUntil(() => !editor['isLoading'] && !host['isLoading']);
        expect(dialog(host) === editor && editor.open).to.equal(true);
      }
      expect(actions).to.deep.equal([]);
    });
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

  it('binds a checkout return to the person even when account and membership IDs match', async () => {
    const requests = window.fetch as sinon.SinonStub;
    const reads = requests.withArgs('/api/v1/auth/users/me');
    let person = 'original';
    reads.callsFake(async () =>
      Response.json({
        id: 'member',
        account_id: 'account',
        person_id: person,
        permissions,
      })
    );
    const { host, editor } = await openEditor(invitations);
    await editor.handleSendInvitations();
    let saved = '';
    requests
      .withArgs('/api/v1/billing/create-checkout-session')
      .callsFake(async () => {
        saved = sessionStorage.getItem(draftKey)!;
        return new Response(null, { status: 503 });
      });
    await editor['checkout']();
    expect(JSON.parse(saved).person_id).to.equal(person);
    host.remove();
    invalidateApiCaches();
    person = 'other';
    history.replaceState(null, '', users + '?invite=resume');
    sessionStorage.setItem(draftKey, saved);
    const returned = await fixture<UserManagementView>(
      html`<user-management-view></user-management-view>`
    );
    await waitUntil(() => !sessionStorage.getItem(draftKey));
    await returned.updateComplete;
    expect(dialog(returned)?.open).to.equal(false);
    expect(dialog(returned)?.['emailsText']).to.equal('');
    expect(actions).to.deep.equal(['retry@example.com']);
  });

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
    await editor.updateComplete;
    expect(editor.shadowRoot!.querySelector('.error-alert')?.textContent)
      .to.include('Ask a billing manager')
      .and.not.include('Start Team trial');
    await editor['checkout']();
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
    requests.withArgs('/api/v1/auth/refresh').resolves(
      Response.json({
        access_token: syntheticSession('member', 2),
        refresh_token: 'replacement',
      })
    );
    const host = await mount();
    await waitUntil(() => dialog(host)?.open);
    expect(localStorage.getItem('accessToken')).to.equal(
      syntheticSession('member', 2)
    );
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
      const link = root.querySelector('view-header a[href*="invitations"]');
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

  it('invalidates an old row and confirmation even if the renewed page can still invite', async () => {
    rows = [pending];
    const host = await mount();
    await waitUntil(() => host.shadowRoot!.querySelector('tbody tr'));
    const old = host['invitations'][0];
    const confirmation = host.handleCancelInvitation(old);
    rows = [];
    invalidateApiCaches('refresh');
    await waitUntil(() => !host['isLoading']);
    await answerConfirmDialog(true);
    await confirmation;
    await host.handleResendInvitation(old);
    expect(actions).to.deep.equal([]);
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
