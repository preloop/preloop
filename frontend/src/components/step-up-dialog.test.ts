import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { memberToken } from '../test-helpers/member-token';
import { StepUpDialog, requestStepUp } from './step-up-dialog';
import { fetchWithAuth } from '../api';
import { Router } from '../router';

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('Shared step-up', () => {
  beforeEach(() => {
    localStorage.setItem('accessToken', memberToken(1));
  });
  afterEach(() => {
    document.querySelectorAll('step-up-dialog').forEach((el) => el.remove());
    sinon.restore();
    localStorage.clear();
  });

  // protects=fresh proof replaces tokens; fails_when=dialog completes without
  // server verification; no_claim=server responses are stubbed.
  it('verifies a code and returns fresh tokens', async () => {
    const fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input) =>
        String(input).endsWith('/step-up')
          ? json({ access_token: memberToken(2), refresh_token: 'new-refresh' })
          : json({ features: {} })
      );
    const dialog = await fixture<StepUpDialog>(
      html`<step-up-dialog></step-up-dialog>`
    );
    const result = dialog.ask(['totp']);
    await dialog.updateComplete;
    dialog.shadowRoot
      ?.querySelector('form')
      ?.dispatchEvent(new Event('submit', { cancelable: true }));
    let resolved: boolean | undefined;
    void result.then((value) => {
      resolved = value;
    });
    await waitUntil(
      () => resolved !== undefined,
      'proof did not settle: ' + fetchStub.callCount
    );
    expect(resolved).to.equal(true);
    expect(localStorage.getItem('accessToken')).to.equal(memberToken(2));
    expect(
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).endsWith('/step-up')).length
    ).to.equal(1);
  });

  // protects=the result of the retried action is never shown under the
  // step-up dialog; fails_when=the proof resolves while "Confirm it's you" is
  // still on screen; no_claim=server responses are stubbed.
  it('closes before the caller sees the accepted proof', async () => {
    sinon
      .stub(window, 'fetch')
      .callsFake(async (input) =>
        String(input).endsWith('/step-up')
          ? json({ access_token: memberToken(2), refresh_token: 'new-refresh' })
          : json({ features: {} })
      );
    const dialog = await fixture<StepUpDialog>(
      html`<step-up-dialog></step-up-dialog>`
    );
    const order: string[] = [];
    const result = dialog.ask(['totp']);
    await dialog.updateComplete;
    const inner = dialog.shadowRoot!.querySelector('sl-dialog')!;
    await waitUntil(() => inner.hasAttribute('open'));
    inner.addEventListener('sl-after-hide', () => order.push('hidden'));
    void result.then(() => {
      order.push(inner.hasAttribute('open') ? 'resolved-open' : 'resolved');
    });
    dialog.shadowRoot
      ?.querySelector('form')
      ?.dispatchEvent(new Event('submit', { cancelable: true }));
    await waitUntil(() => order.some((step) => step.startsWith('resolved')));
    expect(await result).to.equal(true);
    expect(order).to.deep.equal(['hidden', 'resolved']);
  });

  // protects=one retry and visible second failure; fails_when=recursive prompts
  // or a hidden refusal; no_claim=server responses are stubbed.
  it('retries the original request once and surfaces a second failure', async () => {
    let actions = 0;
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      if (String(input).endsWith('/step-up'))
        return json({
          access_token: memberToken(2),
          refresh_token: 'new-refresh',
        });
      if (String(input) !== '/api/v1/sensitive') return json({ features: {} });
      actions++;
      return json(
        { detail: { code: 'step_up_required', methods: ['totp'] } },
        401
      );
    });
    const request = fetchWithAuth('/api/v1/sensitive', { method: 'DELETE' });
    await waitUntil(() => !!document.querySelector('step-up-dialog'));
    const dialog = document.querySelector<StepUpDialog>('step-up-dialog')!;
    await dialog.updateComplete;
    dialog.shadowRoot
      ?.querySelector('form')
      ?.dispatchEvent(new Event('submit', { cancelable: true }));
    expect((await request).status).to.equal(401);
    expect(actions).to.equal(2);
  });

  for (const change of ['account', 'logout', 'replacement']) {
    it('discards a stale step-up proof after ' + change, async () => {
      localStorage.setItem('refreshToken', 'original');
      let actions = 0;
      let proofs = 0;
      sinon.stub(window, 'fetch').callsFake(async (input) => {
        if (String(input).endsWith('/step-up')) {
          proofs++;
          if (change === 'logout') localStorage.clear();
          if (change === 'replacement')
            localStorage.setItem('refreshToken', 'replacement');
          return json({
            access_token: memberToken(
              2,
              'member',
              change === 'account' ? 'other' : 'account'
            ),
            refresh_token: 'renewed',
          });
        }
        if (String(input) !== '/api/v1/sensitive')
          return json({ features: {} });
        actions++;
        return json(
          { detail: { code: 'step_up_required', methods: ['totp'] } },
          401
        );
      });
      const verifySession = sinon.spy(async () => true);
      const request = fetchWithAuth('/api/v1/sensitive', {
        method: 'DELETE',
        verifySession,
      });
      await waitUntil(() => !!document.querySelector('step-up-dialog'));
      const dialog = document.querySelector<StepUpDialog>('step-up-dialog')!;
      await dialog.updateComplete;
      dialog
        .shadowRoot!.querySelector('form')!
        .dispatchEvent(new Event('submit', { cancelable: true }));
      expect((await request).status).to.equal(401);
      expect(proofs).to.equal(1);
      expect(actions).to.equal(1);
      expect(verifySession.called).to.be.false;
      expect(localStorage.getItem('accessToken')).to.equal(
        change === 'logout' ? null : memberToken(1)
      );
      expect(localStorage.getItem('refreshToken')).to.equal(
        change === 'logout'
          ? null
          : change === 'replacement'
            ? 'replacement'
            : 'original'
      );
    });
  }

  it('does not send a passkey proof after the account changes during the prompt', async () => {
    const other = memberToken(2, 'member', 'other');
    let verifications = 0;
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.endsWith('/auth/users/me'))
        return json({ account_id: 'account' });
      if (url.endsWith('/authenticate/options'))
        return json({
          options: { challenge: 'YQ' },
          challenge_token: 'synthetic',
        });
      if (url.endsWith('/authenticate/verify')) {
        verifications++;
        return json({ access_token: memberToken(3), refresh_token: 'next' });
      }
      return json({ features: {} });
    });
    const prompt = sinon
      .stub(navigator.credentials, 'get')
      .callsFake(async () => {
        localStorage.setItem('accessToken', other);
        return {
          id: 'key',
          rawId: new ArrayBuffer(1),
          type: 'public-key',
          response: {
            clientDataJSON: new ArrayBuffer(1),
            authenticatorData: new ArrayBuffer(1),
            signature: new ArrayBuffer(1),
            userHandle: null,
          },
          getClientExtensionResults: () => ({}),
        } as unknown as PublicKeyCredential;
      });
    const dialog = await fixture<StepUpDialog>(
      html`<step-up-dialog></step-up-dialog>`
    );
    const result = dialog.ask(['passkey']);
    await dialog.updateComplete;
    dialog.shadowRoot!.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => prompt.calledOnce && !dialog['busy']);
    expect(verifications).to.equal(0);
    expect(await result).to.equal(false);
    expect(localStorage.getItem('accessToken')).to.equal(other);
  });

  it('shares one prompt only within the session that opened it', async () => {
    sinon.stub(window, 'fetch').callsFake(async () => json({ features: {} }));
    const first = requestStepUp(['totp']);
    const same = requestStepUp(['totp']);
    localStorage.setItem('accessToken', memberToken(2, 'other'));
    const other = requestStepUp(['totp']);
    const dialog = document.querySelector<StepUpDialog>('step-up-dialog')!;
    await dialog.updateComplete;
    dialog
      .shadowRoot!.querySelector<HTMLElement>('sl-button[slot="footer"]')!
      .click();
    expect(await first).to.be.false;
    expect(same === first).to.be.true;
    expect(other === first).to.be.false;
    expect(await other).to.be.false;
    expect(document.querySelectorAll('step-up-dialog').length).to.equal(1);
  });

  it('does not prompt for a challenge from a replaced session', async () => {
    const fetchStub = sinon.stub(window, 'fetch').callsFake(async () => {
      localStorage.setItem('refreshToken', 'changed');
      return json(
        { detail: { code: 'step_up_required', methods: ['totp'] } },
        401
      );
    });
    const ask = sinon.stub(StepUpDialog.prototype, 'ask').resolves(false);
    expect(
      (await fetchWithAuth('/api/v1/sensitive', { method: 'PUT' })).status
    ).to.equal(401);
    expect(ask.called).to.be.false;
    expect(fetchStub.calledOnce).to.be.true;
  });

  // protects=cancel never executes the action again; fails_when=cancel retries;
  // no_claim=server responses are stubbed.
  it('returns the original refusal on cancellation', async () => {
    const fetchStub = sinon
      .stub(window, 'fetch')
      .resolves(
        json({ detail: { code: 'step_up_required', methods: ['enroll'] } }, 401)
      );
    const request = fetchWithAuth('/api/v1/sensitive', { method: 'DELETE' });
    await waitUntil(() => !!document.querySelector('step-up-dialog'));
    const dialog = document.querySelector<StepUpDialog>('step-up-dialog')!;
    await dialog.updateComplete;
    dialog.shadowRoot
      ?.querySelector<HTMLElement>('sl-button[slot="footer"]')
      ?.click();
    expect((await request).status).to.equal(401);
    expect(
      fetchStub
        .getCalls()
        .filter((call) => call.args[0] === '/api/v1/sensitive').length
    ).to.equal(1);
  });
  // protects=first-factor bootstrap has a usable fresh-login path;
  // fails_when=login method leaves no action; no_claim=server is stubbed.
  it('returns to login when the first factor needs fresh authentication', async () => {
    const navigate = sinon.stub(Router, 'go');
    const dialog = await fixture<StepUpDialog>(
      html`<step-up-dialog></step-up-dialog>`
    );
    const result = dialog.ask(['login']);
    await dialog.updateComplete;
    Array.from(dialog.shadowRoot!.querySelectorAll<HTMLElement>('sl-button'))
      .find((button) => button.textContent?.includes('Sign in again'))!
      .click();
    expect(await result).to.equal(false);
    expect(navigate.calledWith('/login')).to.equal(true);
    expect(localStorage.getItem('loginRedirect')).to.equal(
      location.pathname + location.search
    );
  });
});
