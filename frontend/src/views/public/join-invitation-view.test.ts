import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import './join-invitation-view';

describe('Joining with an existing account', () => {
  let requests: sinon.SinonStub;
  const navigate = sinon.spy();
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
          organization_name: 'Example',
          email: 'member@example.com',
        });
      if (path.endsWith('/auth/users/me'))
        return json({ email: 'member@example.com' });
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
