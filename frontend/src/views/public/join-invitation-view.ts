import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { extractErrorMessage, fetchWithAuth, getUserProfile } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { switchAccount } from '../../hierarchy-api';

/** Existing identities accept explicitly, then use the normal workspace switch. */
@customElement('join-invitation-view')
export class JoinInvitationView extends LitElement {
  static styles = css`
    :host {
      display: grid;
      place-items: center;
      min-height: 80vh;
      padding: var(--sl-spacing-large);
    }
    section {
      max-width: 28rem;
      text-align: center;
      overflow-wrap: anywhere;
    }
    h1 {
      font-size: var(--sl-font-size-x-large);
    }
    p {
      line-height: 1.5;
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
    }
  `;

  @property({ attribute: false }) navigate = (url: string): void =>
    location.assign(url);
  @state() private workspace = '';
  @state() private email = '';
  @state() private emailMatches = false;
  @state() private busy = false;
  @state() private error = '';
  @state() private joined = '';
  private token = sessionStorage.getItem('pendingInvitation');

  protected async firstUpdated(): Promise<void> {
    try {
      if (!this.token)
        throw new Error('Open the invitation link in your email.');
      const response = await fetch(
        REST_API_PREFIX +
          '/invitations/public/' +
          encodeURIComponent(this.token),
        { cache: 'no-store' }
      );
      if (!response.ok) throw new Error('Could not load the invitation.');
      const info = await response.json();
      if (!info.is_valid) {
        sessionStorage.removeItem('pendingInvitation');
        throw new Error(
          info.error_message || 'This invitation is no longer valid.'
        );
      }
      const user = localStorage.getItem('accessToken')
        ? await getUserProfile().catch(() => null)
        : null;
      this.emailMatches =
        !!user?.email && user.email.toLowerCase() === info.email.toLowerCase();
      this.workspace = info.organization_name || 'the workspace';
      this.email = info.email;
    } catch (error) {
      this.error =
        error instanceof Error
          ? error.message
          : 'Could not load the invitation.';
    }
  }

  private async accept(): Promise<void> {
    if (this.busy) return;
    if (!this.emailMatches) {
      localStorage.setItem('loginRedirect', '/join-invitation');
      this.navigate('/login');
      return;
    }
    this.busy = true;
    this.error = '';
    try {
      if (!this.joined) {
        const response = await fetchWithAuth(
          REST_API_PREFIX + '/invitations/accept/existing',
          {
            method: 'POST',
            passive: true,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token: this.token }),
          }
        );
        const body = await response.json();
        if (!response.ok)
          throw new Error(
            extractErrorMessage(body, 'Could not accept this invitation.')
          );
        this.joined = body.account_id;
        sessionStorage.removeItem('pendingInvitation');
      }
      await switchAccount(this.joined, this.navigate);
    } catch (error) {
      this.error =
        error instanceof Error
          ? error.message
          : 'Could not open the workspace.';
    } finally {
      this.busy = false;
    }
  }

  render(): TemplateResult {
    return html`<section>
      <h1>
        ${this.joined ? 'You joined ' + this.workspace : "You're invited!"}
      </h1>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        this.workspace
          ? html`
              ${
                this.joined
                  ? nothing
                  : html`<p>
                      ${this.emailMatches ? 'Join' : 'Sign in to join'}
                      <strong>${this.workspace}</strong> with your existing
                      account <strong>${this.email}</strong>.
                    </p>`
              }
              <sl-button
                variant="primary"
                ?loading=${this.busy}
                @click=${this.accept}
                >${this.joined ? 'Open workspace' : this.emailMatches ? 'Join ' + this.workspace : 'Sign in to accept'}</sl-button
              >
            `
          : this.error
            ? nothing
            : html`<p role="status">Loading invitation…</p>`
      }
    </section>`;
  }
}
