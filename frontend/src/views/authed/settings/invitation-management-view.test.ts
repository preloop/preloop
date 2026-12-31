import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../../../api';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';
import './invitation-management-view';
import { InvitationManagementView } from './invitation-management-view';

describe('InvitationManagementView', () => {
  let fetchStub: sinon.SinonStub;

  function json(data: unknown, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  function createFetchStub(
    opts: {
      featureEnabled?: boolean;
      invitations?: unknown[];
      invitationsFail?: boolean;
    } = {}
  ) {
    const featureEnabled = opts.featureEnabled !== false;
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/auth/users/me')) {
          return new Response(
            JSON.stringify({
              id: 'member',
              account_id: 'account',
              permissions: null,
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }
        const method = (init?.method || 'GET').toUpperCase();

        if (url.includes('/api/v1/features')) {
          return json({
            plugins: [],
            features: { user_management: featureEnabled },
          });
        }

        if (url.includes('/api/v1/invitations') && method === 'GET') {
          if (opts.invitationsFail) {
            return json({ detail: 'boom' }, 500);
          }
          return json({
            invitations: opts.invitations ?? [],
            total: (opts.invitations ?? []).length,
          });
        }

        if (url.endsWith('/api/v1/invitations') && method === 'POST') {
          return json(
            {
              ...JSON.parse(String(init?.body ?? '{}')),
              id: 'inv-new',
              status: 'pending',
              email_sent: false,
              email_error:
                'Email is not configured on this server (SMTP_HOST is empty).',
            },
            201
          );
        }

        if (url.includes('/api/v1/roles')) {
          return json({ roles: [], total: 0 });
        }

        if (url.includes('/resend') && method === 'POST') {
          return json({
            email_sent: false,
            email_error:
              'Email is not configured on this server (SMTP_HOST is empty).',
          });
        }

        if (url.includes('/api/v1/invitations/') && method === 'DELETE') {
          return new Response(null, { status: 204 });
        }

        if (url.includes('/api/v1/teams')) {
          return json({ teams: [], total: 0 });
        }

        return json({ detail: `Unhandled: ${method} ${url}` }, 500);
      });
  }

  const sampleInvitation = {
    id: 'inv-1',
    email: 'invitee@example.com',
    status: 'pending',
    created_at: '2026-06-01T10:00:00Z',
    expires_at: '2026-06-08T10:00:00Z',
    accepted_at: null,
  };

  const originalUrl = location.href;
  afterEach(() => history.replaceState(history.state, '', originalUrl));

  it('opens the invite action from the plan page', async () => {
    history.replaceState(history.state, '', '?dialog=invite');
    fetchStub = createFetchStub();
    const el = await fixture<InvitationManagementView>(
      html`<invitation-management-view></invitation-management-view>`
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector('preloop-invite-dialog')
    );
    expect(el['isCreateModalOpen']).to.equal(true);
  });

  it('loads Accepted directly and preserves unrelated URL state on tab changes', async () => {
    history.replaceState(history.state, '', '?other=1&tab=accepted#list');
    fetchStub = createFetchStub({
      invitations: [{ ...sampleInvitation, status: 'accepted' }],
    });
    const el = await fixture<InvitationManagementView>(
      html`<invitation-management-view></invitation-management-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() =>
      root.querySelector('sl-tab-panel[name="accepted"][active] tbody')
    );
    expect(
      root.querySelector('sl-tab-panel[name="accepted"] .actions-cell')
        ?.textContent
    ).to.include('Joined');
    const requests = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/invitations?'));
    expect(requests).to.have.length(1);
    expect(requests[0]).to.contain('status_filter=accepted');
    root.querySelector<HTMLElement>('sl-tab[panel="all"]')!.click();
    await waitUntil(() => location.search.includes('tab=all'));
    expect(location.search).to.contain('other=1');
    expect(location.hash).to.equal('#list');
    history.replaceState(history.state, '', '?tab=pending');
    el.onAfterEnter();
    await waitUntil(() =>
      root.querySelector('sl-tab-panel[name="pending"][active]')
    );
    expect(root.textContent).to.contain('No pending invitations.');
    expect(root.textContent).not.to.contain(sampleInvitation.email);
  });

  it('hands off one invitation without saving and clears it on a scope change', async () => {
    fetchStub = createFetchStub();
    const host = await fixture<InvitationManagementView>(
      html`<invitation-management-view></invitation-management-view>`
    );
    const form = () => host.shadowRoot!.querySelector('preloop-invite-dialog')!;
    await waitUntil(form);
    const request = new AbortController();
    await host.openConsoleForm({
      id: 'person.invite',
      email: 'one@example.com',
      signal: request.signal,
    });
    const dialog = form().shadowRoot!.querySelector('sl-dialog')!;
    await waitUntil(
      () => dialog.shadowRoot!.activeElement?.getAttribute('part') === 'title'
    );
    const field = () => form().shadowRoot!.querySelector('sl-textarea')!;
    await waitUntil(() => !!field());
    expect(field().value).to.equal('one@example.com');
    expect(location.href).not.to.contain('example.com');
    request.abort();
    await host.updateComplete;
    await dialog.updateComplete;
    expect(dialog.open).to.be.false;
    expect(form().hasAttribute('open')).to.be.false;
    expect(fetchStub.getCalls().some((call) => call.args[1]?.method === 'POST'))
      .to.be.false;
  });

  it('defaults unknown tabs to Pending and links to Accepted', async () => {
    history.replaceState(history.state, '', '?tab=unknown');
    fetchStub = createFetchStub();
    const el = await fixture<InvitationManagementView>(
      html`<invitation-management-view></invitation-management-view>`
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector(
        'sl-tab-panel[name="pending"][active] a[href="/console/settings/invitations?tab=accepted"]'
      )
    );
  });

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });

  afterEach(() => {
    fetchStub?.restore();
    localStorage.clear();
    invalidateApiCaches();
    resetConfirmDialogForTests();
  });

  // protects=the page keeps the invite dialog open when every invitation was
  // created but no email went out, and a reopened dialog starts clean;
  // fails_when=the dialog closes before its warning is read or the stale
  // warning reappears; no_claim=server stubbed.
  it('keeps the invite dialog open while it warns about unsent email', async () => {
    fetchStub = createFetchStub();
    const element = await fixture<InvitationManagementView>(
      html`<invitation-management-view></invitation-management-view>`
    );
    await element.updateComplete;
    await waitUntil(
      () => !!element.shadowRoot!.querySelector('preloop-invite-dialog')
    );
    (element as any).isCreateModalOpen = true;
    await element.updateComplete;
    const dialog = element.shadowRoot!.querySelector(
      'preloop-invite-dialog'
    ) as any;
    await dialog.updateComplete;
    await waitUntil(() => !dialog.isLoading);
    dialog.emailsText = 'invitee@example.com';
    await dialog.handleSendInvitations();
    await element.updateComplete;
    await dialog.updateComplete;
    expect((element as any).isCreateModalOpen).to.equal(true);
    expect(
      element.shadowRoot!.querySelector('preloop-invite-dialog') === dialog
    ).to.equal(true);
    expect(dialog.open).to.equal(true);
    expect(dialog.shadowRoot!.textContent).to.contain('invitee@example.com');
    expect(dialog.shadowRoot!.textContent).to.contain('SMTP_HOST');

    const current = () =>
      element.shadowRoot!.querySelector('preloop-invite-dialog') as any;
    await waitUntil(() => !!current());
    (element as any).isCreateModalOpen = false;
    await element.updateComplete;
    await current().updateComplete;
    (element as any).isCreateModalOpen = true;
    await element.updateComplete;
    await current().updateComplete;
    expect(current().shadowRoot!.textContent).not.to.contain('SMTP_HOST');
  });

  // protects=resend tells the admin the email did not go out;
  // fails_when=a success toast says "resent"; no_claim=server stubbed.
  it('warns when a resend could not send the email', async () => {
    fetchStub = createFetchStub({ invitations: [sampleInvitation] });
    const element = await fixture<InvitationManagementView>(
      html`<invitation-management-view></invitation-management-view>`
    );
    await waitUntil(() => (element as any).invitations?.length === 1);
    await element.handleResendInvitation(element['invitations'][0]!);
    await waitUntil(() =>
      [...document.querySelectorAll('sl-alert')].some((alert) =>
        alert.textContent?.includes('invitee@example.com')
      )
    );
    const alert = [...document.querySelectorAll('sl-alert')].find((item) =>
      item.textContent?.includes('invitee@example.com')
    )!;
    expect(alert.getAttribute('variant')).to.equal('warning');
    expect(alert.textContent).to.contain('email was not sent');
    expect(alert.textContent).to.contain('SMTP_HOST');
    expect(alert.textContent).not.to.contain('resent to');
    alert.remove();
  });

  it('shows the not-available message when feature is disabled', async () => {
    fetchStub = createFetchStub({ featureEnabled: false });
    const element = (await fixture(
      html`<invitation-management-view></invitation-management-view>`
    )) as InvitationManagementView;

    await waitUntil(() => !(element as any).isLoading, 'still loading');
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain(
      'not available in this edition'
    );
  });

  it('renders the empty state when there are no invitations', async () => {
    fetchStub = createFetchStub({ invitations: [] });
    const element = (await fixture(
      html`<invitation-management-view></invitation-management-view>`
    )) as InvitationManagementView;

    await waitUntil(() => !(element as any).isLoading, 'still loading');
    await element.updateComplete;

    // The page is called what the sidebar calls it, in the shared header.
    expect(
      (element.shadowRoot?.querySelector('view-header') as any)?.headerText
    ).to.equal('Invitations');
    expect(element.shadowRoot?.textContent).to.contain(
      'No pending invitations.'
    );
  });

  it('lists only pending invitations on the Pending tab (B-22)', async () => {
    // A server that ignores the status filter returns every invitation; the
    // Pending tab must not show cancelled or accepted ones as pending.
    fetchStub = createFetchStub({
      invitations: [
        sampleInvitation,
        {
          ...sampleInvitation,
          id: 'inv-cancelled',
          email: 'cancelled@example.com',
          status: 'cancelled',
        },
        {
          ...sampleInvitation,
          id: 'inv-accepted',
          email: 'accepted@example.com',
          status: 'accepted',
        },
      ],
    });
    const element = (await fixture(
      html`<invitation-management-view></invitation-management-view>`
    )) as InvitationManagementView;
    await waitUntil(
      () => (element as any).invitations?.length === 3,
      'invitations did not load'
    );
    await element.updateComplete;
    const text = element.shadowRoot?.textContent || '';
    expect(text).to.contain('invitee@example.com');
    expect(text).to.not.contain('cancelled@example.com');
    expect(text).to.not.contain('accepted@example.com');
  });

  it('renders an invitation when one exists', async () => {
    fetchStub = createFetchStub({ invitations: [sampleInvitation] });
    const element = (await fixture(
      html`<invitation-management-view></invitation-management-view>`
    )) as InvitationManagementView;

    await waitUntil(
      () => (element as any).invitations?.length === 1,
      'invitations did not load'
    );
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain('invitee@example.com');
    // Status is a tint chip with a human label, not a raw enum value.
    const chip = element.shadowRoot?.querySelector(
      'tbody tr[data-invitation-id] sl-badge.status-chip'
    );
    expect(chip?.textContent?.trim()).to.equal('Pending');
    expect(chip?.hasAttribute('pill')).to.equal(true);
    // A console table, not a card per invitation.
    const root = element.shadowRoot!;
    expect(root.querySelector('.invitations-grid sl-card')).to.equal(null);
    const headers = [
      ...root.querySelectorAll('sl-tab-panel[name="pending"] thead th'),
    ].map((th) => (th.textContent || '').trim());
    expect(headers).to.deep.equal([
      'Email',
      'Status',
      'Sent',
      'Expires',
      'Accepted',
      'Actions',
    ]);
    // Dates are facts in their own columns, not chips.
    root.querySelectorAll('tbody sl-badge').forEach((badge) => {
      expect(badge.classList.contains('status-chip')).to.equal(true);
    });
  });

  it('shows an error when invitation loading fails', async () => {
    fetchStub = createFetchStub({ invitationsFail: true });
    const element = (await fixture(
      html`<invitation-management-view></invitation-management-view>`
    )) as InvitationManagementView;

    await waitUntil(
      () => (element as any).error !== null,
      'error did not appear'
    );
    await element.updateComplete;

    expect(element.shadowRoot?.querySelector('.error')).to.exist;
  });

  it('reloads invitations when switching tabs', async () => {
    fetchStub = createFetchStub({ invitations: [] });
    const element = (await fixture(
      html`<invitation-management-view></invitation-management-view>`
    )) as InvitationManagementView;

    await waitUntil(() => !(element as any).isLoading, 'still loading');

    const before = fetchStub
      .getCalls()
      .filter((c) => String(c.args[0]).includes('/api/v1/invitations')).length;

    (element as any).activeTab = 'accepted';
    await (element as any).fetchInvitations();
    await element.updateComplete;

    const after = fetchStub
      .getCalls()
      .filter((c) => String(c.args[0]).includes('/api/v1/invitations')).length;
    expect(after).to.be.greaterThan(before);
    const acceptedCall = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).includes('status_filter=accepted'));
    expect(
      acceptedCall,
      'expected a request filtered by status_filter=accepted'
    ).to.exist;
  });

  it('asks before cancelling an invitation', async () => {
    fetchStub = createFetchStub({ invitations: [sampleInvitation] });
    const nativeConfirm = sinon.stub(window, 'confirm');
    try {
      const element = (await fixture(
        html`<invitation-management-view></invitation-management-view>`
      )) as InvitationManagementView;
      await waitUntil(() => (element as any).invitations?.length === 1);
      await element.updateComplete;
      const deletes = () =>
        fetchStub
          .getCalls()
          .filter((call) => call.args[1]?.method === 'DELETE');
      expect(
        element.shadowRoot!.querySelector('tbody sl-button[variant="danger"]')
      ).to.equal(null);
      const cancel = element.shadowRoot!.querySelector(
        'sl-tab-panel[name="pending"] .row-menu sl-menu-item[data-action="cancel"]'
      ) as HTMLElement;
      expect(cancel.textContent!.trim()).to.equal('Cancel invitation');
      expect(cancel.classList.contains('danger-item')).to.equal(true);
      expect(cancel.previousElementSibling?.tagName).to.equal('SL-DIVIDER');

      cancel.click();
      const prompt = await answerConfirmDialog(false);
      expect(prompt).to.contain('invitee@example.com');
      expect(prompt).to.contain('stops working');
      expect(deletes()).to.have.length(0);

      cancel.click();
      await answerConfirmDialog(true);
      await waitUntil(() => deletes().length === 1);
      expect(nativeConfirm.called).to.equal(false);
    } finally {
      nativeConfirm.restore();
    }
  });

  it('states expiry as a countdown, never a bare date', () => {
    const now = new Date('2026-10-25T12:00:00Z');
    const label = (iso: string) =>
      InvitationManagementView.expiresLabel(iso, now);
    expect(label('2026-11-01T12:00:00Z')).to.equal('in 7d');
    expect(label('2026-10-25T15:00:00Z')).to.equal('in 3h');
    expect(label('2026-10-24T12:00:00Z')).to.equal('Expired');
  });
});
