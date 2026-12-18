import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  fetchWithAuth,
  getUserProfile,
  onApiCachesInvalidated,
  type UserProfile,
} from '../../api';
import { sameMembership } from '../../components/invitation-checkout';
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
  @state() private checking = false;
  private owner?: UserProfile;
  private revision = 0;
  private session: string | null = null;
  private token: string | null = null;
  private unsubscribe?: () => void;
  private generation = 0;

  connectedCallback(): void {
    super.connectedCallback();
    this.session = localStorage.getItem('accessToken');
    this.unsubscribe = onApiCachesInvalidated((reason) => {
      this.session = localStorage.getItem('accessToken');
      if (reason !== 'refresh' || !this.session) return this.retire();
      // The public lookup reads the profile once it has an eligible address.
      if (this.workspace) void this.verify();
      else if (this.checking) void this.load();
    });
    void this.load();
  }

  disconnectedCallback(): void {
    this.unsubscribe?.();
    this.retire();
    super.disconnectedCallback();
  }

  private retire(message = 'Open the invitation link in your email.'): void {
    ++this.generation;
    this.token = null;
    this.owner = undefined;
    this.checking = false;
    this.emailMatches = false;
    this.busy = false;
    this.workspace = this.email = this.joined = '';
    this.error = message;
  }

  private current(generation: number): boolean {
    if (!this.isConnected || generation !== this.generation) return false;
    // Another tab can replace storage before the browser delivers its
    // event. Withhold the action until that event verifies or retires it.
    if (this.session !== localStorage.getItem('accessToken')) {
      this.checking = true;
      return false;
    }
    if (
      location.pathname.replace(/\/$/, '') !== '/join-invitation' ||
      sessionStorage.getItem('pendingInvitation') !== this.token
    ) {
      this.retire();
      return false;
    }
    return true;
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    this.error = '';
    try {
      this.token = sessionStorage.getItem('pendingInvitation');
      if (!this.token?.trim()) return this.retire();
      const response = await fetch(
        REST_API_PREFIX +
          '/invitations/public/' +
          encodeURIComponent(this.token),
        { cache: 'no-store' }
      );
      if (!response.ok) throw new Error();
      const info = await response.json();
      if (!this.current(generation)) return;
      if (
        info?.is_valid !== true ||
        info.existing_account !== true ||
        typeof info.email !== 'string' ||
        !info.email.trim()
      ) {
        sessionStorage.removeItem('pendingInvitation');
        this.retire(
          info?.is_valid === false
            ? 'This invitation is no longer valid.'
            : undefined
        );
        return;
      }
      this.workspace = info.organization_name || 'the workspace';
      this.email = info.email;
      await this.verify();
    } catch {
      if (generation === this.generation)
        this.retire('Could not load the invitation.');
    }
  }

  private async verify(): Promise<void> {
    const generation = this.generation;
    const revision = ++this.revision;
    this.checking = true;
    // Invalidation listeners run before the cached profile is dropped.
    await Promise.resolve();
    const current = (): boolean =>
      revision === this.revision && this.current(generation);
    if (!current()) return;
    const user = this.session ? await getUserProfile().catch(() => null) : null;
    if (!current()) return;
    this.checking = false;
    if (
      typeof user?.email === 'string' &&
      user.email.toLowerCase() === this.email.toLowerCase() &&
      sameMembership(user, this.owner ?? user)
    ) {
      this.owner = user;
      this.emailMatches = true;
    } else if (this.owner) this.retire();
  }

  private async accept(): Promise<void> {
    const generation = this.generation;
    const revision = this.revision;
    const current = (): boolean => this.current(generation);
    // A refused write must not be replayed by the auth helper on renewal.
    const requestCurrent = (): boolean =>
      revision === this.revision && current();
    if (this.busy || this.checking || !this.workspace || !current()) return;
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
            isCurrent: requestCurrent,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token: this.token }),
          }
        );
        const body = await response.json().catch(() => null);
        if (!current()) return;
        if (!response.ok) {
          if (response.status >= 500) throw new Error();
          if (response.status === 401 && !requestCurrent()) {
            this.error = 'Your session was renewed. Choose Join to try again.';
            return;
          }
          const detail = body?.detail;
          if (
            response.status === 409 &&
            detail?.code === 'invitation_scope_stale'
          ) {
            this.retire(
              'Invitation access changed. Please ask for a new invitation.'
            );
            return;
          }
          const message = typeof detail === 'string' ? detail : detail?.message;
          this.error =
            typeof message === 'string' &&
            message.trim() &&
            this.token &&
            !message.includes(this.token)
              ? message
              : 'Could not accept this invitation.';
          return;
        }
        // A successful POST consumes the proof even if the reply is incomplete.
        sessionStorage.removeItem('pendingInvitation');
        this.token = null;
        if (typeof body?.account_id !== 'string' || !body.account_id.trim())
          return this.retire(
            'Could not open the workspace. Check the account menu.'
          );
        this.joined = body.account_id;
      }
      // A confirmed Join consumes its proof even across renewal. Opening
      // the workspace then needs a fresh explicit click.
      if (requestCurrent())
        await switchAccount(this.joined, this.navigate, requestCurrent);
      if (current() && !requestCurrent())
        this.error =
          'Your session was renewed. Open the workspace to continue.';
    } catch (error) {
      if (!current()) return;
      if (!this.joined) {
        // Reopening the link checks validity before another explicit attempt.
        this.retire(
          'Could not confirm whether you joined. Reopen the invitation to check.'
        );
        return;
      }
      this.error =
        error instanceof Error
          ? error.message
          : 'Could not open the workspace.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  render(): TemplateResult {
    return html`<section>
      <h1>
        ${this.checking ? 'Invitation' : this.joined ? 'You joined ' + this.workspace : this.error && !this.workspace ? 'Invitation' : "You're invited!"}
      </h1>
      ${this.error && !this.checking ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        this.checking
          ? html`<p role="status">Checking your account…</p>`
          : this.workspace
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
