import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import './join-invitation-view';

describe('Joining with an existing account', () => {
  let requests: sinon.SinonStub;
  const navigate = sinon.spy();
  const profile = {
    id: 'membership',
    account_id: 'account',
    person_id: 'person',
    email: 'member@example.com',
    permissions: [],
  };
  const originalUrl = location.href;
  beforeEach(() => {
    invalidateApiCaches();
    history.replaceState(history.state, '', '/join-invitation');
    navigate.resetHistory();
    sessionStorage.setItem('pendingInvitation', 'test-invitation');
    requests = sinon.stub(window, 'fetch').callsFake(async (url) => {
      const path = String(url);
      const json = (body: object): Response => Response.json(body);
      if (path.includes('/invitations/public/'))
        return json({
          is_valid: true,
          existing_account: true,
          organization_name: 'Example',
          email: 'member@example.com',
        });
      if (path.endsWith('/auth/users/me')) return json(profile);
      if (path.endsWith('/accept/existing'))
        return json({ account_id: 'workspace' });
      if (path.endsWith('/switch-account'))
        return json({ access_token: 'new', refresh_token: 'new-refresh' });
      return new Response(null, { status: 404 });
    });
  });
  afterEach(() => {
    history.replaceState(history.state, '', originalUrl);
    requests.restore();
    localStorage.clear();
    sessionStorage.clear();
    invalidateApiCaches();
  });
  async function mount(): Promise<ShadowRoot> {
    const view = await fixture(
      html`<join-invitation-view .navigate=${navigate}></join-invitation-view>`
    );
    await waitUntil(
      () => view.shadowRoot?.querySelector('sl-button'),
      'join action'
    );
    return view.shadowRoot!;
  }
  it('offers sign-in without redeeming the invitation', async () => {
    const root = await mount();
    expect(root.textContent).to.contain('Sign in to accept');
    root.querySelector<HTMLElement>('sl-button')!.click();
    expect(navigate.calledWith('/login')).to.equal(true);
    expect(localStorage.getItem('loginRedirect')).to.equal('/join-invitation');
    expect(sessionStorage.getItem('pendingInvitation')).to.equal(
      'test-invitation'
    );
    expect(requests.calledOnce).to.equal(true);
  });
  it('asks a different signed-in person to sign in as the invitee', async () => {
    localStorage.setItem('accessToken', 'other');
    requests
      .onSecondCall()
      .resolves(Response.json({ email: 'other@example.com' }));
    const root = await mount();
    expect(root.textContent).to.contain('Sign in to accept');
    expect(root.textContent).to.contain('member@example.com');
    expect(requests.callCount).to.equal(2);
  });

  it('keeps sign-in available if the optional profile request fails', async () => {
    localStorage.setItem('accessToken', 'current');
    requests.onSecondCall().resolves(new Response(null, { status: 503 }));
    const root = await mount();
    expect(root.textContent).to.contain('Example');
    expect(root.textContent).to.contain('Sign in to accept');
    root.querySelector<HTMLElement>('sl-button')!.click();
    expect(navigate.calledWith('/login')).to.equal(true);
    expect(requests.callCount).to.equal(2);
  });

  it('requires current existing-account eligibility before offering Join', async () => {
    localStorage.setItem('accessToken', 'current');
    requests.onFirstCall().resolves(
      Response.json({
        is_valid: true,
        existing_account: false,
        email: 'member@example.com',
      })
    );
    const view = await fixture(
      html`<join-invitation-view .navigate=${navigate}></join-invitation-view>`
    );
    await waitUntil(() => !view.shadowRoot!.querySelector('[role=status]'));
    expect(!!view.shadowRoot!.querySelector('sl-button')).to.equal(false);
    expect(requests.calledOnce).to.equal(true);
  });

  it('does not use a superseded invitation or remove its replacement', async () => {
    localStorage.setItem('accessToken', 'current');
    const root = await mount();
    sessionStorage.setItem('pendingInvitation', 'replacement');
    root.querySelector<HTMLElement>('sl-button')!.click();
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(requests.callCount).to.equal(2);
    expect(sessionStorage.getItem('pendingInvitation')).to.equal('replacement');
    expect(navigate.called).to.equal(false);
  });

  for (const change of ['disconnect', 'identity', 'replacement']) {
    it('does not switch after ' + change + ' during Join', async () => {
      localStorage.setItem('accessToken', 'current');
      let finish!: (value: Response) => void;
      requests
        .onCall(2)
        .returns(new Promise<Response>((resolve) => (finish = resolve)));
      const root = await mount();
      const button = root.querySelector<HTMLElement>('sl-button')!;
      button.click();
      button.click();
      await waitUntil(() => requests.callCount === 3);
      if (change === 'disconnect') root.host.remove();
      if (change === 'replacement')
        sessionStorage.setItem('pendingInvitation', 'replacement');
      if (change === 'identity') window.dispatchEvent(new Event('auth-change'));
      finish(Response.json({ account_id: 'workspace' }));
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(requests.callCount).to.equal(3);
      expect(navigate.called).to.equal(false);
      if (change === 'replacement')
        expect(sessionStorage.getItem('pendingInvitation')).to.equal(
          'replacement'
        );
    });
  }

  it('retires a successful redemption even when the switch target is missing', async () => {
    localStorage.setItem('accessToken', 'current');
    requests.onCall(2).resolves(Response.json({}));
    const root = await mount();
    root.querySelector<HTMLElement>('sl-button')!.click();
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(root.querySelector('[role=alert]')).to.exist;
    expect(!!root.querySelector('sl-button')).to.equal(false);
    expect(requests.callCount).to.equal(3);
    expect(sessionStorage.getItem('pendingInvitation')).to.equal(null);
  });

  for (const change of [
    'disconnect',
    'replacement proof',
    'replacement session',
  ]) {
    it('does not apply a late switch after ' + change, async () => {
      localStorage.setItem('accessToken', 'current');
      let finish!: (value: Response) => void;
      requests
        .onCall(3)
        .returns(new Promise<Response>((resolve) => (finish = resolve)));
      const root = await mount();
      root.querySelector<HTMLElement>('sl-button')!.click();
      await waitUntil(() => requests.callCount === 4);
      if (change === 'disconnect') root.host.remove();
      if (change === 'replacement proof')
        sessionStorage.setItem('pendingInvitation', 'other');
      if (change === 'replacement session')
        localStorage.setItem('accessToken', 'other');
      finish(Response.json({ access_token: 'late', refresh_token: 'late' }));
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(navigate.called).to.equal(false);
      expect(localStorage.getItem('accessToken')).to.equal(
        change === 'replacement session' ? 'other' : 'current'
      );
      if (change === 'replacement proof')
        expect(sessionStorage.getItem('pendingInvitation')).to.equal('other');
    });
  }

  it('offers sign-in after the server rejects an apparent address match', async () => {
    localStorage.setItem('accessToken', 'current');
    requests
      .onCall(2)
      .resolves(Response.json({ detail: 'test-invitation' }, { status: 403 }));
    const root = await mount();
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => root.textContent?.includes('Sign in to accept'));
    expect(root.textContent).not.to.contain('test-invitation');
    root.querySelector<HTMLElement>('sl-button')!.click();
    expect(navigate.calledWith('/login')).to.equal(true);
    expect(localStorage.getItem('loginRedirect')).to.equal('/join-invitation');
    expect(requests.callCount).to.equal(3);
  });

  it('explains changed invitation access without exposing the refusal payload', async () => {
    localStorage.setItem('accessToken', 'current');
    requests.onCall(2).resolves(
      Response.json(
        {
          detail: { code: 'invitation_scope_stale' },
        },
        { status: 409 }
      )
    );
    const root = await mount();
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('ask for a new invitation');
    expect(root.textContent).not.to.contain('invitation_scope_stale');
    expect(requests.callCount).to.equal(3);
  });

  it('requires a new validity check after an uncertain result', async () => {
    localStorage.setItem('accessToken', 'current');
    requests.onCall(2).rejects(new TypeError('Connection failed'));
    const root = await mount();
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('Reopen the invitation');
    expect(!!root.querySelector('sl-button')).to.equal(false);
    expect(navigate.called).to.equal(false);
  });

  for (const stage of ['load', 'accept', 'switch']) {
    it(`keeps the explicit Join and switch retry through renewal at ${stage}`, async () => {
      localStorage.setItem('accessToken', 'current');
      localStorage.setItem('refreshToken', 'inert');
      const path =
        stage === 'load'
          ? 'auth/users/me'
          : stage === 'accept'
            ? 'invitations/accept/existing'
            : 'auth/switch-account';
      let joins = 0,
        switches = 0,
        renewed = false;
      requests.callsFake(async (input) => {
        const url = String(input);
        if (url.includes('/invitations/public/'))
          return Response.json({
            is_valid: true,
            existing_account: true,
            email: profile.email,
          });
        if (url.endsWith('/auth/refresh')) {
          renewed = true;
          return Response.json({
            access_token: 'renewed',
            refresh_token: 'inert',
          });
        }
        if (url.endsWith(path) && !renewed)
          return new Response(null, { status: 401 });
        if (url.endsWith('auth/users/me')) return Response.json(profile);
        if (url.endsWith('accept/existing')) {
          joins++;
          return Response.json({ account_id: 'target' });
        }
        if (url.endsWith('switch-account')) {
          if (++switches === 1)
            return Response.json({ detail: 'Try again' }, { status: 503 });
          return Response.json({
            access_token: 'switched',
            refresh_token: 'inert',
          });
        }
        throw new Error('Unexpected request');
      });
      const root = await mount();
      const click = (): void =>
        root.querySelector<HTMLElement>('sl-button')!.click();
      expect(joins).to.equal(0);
      click();
      await waitUntil(() => root.textContent!.includes('Open workspace'));
      invalidateApiCaches('refresh');
      await new Promise((resolve) => setTimeout(resolve, 0));
      click();
      await waitUntil(() => navigate.called);
      expect(renewed).to.equal(true);
      expect(joins).to.equal(1);
      expect(switches).to.equal(2);
      expect(sessionStorage.getItem('pendingInvitation')).to.be.null;
    });
  }

  it('drops a changed membership during an outstanding Join even on refresh', async () => {
    localStorage.setItem('accessToken', 'current');
    let reply!: (value: Response) => void;
    requests
      .onCall(2)
      .returns(new Promise<Response>((resolve) => (reply = resolve)));
    const root = await mount();
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => requests.callCount === 3);
    requests
      .onCall(3)
      .resolves(Response.json({ ...profile, id: 'replacement' }));
    invalidateApiCaches('refresh');
    reply(Response.json({ account_id: 'target' }));
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(
      requests
        .getCalls()
        .some((c) => String(c.args[0]).endsWith('switch-account'))
    ).to.be.false;
    expect(navigate.called).to.be.false;
  });

  it('retries only the switch once the invitation has been redeemed', async () => {
    localStorage.setItem('accessToken', 'current');
    requests
      .onCall(3)
      .resolves(Response.json({ detail: 'Try again.' }, { status: 503 }));
    const root = await mount();
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('Open workspace');
    expect(root.textContent).to.contain('Try again.');
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => navigate.calledWith('/console'));
    expect(
      requests
        .getCalls()
        .slice(2)
        .map((call) => call.args[0])
    ).to.deep.equal([
      '/api/v1/invitations/accept/existing',
      '/api/v1/auth/switch-account',
      '/api/v1/auth/switch-account',
    ]);
  });

  it('waits for Join, redeems only the token and switches workspace', async () => {
    localStorage.setItem('accessToken', 'current');
    const root = await mount();
    expect(root.textContent).to.contain('Join Example');
    expect(root.querySelector('input')).to.equal(null);
    expect(requests.callCount).to.equal(2);
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(
      () => navigate.called || root.querySelector('[role=alert]')
    );
    expect(navigate.calledWith('/console')).to.equal(true);
    const posts = requests
      .getCalls()
      .filter((call) => call.args[1]?.method === 'POST');
    expect(posts.map((call) => JSON.parse(call.args[1].body))).to.deep.equal([
      { token: 'test-invitation' },
      { account_id: 'workspace' },
    ]);
    expect(localStorage.getItem('accessToken')).to.equal('new');
    expect(sessionStorage.getItem('pendingInvitation')).to.equal(null);
  });
});
