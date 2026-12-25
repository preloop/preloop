import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import '../../../components/view-header.ts';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import { invalidateApiCaches } from '../../../api';
import './security-view';
import type { SecurityView } from './security-view';

describe('SecurityView', () => {
  let fetchStub: sinon.SinonStub;

  const cliSessions = [
    {
      id: 'aaaaaaaa-0000-0000-0000-000000000001',
      created_at: '2026-09-01T10:00:00',
      last_seen_at: '2026-09-27T08:00:00+00:00',
      user_agent: 'preloop-cli/0.17.0',
      hostname: 'laptop.example.com',
      current: false,
    },
    {
      id: 'aaaaaaaa-0000-0000-0000-000000000002',
      created_at: '2026-09-02T10:00:00',
      last_seen_at: null,
      user_agent: null,
      hostname: 'build-host',
      current: false,
    },
  ];

  function createFetchStub(
    opts: { changeFails?: boolean; withCliSessions?: boolean } = {}
  ) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (
          url.includes('/api/v1/auth/sessions/revoke-all') &&
          method === 'POST'
        ) {
          return new Response(JSON.stringify({ auth_generation: 1 }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (
          opts.withCliSessions &&
          url.endsWith('/api/v1/auth/sessions/cli') &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify(cliSessions), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (
          opts.withCliSessions &&
          url.includes('/api/v1/auth/sessions/cli/') &&
          method === 'DELETE'
        ) {
          return new Response(null, { status: 204 });
        }

        if (
          url.includes('/api/v1/auth/users/me/password') &&
          method === 'PUT'
        ) {
          if (opts.changeFails) {
            return new Response(JSON.stringify({ detail: 'Wrong password' }), {
              status: 400,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return new Response(null, { status: 204 });
        }

        return new Response(JSON.stringify({ detail: `Unhandled: ${url}` }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        });
      });
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });

  afterEach(() => {
    fetchStub?.restore();
    localStorage.clear();
    resetConfirmDialogForTests();
  });

  it('renders the change password form', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header?.getAttribute('headerText')).to.equal('Security');
    expect(element.shadowRoot?.textContent).to.contain('Change password');
    const inputs = element.shadowRoot?.querySelectorAll('sl-input');
    expect(inputs?.length).to.equal(3);
  });

  it('validates minimum new password length', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;

    (element as any).currentPassword = 'oldpassword';
    (element as any).newPassword = 'short';
    (element as any).confirmNewPassword = 'short';
    await (element as any).handleChangePassword(new Event('submit'));
    await element.updateComplete;

    expect((element as any).changePasswordMessage).to.contain(
      'at least 8 characters'
    );
    // Validation should short-circuit before any password change request.
    const pwCall = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).includes('/users/me/password'));
    expect(pwCall, 'no password request should be made').to.not.exist;
  });

  it('validates matching new passwords', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;

    (element as any).currentPassword = 'oldpassword';
    (element as any).newPassword = 'newpassword1';
    (element as any).confirmNewPassword = 'newpassword2';
    await (element as any).handleChangePassword(new Event('submit'));
    await element.updateComplete;

    expect((element as any).changePasswordMessage).to.contain('do not match');
  });

  it('changes the password successfully', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;

    (element as any).currentPassword = 'oldpassword';
    (element as any).newPassword = 'newpassword1';
    (element as any).confirmNewPassword = 'newpassword1';
    await (element as any).handleChangePassword(new Event('submit'));
    await element.updateComplete;

    expect((element as any).changePasswordMessage).to.contain(
      'Password changed successfully'
    );
    expect((element as any).newPassword).to.equal('');
    // protects=the sign-in page explains the ended session (L1-3).
    expect(sessionStorage.getItem('preloop.signInNotice')).to.equal(
      'password_changed'
    );
    sessionStorage.clear();
  });

  it('reports a failed password change', async () => {
    fetchStub = createFetchStub({ changeFails: true });
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;

    (element as any).currentPassword = 'oldpassword';
    (element as any).newPassword = 'newpassword1';
    (element as any).confirmNewPassword = 'newpassword1';
    await (element as any).handleChangePassword(new Event('submit'));
    await element.updateComplete;

    expect((element as any).changePasswordMessage).to.contain(
      'Failed to change password'
    );
  });

  it('signs out everywhere after confirmation', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;
    await element.updateComplete;
    const navigate = sinon.stub(element as any, '_navigate');

    (
      element.shadowRoot?.querySelector(
        '[data-testid="sign-out-everywhere"]'
      ) as HTMLElement
    ).click();

    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog')!;
    const confirmBtn = dialog.shadowRoot?.querySelector(
      '[data-testid="confirm-dialog-confirm"]'
    ) as HTMLElement;
    expect(confirmBtn, 'expected the danger confirm control').to.exist;
    confirmBtn.click();

    await waitUntil(() => navigate.called, 'local sign-out');

    const call = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).includes('/auth/sessions/revoke-all'));
    expect(call, 'expected revoke-all POST').to.exist;
    expect((call?.args[1]?.method || '').toUpperCase()).to.equal('POST');
    // The revoke already ended the session; no server sign out follows.
    expect(
      fetchStub
        .getCalls()
        .some((c) => String(c.args[0]) === '/api/v1/auth/logout')
    ).to.equal(false);
    expect(localStorage.getItem('accessToken')).to.equal(null);
    expect(localStorage.getItem('refreshToken')).to.equal(null);
    expect(navigate).to.have.been.calledWith('/');
  });

  it('lists CLI logins and revokes one', async () => {
    fetchStub = createFetchStub({ withCliSessions: true });
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;
    await waitUntil(
      () => element.shadowRoot?.querySelector('[data-testid="cli-sessions"]'),
      'CLI logins card'
    );

    const card = element.shadowRoot!.querySelector(
      '[data-testid="cli-sessions"]'
    )!;
    expect(card.textContent).to.contain('laptop.example.com');
    expect(card.textContent).to.contain('build-host');

    const buttons = card.querySelectorAll('[data-testid="revoke-cli-session"]');
    expect(buttons.length).to.equal(2);
    (buttons[1] as HTMLElement).click();

    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog')!;
    await waitUntil(
      () => dialog.shadowRoot?.textContent?.includes('build-host'),
      'dialog names the host'
    );
    (
      dialog.shadowRoot?.querySelector(
        '[data-testid="confirm-dialog-confirm"]'
      ) as HTMLElement
    ).click();

    await waitUntil(
      () =>
        !element.shadowRoot
          ?.querySelector('[data-testid="cli-sessions"]')
          ?.textContent?.includes('build-host'),
      'revoked row removed'
    );
    const call = fetchStub
      .getCalls()
      .find(
        (c) =>
          String(c.args[0]).includes(
            '/api/v1/auth/sessions/cli/aaaaaaaa-0000-0000-0000-000000000002'
          ) && (c.args[1]?.method || '').toUpperCase() === 'DELETE'
      );
    expect(call, 'expected DELETE for the revoked session').to.exist;
    expect(
      element.shadowRoot?.querySelector('[data-testid="cli-sessions"]')
        ?.textContent
    ).to.contain('laptop.example.com');
  });

  it('keeps the CLI login when the revoke is cancelled', async () => {
    fetchStub = createFetchStub({ withCliSessions: true });
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;
    await waitUntil(
      () => element.shadowRoot?.querySelector('[data-testid="cli-sessions"]'),
      'CLI logins card'
    );

    (
      element.shadowRoot!.querySelectorAll(
        '[data-testid="revoke-cli-session"]'
      )[1] as HTMLElement
    ).click();
    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog')!;
    await waitUntil(
      () => dialog.shadowRoot?.querySelector('sl-button:not([data-testid])'),
      'cancel control'
    );
    (
      dialog.shadowRoot!.querySelector(
        'sl-button:not([data-testid])'
      ) as HTMLElement
    ).click();
    await new Promise((resolve) => setTimeout(resolve, 50));

    const deletes = fetchStub
      .getCalls()
      .filter((c) => (c.args[1]?.method || '').toUpperCase() === 'DELETE');
    expect(deletes).to.have.length(0);
    expect(
      element.shadowRoot?.querySelector('[data-testid="cli-sessions"]')
        ?.textContent
    ).to.contain('build-host');
  });
});

describe('SecurityView passkey-only switch', () => {
  let fetchStub: sinon.SinonStub;
  let putBodies: unknown[];

  function token(claims: Record<string, unknown>): string {
    const body = btoa(JSON.stringify({ sub: 'u1', ...claims }))
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/, '');
    return `header.${body}.signature`;
  }

  function stubServer(enabled: boolean) {
    putBodies = [];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        if (url.endsWith('/features')) {
          return Response.json({ features: { passkeys: true } });
        }
        if (url.endsWith('/auth/webauthn/credentials')) {
          return Response.json([
            { id: 'p1', name: 'Laptop', created_at: '2026-11-01T10:00:00Z' },
          ]);
        }
        if (url.endsWith('/auth/webauthn/passkey-only') && method === 'GET') {
          return Response.json({ enabled, passkey_count: 1 });
        }
        if (url.endsWith('/auth/webauthn/passkey-only') && method === 'PUT') {
          putBodies.push(JSON.parse(String(init?.body)));
          return Response.json({
            enabled: true,
            access_token: 'new-access',
            refresh_token: 'new-refresh',
            token_type: 'bearer',
            expires_in: 1800,
          });
        }
        return Response.json({ detail: `Unhandled: ${url}` }, { status: 500 });
      });
  }

  async function render(): Promise<SecurityView> {
    const element = (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;
    await waitUntil(
      () => switchOf(element),
      'the passkey-only switch never rendered'
    );
    return element;
  }

  function switchOf(element: SecurityView): any {
    return element.shadowRoot?.querySelector(
      '[data-testid="passkey-only-switch"]'
    );
  }

  afterEach(() => {
    fetchStub?.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  // protects=the switch shows what the server says; fails_when=it renders
  // unchecked for an enabled account or is disabled in a fresh passkey
  // session; no_claim=the server is a fetch stub.
  it('reflects the server state in a fresh passkey session', async () => {
    localStorage.setItem(
      'accessToken',
      token({ amr: ['passkey'], auth_time: Math.floor(Date.now() / 1000) })
    );
    stubServer(true);
    const element = await render();

    const control = switchOf(element);
    expect(control).to.exist;
    expect(control.checked).to.equal(true);
    expect(control.disabled).to.equal(false);
    expect(
      element.shadowRoot?.querySelector('[data-testid="passkey-only"]')
        ?.textContent
    ).to.contain('If you lose every passkey');
  });

  // protects=password sessions can start the shared step-up flow;
  // fails_when=the switch is disabled or the confirmation hint is absent;
  // no_claim=server proof enforcement is tested in the backend suite.
  it('offers identity confirmation in a password session', async () => {
    localStorage.setItem(
      'accessToken',
      token({ amr: ['password'], auth_time: Math.floor(Date.now() / 1000) })
    );
    stubServer(false);
    const element = await render();

    expect(switchOf(element).checked).to.equal(false);
    expect(switchOf(element).disabled).to.equal(false);
    expect(
      element.shadowRoot?.querySelector('[data-testid="passkey-only-reason"]')
        ?.textContent
    ).to.contain('confirm your identity');
  });

  // protects=enabling replaces this session's tokens with the returned pair;
  // fails_when=no PUT is sent, or the old tokens stay in storage (they stop
  // working once the setting is on); no_claim=the server is a fetch stub.
  it('enables and stores the fresh token pair', async () => {
    localStorage.setItem(
      'accessToken',
      token({ amr: ['passkey'], auth_time: Math.floor(Date.now() / 1000) })
    );
    stubServer(false);
    const element = await render();

    const control = switchOf(element);
    control.checked = true;
    control.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => (element as any).passkeyOnly === true);

    expect(putBodies).to.deep.equal([{ enabled: true }]);
    expect(localStorage.getItem('accessToken')).to.equal('new-access');
    expect(localStorage.getItem('refreshToken')).to.equal('new-refresh');
  });

  it('keeps Manage passkeys the only filled button in the new console', async () => {
    const { setNewConsoleForTest, resetConsolePreferencesForTest } =
      await import('../../../utils/console-preferences');
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/features'))
          return Response.json({
            features: {
              passkeys: true,
              mfa_totp: true,
              strong_sign_in_policy: true,
            },
          });
        if (url.includes('/auth/users/me'))
          return Response.json({ id: 'u1', account_id: 'a1' });
        if (url.includes('/auth/mfa/status'))
          return Response.json({
            totp_enabled: false,
            recovery_codes_remaining: 0,
          });
        if (url.includes('/sign-in-policy'))
          return Response.json({
            policy: 'off',
            step_up_window_minutes: 0,
            members_total: 1,
            members_pending_total: 0,
            members_offset: 0,
            members_limit: 50,
            members_with_factor: 0,
            members_with_totp: 0,
            members_sso: 0,
            members_pending: [],
            members: [],
          });
        if (url.endsWith('/auth/webauthn/credentials'))
          return Response.json([]);
        if (url.includes('/auth/webauthn/passkey-only'))
          return Response.json({ enabled: false, passkey_count: 0 });
        return Response.json([]);
      });
    try {
      const element = (await fixture(
        html`<security-view></security-view>`
      )) as SecurityView;
      const primaries = (root: ShadowRoot): Element[] => [
        ...root.querySelectorAll('sl-button[variant="primary"]'),
        ...[...root.querySelectorAll('*')].flatMap((el) =>
          el.shadowRoot && !el.localName.startsWith('sl-')
            ? primaries(el.shadowRoot)
            : []
        ),
      ];
      const text = (root: ShadowRoot): string =>
        [...root.querySelectorAll('*')]
          .map((el) => (el.shadowRoot ? text(el.shadowRoot) : ''))
          .join(' ') + (root.textContent ?? '');
      await waitUntil(
        () =>
          text(element.shadowRoot!).includes('Set up authenticator app') &&
          text(element.shadowRoot!).includes('Save policy') &&
          text(element.shadowRoot!).includes('Add passkey'),
        'security sections rendered'
      );
      const filled = primaries(element.shadowRoot!).map((b) =>
        b.textContent!.trim()
      );
      expect(filled).to.deep.equal(['Manage passkeys']);
    } finally {
      resetConsolePreferencesForTest();
    }
  });
});

describe('SecurityView after a failed read', () => {
  const answers: Record<string, unknown> = {
    '/features': {
      features: {
        passkeys: true,
        mfa_totp: true,
        strong_sign_in_policy: true,
      },
    },
    '/auth/webauthn/credentials': [
      { id: 'p1', name: 'Laptop', created_at: '2026-11-01T10:00:00Z' },
    ],
    '/auth/webauthn/passkey-only': { enabled: false, passkey_count: 1 },
    '/auth/sessions/cli': [],
    '/auth/mfa/status': { totp_enabled: false, recovery_codes_remaining: 0 },
    '/auth/users/me': { id: 'u1', account_id: 'a1' },
    '/sign-in-policy': {
      policy: 'off',
      step_up_window_minutes: 0,
      members_total: 1,
      members_pending_total: 0,
      members_offset: 0,
      members_limit: 50,
      members_with_factor: 0,
      members_with_totp: 0,
      members_sso: 0,
      members_pending: [],
      members: [],
    },
  };
  /** Paths that fail, with how: no connection, or a status. */
  let broken: Record<string, 'offline' | number>;

  beforeEach(() => {
    broken = {};
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const path = String(input).split('?')[0];
      const known = Object.keys(answers).find((name) => path.endsWith(name));
      if (!known) return Response.json({ detail: 'not here' }, { status: 404 });
      const how = broken[known];
      // Long enough to see the page wait for the answer.
      if (how) await new Promise((done) => setTimeout(done, 120));
      if (how === 'offline') throw new TypeError('Failed to fetch');
      if (how) return Response.json({ detail: 'x' }, { status: how });
      return Response.json(answers[known]);
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  /** Every text on the page, through the cards' own shadow roots. */
  function text(root: ShadowRoot): string {
    return [
      root.textContent ?? '',
      ...[...root.querySelectorAll('*')].map((el) =>
        el.shadowRoot ? text(el.shadowRoot) : ''
      ),
    ]
      .join(' ')
      .replace(/\s+/g, ' ');
  }
  function notices(root: ShadowRoot): HTMLElement[] {
    return [...root.querySelectorAll<HTMLElement>('*')].flatMap((el) => [
      ...(el.localName === 'read-failed' ? [el] : []),
      ...(el.shadowRoot ? notices(el.shadowRoot) : []),
    ]);
  }
  const all = (element: SecurityView) => text(element.shadowRoot!);
  async function render(): Promise<SecurityView> {
    return (await fixture(
      html`<security-view></security-view>`
    )) as SecurityView;
  }
  const button = (notice: HTMLElement) =>
    notice.shadowRoot!.querySelector<HTMLElement>('sl-button')!;
  function focused(): Element | null {
    let active = document.activeElement;
    while (active?.shadowRoot?.activeElement)
      active = active.shadowRoot.activeElement;
    return active;
  }

  for (const [path, said, loaded] of [
    ['/features', 'Your passkeys could not be loaded.', 'Add passkey'],
    [
      '/auth/webauthn/credentials',
      'Your passkeys could not be loaded.',
      'Add passkey',
    ],
    [
      '/auth/webauthn/passkey-only',
      'Whether a passkey is required to sign in could not be loaded.',
      'Require a passkey to sign in',
    ],
    [
      '/auth/sessions/cli',
      'Your CLI logins could not be loaded.',
      'No active CLI logins.',
    ],
    [
      '/auth/mfa/status',
      'Your authenticator settings could not be loaded.',
      'Set up authenticator app',
    ],
    [
      '/sign-in-policy',
      'The account sign-in policy could not be loaded.',
      'Save policy',
    ],
  ] as const) {
    for (const how of ['offline', 500] as const)
      it(`says so and loads again: ${path} ${how}`, async () => {
        broken[path] = how;
        const element = await render();
        await waitUntil(() => all(element).includes(said));
        expect(all(element)).not.to.contain(loaded);

        const notice = () =>
          notices(element.shadowRoot!).find(
            (el) => (el as any).message === said
          )!;
        // Still failing: the notice and the focus stay where they are.
        button(notice()).focus();
        const before = focused();
        button(notice()).click();
        await waitUntil(() => all(element).includes('Trying again…'));
        await waitUntil(() => all(element).includes(said));
        await new Promise((done) => setTimeout(done, 60));
        expect(focused()).to.equal(before);

        delete broken[path];
        button(notice()).click();
        await waitUntil(() => all(element).includes(loaded));
        await waitUntil(() => focused()?.localName === 'h3');
        expect(all(element)).not.to.contain(said);
      });
  }

  it('leaves out what the server does not offer', async () => {
    Object.assign(broken, {
      '/auth/webauthn/credentials': 404,
      '/auth/sessions/cli': 404,
      '/sign-in-policy': 403,
    });
    const element = await render();
    await waitUntil(() => all(element).includes('Set up authenticator app'));
    await new Promise((done) => setTimeout(done, 60));
    expect(notices(element.shadowRoot!)).to.have.length(0);
    for (const card of ['Passkeys', 'CLI logins', 'Account sign-in policy'])
      expect(all(element), card).not.to.contain(card);
  });

  for (const status of [403, 404])
    it(`says nothing when the feature list answers ${status}`, async () => {
      broken['/features'] = status;
      const element = await render();
      await waitUntil(() => all(element).includes('No active CLI logins.'));
      await new Promise((done) => setTimeout(done, 200));
      expect(all(element)).not.to.contain('could not be loaded');
      expect(notices(element.shadowRoot!)).to.have.length(0);
      expect(all(element)).not.to.contain('Add passkey');
      expect(all(element)).to.contain('Set up authenticator app');
    });

  it('leaves out passkeys that are switched off, also after a failure', async () => {
    broken['/features'] = 'offline';
    const element = await render();
    await waitUntil(() => all(element).includes('Your passkeys could not'));
    const features = answers['/features'];
    try {
      answers['/features'] = { features: { passkeys: false } };
      delete broken['/features'];
      button(
        element.shadowRoot!.querySelector<HTMLElement>(
          '[data-testid="passkeys-failed"] read-failed'
        )!
      ).click();
      await waitUntil(
        () =>
          !element.shadowRoot!.querySelector('[data-testid="passkeys-failed"]')
      );
      expect(element.shadowRoot!.querySelector('#passkeys')).to.equal(null);
    } finally {
      answers['/features'] = features;
    }
  });

  it('leaves the focus alone when the person moved it during a retry', async () => {
    broken['/auth/sessions/cli'] = 'offline';
    const element = await render();
    await waitUntil(() => all(element).includes('Your CLI logins could not'));
    const notice = notices(element.shadowRoot!).find((el) =>
      (el as any).message.includes('CLI')
    )!;
    button(notice).focus();
    delete broken['/auth/sessions/cli'];
    button(notice).click();
    const other = element.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="sign-out-everywhere"]'
    )!;
    other.focus();
    const chosen = focused();
    await waitUntil(() => all(element).includes('No active CLI logins.'));
    await new Promise((done) => setTimeout(done, 60));
    expect(focused()).to.equal(chosen);
  });
});
