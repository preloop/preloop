import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { createInvitation, repriceCost, updateUser, createUser } from './api';
import { ConsoleReadCache } from './console-read-cache';
import { setConsoleSession } from './console-session';
import { repricePastUsage } from './spend-api';
import { memberToken } from './test-helpers/member-token';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from './utils/console-preferences';
import './views/authed/model-history';
import './components/step-up-dialog';
import type { ModelPriceHistory } from './views/authed/model-history';
import type { StepUpDialog } from './components/step-up-dialog';

const invite = '/api/v1/invitations/reviewed/create';
const reprice = '/api/v1/cost/reprice/reviewed';
const range = {
  start_date: '2026-01-01T00:00:00Z',
  end_date: '2026-01-02T00:00:00Z',
  only_unpriced: true,
};
const totals = {
  rows_examined: 1,
  rows_skipped: 0,
  rows_updated: 1,
  cost_before: 0,
  cost_after: 1,
};
const review = { ...totals, dry_run: true, preview_token: 'preview' };
const email = 'invite@example.com';
const receipt = {
  id: 'pending',
  email,
  email_sent: true,
  status: 'pending',
  account_id: 'account',
  invited_by: 'member',
  no_tools: true,
  tool_set_id: 'empty',
  workflow_id: 'workflow',
  role_ids: null,
  team_ids: 'team',
  scope_digest: 'scope',
};
const scope = {
  email,
  no_tools: true,
  workflow_id: 'workflow',
  team_ids: ['team'],
};
const previewUsage = () => repricePastUsage({ ...range, dry_run: true });

function session(account = 'account') {
  setConsoleSession({
    enabled: true,
    permissions: null,
    cache: new ConsoleReadCache({
      account,
      person: 'person',
      effectivePerson: 'member',
      scope: 'account',
      accessRevision: '1',
    }),
  });
}

async function refused(request: Promise<unknown>) {
  const error = await request.then(
    () => undefined,
    (e) => e
  );
  expect(error).to.be.instanceOf(Error);
  return error;
}

describe('Reviewed writes during a server transition', () => {
  let fetchStub: sinon.SinonStub;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'local');
    localStorage.setItem('refreshToken', 'renew');
    fetchStub = sinon.stub(window, 'fetch');
    setNewConsoleForTest(true);
    session();
  });
  afterEach(() => {
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    localStorage.clear();
    document.querySelectorAll('step-up-dialog').forEach((el) => el.remove());
  });

  const invitationsSent = () =>
    fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).startsWith('/api/v1/invitations'));

  for (const reviewed of [true, false]) {
    it(`requires explicit confirmation of a paid invitation (reviewed=${reviewed})`, async () => {
      const detail = {
        code: 'seat_confirmation_required',
        message: 'This adds $37 per month.',
        confirmation: 'quote',
      };
      fetchStub.callsFake(async (_url, init) => {
        if (!init?.body) return new Response(null, { status: 404 });
        return JSON.parse(init.body).seat_confirmation
          ? Response.json(receipt, { status: 201 })
          : Response.json({ detail }, { status: 402 });
      });
      const payload = reviewed ? scope : { email };
      const dialog = () =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog[open]');
      const cancel = refused(createInvitation(payload));
      await waitUntil(() => !!dialog());
      expect(dialog()!.textContent).to.contain(detail.message);
      dialog()!.querySelector<HTMLElement>('.cancel')!.click();
      await cancel;
      expect(invitationsSent().length).to.equal(1);
      const approved = createInvitation(payload);
      await waitUntil(() => !!dialog());
      dialog()!
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
        .click();
      await approved;
      expect(JSON.parse(invitationsSent().at(-1)!.args[1].body)).to.deep.equal({
        ...payload,
        seat_confirmation: 'quote',
      });
    });
  }

  for (const restore of [true, false]) {
    it(`reviews a direct paid membership (reactivate=${restore})`, async () => {
      const detail = {
        code: 'seat_confirmation_required',
        message: 'This adds $37 per month.',
        confirmation: 'quote',
      };
      fetchStub.callsFake(async (_url, init) => {
        if (!init?.body) return new Response(null, { status: 404 });
        return JSON.parse(init.body).seat_confirmation === detail.confirmation
          ? Response.json({ is_active: true })
          : Response.json({ detail }, { status: 402 });
      });
      const result = restore
        ? updateUser('inactive', { is_active: true }, undefined, 'Member 6')
        : createUser({ email, username: 'member', password: 'test-value' });
      const dialog = () =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog[open]');
      await waitUntil(() => !!dialog());
      expect(dialog()!.textContent).to.contain(detail.message);
      expect(dialog()!.textContent).to.contain(restore ? 'Member 6' : email);
      dialog()!
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
        .click();
      expect((await result).is_active).to.equal(true);
    });
  }

  it('reviews each extra recipient in a batch and never resends a declined invitation', async () => {
    fetchStub.callsFake(async (_url, init) => {
      if (!init?.body) return new Response(null, { status: 404 });
      const body = JSON.parse(init.body);
      if (body.seat_confirmation)
        return Response.json(
          { ...receipt, email: body.email },
          { status: 201 }
        );
      return Response.json(
        {
          detail: {
            code: 'seat_confirmation_required',
            message: 'This adds $37 per month.',
            confirmation: body.email,
          },
        },
        { status: 402 }
      );
    });
    const batch = Promise.allSettled(
      [email, 'second@example.com'].map((address) =>
        createInvitation({ email: address })
      )
    );
    for (const [address, selector] of [
      [email, '.cancel'],
      ['second@example.com', '[data-testid=confirm-dialog-confirm]'],
    ]) {
      const dialog = () =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog[open]');
      await waitUntil(() => !!dialog()?.textContent?.includes(address));
      dialog()!.querySelector<HTMLElement>(selector)!.click();
    }
    expect((await batch).map((result) => result.status)).to.deep.equal([
      'rejected',
      'fulfilled',
    ]);
    expect(invitationsSent().length).to.equal(3);
  });

  it('requires a receipt for the exact No tools, workflow and team selection', async () => {
    const changed = [
      { no_tools: false },
      { tool_set_id: null },
      { scope_digest: null },
      { team_ids: null },
      { workflow_id: null },
      { account_id: 'other' },
      { invited_by: 'other' },
      { email_sent: undefined },
    ];
    for (const patch of changed) {
      fetchStub.resolves(
        Response.json({ ...receipt, ...patch }, { status: 201 })
      );
      await refused(createInvitation(scope));
    }
    fetchStub.resolves(Response.json(receipt, { status: 201 }));
    expect((await createInvitation(scope)).id).to.equal('pending');
    for (const call of fetchStub.getCalls()) {
      expect(call.args[0]).to.equal(invite);
      expect(call.args[1].redirect).to.equal('error');
      expect(JSON.parse(call.args[1].body)).to.deep.equal(scope);
    }
  });

  for (const status of [401, 403, 404, 405, 429, 503]) {
    it(`does not replay, redirect or downgrade a refused write (${status})`, async () => {
      fetchStub.callsFake(async () =>
        Response.json({ detail: 'Not Found' }, { status })
      );
      await refused(createInvitation(scope));
      await refused(previewUsage());
      expect(fetchStub.getCalls().map((c) => c.args[0])).to.deep.equal([
        invite,
        reprice,
      ]);
      expect(fetchStub.secondCall.args[1].redirect).to.equal('error');
    });
  }

  it('keeps the normal proof prompt without resubmitting a reviewed write', async () => {
    // The prompt installs a proof only for the same membership.
    const fresh = memberToken(2);
    localStorage.setItem('accessToken', memberToken(1));
    fetchStub.callsFake(async (input) => {
      if (String(input).endsWith('/step-up'))
        return Response.json({ access_token: fresh, refresh_token: 'renew' });
      if (input === invite)
        return Response.json(
          { detail: { code: 'step_up_required', methods: ['totp'] } },
          { status: 401 }
        );
      return Response.json({ features: {} });
    });
    const result = refused(createInvitation(scope));
    await waitUntil(
      () => !!document.querySelector('step-up-dialog'),
      'proof prompt',
      { timeout: 3000 }
    );
    const dialog = document.querySelector<StepUpDialog>('step-up-dialog')!;
    await dialog.updateComplete;
    dialog
      .shadowRoot!.querySelector('form')!
      .dispatchEvent(new Event('submit', { cancelable: true }));
    await result;
    expect(localStorage.getItem('accessToken')).to.equal(fresh);
    expect(
      fetchStub.getCalls().filter((c) => c.args[0] === invite)
    ).to.have.length(1);
  });

  for (const failure of [
    'old server',
    'offline',
    'HTML',
    'empty',
    'dry run',
    'async',
  ]) {
    it(`consumes one review on apply with ${failure} and requires a fresh preview`, async () => {
      fetchStub.onFirstCall().resolves(Response.json(review));
      fetchStub.onSecondCall().callsFake(async () => {
        if (failure === 'offline') throw new TypeError('offline');
        if (failure === 'old server')
          return Response.json({ detail: 'Not Found' }, { status: 404 });
        if (failure === 'HTML') return new Response('<html></html>');
        if (failure === 'empty') return Response.json({});
        if (failure === 'dry run') return Response.json(review);
        return Response.json({
          ...totals,
          dry_run: false,
          submitted_async: true,
        });
      });
      const preview = await previewUsage();
      const apply = () =>
        repricePastUsage({ ...range, dry_run: false, preview });
      const error = await refused(apply());
      expect(error.message).to.include(
        failure === 'old server' ? 'unavailable' : 'Check Spend'
      );
      expect((await refused(apply())).status).to.equal(409);
      expect(fetchStub.getCalls().map((c) => c.args[0])).to.deep.equal([
        reprice,
        reprice,
      ]);
      expect(JSON.parse(fetchStub.secondCall.args[1].body)).to.deep.equal({
        ...range,
        reviewed: true,
        dry_run: false,
        preview_token: 'preview',
      });
    });
  }

  it('rejects missing review evidence before any apply', async () => {
    for (const response of [
      new Response('<html></html>'),
      Response.json({ ...totals, dry_run: true }),
      Response.json({ ...review, rows_updated: null }),
      Response.json({ ...review, dry_run: false }),
    ]) {
      fetchStub.resolves(response);
      await refused(previewUsage());
    }
    await refused(
      repricePastUsage({ ...range, dry_run: false, preview: review })
    );
    expect(fetchStub.callCount).to.equal(4);
    expect(
      fetchStub.getCalls().every((c) => JSON.parse(c.args[1].body).dry_run)
    ).to.be.true;
  });

  it('rejects a token for another member before a pending storage event', async () => {
    localStorage.setItem(
      'accessToken',
      'h.' + btoa(JSON.stringify({ sub: 'other' })) + '.s'
    );
    await refused(createInvitation(scope));
    await refused(previewUsage());
    expect(fetchStub.called).to.be.false;
  });

  for (const change of ['token', 'cache', 'sign-out']) {
    it(`rejects an apply before dispatch after a ${change} change`, async () => {
      fetchStub.resolves(Response.json(review));
      const preview = await previewUsage();
      if (change === 'token') localStorage.setItem('accessToken', 'other');
      if (change === 'cache') session('other');
      if (change === 'sign-out')
        window.dispatchEvent(new CustomEvent('auth-change'));
      await refused(repricePastUsage({ ...range, dry_run: false, preview }));
      expect(fetchStub.callCount).to.equal(1);
    });
  }

  it('keeps a model price saved when the reviewed apply route is absent', async () => {
    fetchStub.onFirstCall().resolves(Response.json(review));
    fetchStub
      .onSecondCall()
      .resolves(Response.json({ detail: 'Not Found' }, { status: 404 }));
    const view = await fixture<ModelPriceHistory>(
      html`<model-price-history
        since="2026-01-01T00:00:00Z"
      ></model-price-history>`
    );
    const changed = sinon.spy();
    view.addEventListener('history-updated', changed);
    const primary = () =>
      view.shadowRoot!.querySelector<HTMLElement>('sl-button')!;
    primary().click();
    await waitUntil(() =>
      primary().textContent!.includes('Apply to past usage')
    );
    primary().click();
    await waitUntil(() => !!view.shadowRoot!.querySelector('[role=alert]'));
    expect(changed.called).to.be.false;
    expect(primary().textContent).to.include('Review past usage');
    expect(fetchStub.getCalls().map((c) => c.args[0])).to.deep.equal([
      reprice,
      reprice,
    ]);
  });

  for (const choice of [null, false]) {
    it(`keeps ordinary invitations and billing repricing on Classic (${choice})`, async () => {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
      if (choice !== null) setNewConsoleForTest(choice);
      fetchStub.callsFake(async () => Response.json({ id: 'legacy' }));
      await createInvitation({ email });
      await repriceCost(range);
      expect(fetchStub.getCalls().map((c) => c.args[0])).to.deep.equal([
        '/api/v1/invitations',
        '/api/v1/billing/cost/reprice',
      ]);
      expect(JSON.parse(fetchStub.firstCall.args[1].body)).to.deep.equal({
        email,
      });
      expect(JSON.parse(fetchStub.secondCall.args[1].body)).to.deep.equal(
        range
      );
    });
  }
});
