import { LitElement, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { ApiError, createUser, fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession } from '../console-session';
import { consoleHref } from '../console-route-aliases';
import { hasPermission } from '../permissions';
import { accessChanged } from '../services/people-access';
import {
  toolSetRequest,
  type MemberAccess,
  type ToolSet,
} from '../services/tool-sets';
import { accessStyles } from './access-request-dialog';
import type { DirectDraft, PendingInvitation } from './invite-person';

/** Name every missing required field, in form order. */
export function missingFields(values: {
  username: string;
  email: string;
  password: string;
}): string[] {
  return [
    values.username.trim() ? '' : 'a username',
    values.email.trim() ? '' : 'an email',
    values.password ? '' : 'a password',
  ].filter(Boolean);
}

/**
 * Create a member account directly, with a password, for accounts that do
 * not invite by email. Same request and permission as the old members page;
 * the new account starts with the account default role.
 *
 * An address with a pending invitation keeps the access of that invitation,
 * and the server settles it. Otherwise the form asks which tools they get.
 * The request names that invitation, or says that there was none, so the
 * server refuses instead of applying access that nobody saw here.
 */
@customElement('member-create-dialog')
export class MemberCreateDialog extends LitElement {
  static styles = accessStyles;
  @state() private username = '';
  @state() private email = '';
  @state() private fullName = '';
  @state() private password = '';
  @state() private error = '';
  @state() private planLimit = false;
  @state() private busy = false;
  /** What the invite dialog already asked. */
  @property({ attribute: false }) draft: DirectDraft | null = null;
  @state() private sets: ToolSet[] = [];
  @state() private canAssign = false;
  /**
   * '' is everything the account allows, 'none' an explicit empty set. Null
   * once an invitation ended here: then nothing is chosen for the person.
   */
  @state() private tools: string | null = '';
  /** The pending invitation for this address, null without one. */
  @state() private invited: PendingInvitation | null = null;
  private checked = '';
  private session = currentConsoleSession();

  protected async firstUpdated(): Promise<void> {
    // An initially open Shoelace dialog skips its initial focus event.
    const dialog = this.renderRoot.querySelector('sl-dialog')!;
    await dialog.updateComplete;
    if (this.isConnected && !this.session?.cache.disposed) await dialog.show();
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('draft') && this.draft) {
      this.email = this.draft.email;
      this.invited = this.draft.invitation ?? null;
      this.checked = this.invited ? this.email.toLowerCase() : '';
      if (!this.invited) void this.checkInvitation();
    }
  }

  connectedCallback(): void {
    super.connectedCallback();
    void this.loadSets();
  }

  private async loadSets(): Promise<void> {
    try {
      const mine = await toolSetRequest<MemberAccess>('/mine', 'GET');
      if (!mine?.can_manage) return;
      const sets = await toolSetRequest<ToolSet[]>();
      if (!this.isConnected || !Array.isArray(sets)) return;
      // One agent's own selection refuses everyone else.
      this.sets = sets.filter((set) => !set.private);
      this.canAssign = true;
    } catch {
      // Without the choice the account rules decide, as the note says.
    }
  }

  /** The server applies a pending invitation; say so before it does. */
  private async checkInvitation(): Promise<void> {
    const email = this.email.trim().toLowerCase();
    if (email === this.checked || !email.includes('@')) return;
    this.checked = email;
    this.invited = null;
    const query = new URLSearchParams({ q: email, state: 'pending' });
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/people?${query}&part=page`,
        { passive: true }
      );
      if (!response.ok) return;
      const { items } = await response.json();
      const row = (
        items as {
          kind: string;
          id: string;
          email?: string | null;
          tool_set_name?: string | null;
        }[]
      ).find(
        (item) =>
          item.kind === 'invitation' && item.email?.toLowerCase() === email
      );
      if (row && this.checked === email)
        this.invited = {
          id: row.id,
          access: row.tool_set_name || 'No tool set',
        };
    } catch {
      // The server refuses the account if an invitation is pending after all.
    }
  }

  /**
   * The invitation this form showed ended, or one appeared. Nothing was
   * created: show the access that applies now, or ask for it.
   */
  private async reviewAgain(refusal: ApiError): Promise<void> {
    const appeared = refusal.code === 'invitation_pending';
    this.checked = '';
    this.invited = null;
    if (!appeared) this.tools = null;
    await this.checkInvitation();
    const id = refusal.detail?.invitation_id;
    if (appeared && !this.invited && typeof id === 'string')
      this.invited = { id, access: 'as chosen when they were invited' };
    this.error = appeared
      ? 'This address has been invited in the meantime, so no account was created. Check the access below and create it, or cancel the invitation first.'
      : `${refusal.message} No account was created. ${
          this.invited
            ? 'There is another invitation: check its access below.'
            : this.canAssign
              ? 'Choose which tools they get.'
              : 'Without it they get the tools this account allows its members.'
        }`;
  }

  private close(): void {
    this.dispatchEvent(new CustomEvent('member-create-close'));
  }

  private async save(): Promise<void> {
    if (
      this.busy ||
      !this.isConnected ||
      !this.session?.enabled ||
      this.session.cache.disposed ||
      !hasPermission(this.session.permissions, 'manage_users')
    )
      return;
    const missing = missingFields({
      username: this.username,
      email: this.email,
      password: this.password,
    });
    if (missing.length) {
      this.error = `Enter ${missing.join(', ').replace(/, ([^,]*)$/, ' and $1')}.`;
      return;
    }
    if (this.tools === null && !this.invited && this.canAssign) {
      this.error = 'Choose which tools they get.';
      return;
    }
    this.busy = true;
    this.error = '';
    this.planLimit = false;
    try {
      const user = await createUser({
        username: this.username.trim(),
        email: this.email.trim(),
        password: this.password,
        ...(this.fullName.trim() ? { full_name: this.fullName.trim() } : {}),
        invitation_id: this.invited?.id ?? null,
        ...(this.invited || !this.tools
          ? {}
          : this.tools === 'none'
            ? { no_tools: true }
            : { tool_set_id: this.tools }),
      });
      if (!this.isConnected || this.session.cache.disposed) return;
      accessChanged();
      this.dispatchEvent(
        new CustomEvent('member-created', { detail: user.id })
      );
    } catch (error) {
      this.planLimit = error instanceof ApiError && error.status === 402;
      if (
        error instanceof ApiError &&
        ['invitation_pending', 'invitation_not_pending'].includes(
          error.code ?? ''
        )
      )
        await this.reviewAgain(error);
      else
        this.error =
          error instanceof Error
            ? error.message
            : 'Could not create the account.';
    } finally {
      this.busy = false;
    }
  }

  private field(
    label: string,
    key: 'username' | 'email' | 'fullName' | 'password',
    type = 'text',
    required = true
  ) {
    return html`<label
      >${label}${required ? nothing : html` <small>Optional</small>`}
      <input
        type=${type}
        autocomplete=${type === 'password' ? 'new-password' : 'off'}
        ?required=${required}
        aria-invalid=${required && this.error && !this[key] ? 'true' : 'false'}
        .value=${this[key]}
        @input=${(e: Event) => {
          this[key] = (e.target as HTMLInputElement).value;
        }}
        @change=${() => {
          if (key === 'email') void this.checkInvitation();
        }}
    /></label>`;
  }

  private renderAccess() {
    if (this.invited)
      return html`<p data-testid="invited-access">
        <strong>Access from their invitation:</strong> ${this.invited.access}.
        Creating the account completes the pending invitation.
      </p>`;
    if (!this.canAssign)
      return html`<p class="meta">
        They get the tools this account allows its members.
      </p>`;
    return html`<label
      >Tools
      <select
        name="tools"
        @change=${(e: Event) => {
          this.tools = (e.target as HTMLSelectElement).value;
        }}
      >
        ${
          this.tools === null
            ? html`<option value="choose" disabled .selected=${true}>
                Choose their tools
              </option>`
            : nothing
        }
        <option value="" .selected=${this.tools === ''}>
          Everything the account allows
        </option>
        ${this.sets.map(
          (set) =>
            html`<option value=${set.id} .selected=${this.tools === set.id}>
              ${set.name}
            </option>`
        )}
        <option value="none" .selected=${this.tools === 'none'}>
          No tools yet
        </option>
      </select></label
    >`;
  }

  render() {
    return html`<sl-dialog
      label="Create a member account"
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        this.renderRoot.querySelector<HTMLElement>('.title')?.focus();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.close();
      }}
    >
      <span slot="label" tabindex="-1" class="title"
        >Create a member account</span
      >
      <p class="meta">
        For people who will sign in with a password you give them. To let
        someone choose their own, invite them instead.
      </p>
      ${
        this.error
          ? html`<p role="alert">
              ${this.error}
              ${
                this.planLimit
                  ? html`<a href=${consoleHref('/console/settings/plan')}
                      >Compare plans</a
                    >`
                  : nothing
              }
            </p>`
          : nothing
      }
      ${this.field('Username', 'username')}
      ${this.field('Email', 'email', 'email')}
      ${this.field('Full name', 'fullName', 'text', false)}
      ${this.field('Password', 'password', 'password')} ${this.renderAccess()}
      <div slot="footer" class="line">
        <sl-button size="small" ?disabled=${this.busy} @click=${this.close}
          >Cancel</sl-button
        >
        <sl-button
          style="margin-inline-start:auto"
          size="small"
          variant="primary"
          ?loading=${this.busy}
          @click=${() => void this.save()}
          >Create account</sl-button
        >
      </div>
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'member-create-dialog': MemberCreateDialog;
  }
}
