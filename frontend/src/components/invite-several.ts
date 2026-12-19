import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  InvitationSession,
  sessionOwner,
} from '../controllers/invitation-session';
import type { ReviewedDraft } from './invitation-checkout';
import { currentConsoleSession } from '../console-session';
import {
  ACCESS_UNAVAILABLE,
  InviteAccessError,
  readInviteAccess,
} from '../services/invite-access';
import { EMAIL } from './invite-person';
import './invite-person';

/** Most addresses one list may hold; each is still reviewed on its own. */
export const MAX_ADDRESSES = 50;

export type DraftState = 'draft' | 'sent' | 'unconfirmed' | 'removed';

export interface Draft {
  email: string;
  state: DraftState;
  /** True once a review closed without sending. */
  tried?: boolean;
  undelivered?: boolean;
}

export interface ParsedAddresses {
  valid: string[];
  invalid: string[];
  duplicate: string[];
  tooMany: boolean;
}

/** Split pasted text into valid, invalid and repeated addresses. */
export function parseAddresses(text: string): ParsedAddresses {
  const seen = new Set<string>();
  const result: ParsedAddresses = {
    valid: [],
    invalid: [],
    duplicate: [],
    tooMany: false,
  };
  for (const raw of text.split(/[\s,;]+/)) {
    const entry = raw.trim();
    if (!entry) continue;
    const key = entry.toLowerCase();
    if (!EMAIL.test(entry)) result.invalid.push(entry);
    else if (seen.has(key)) result.duplicate.push(entry);
    else {
      seen.add(key);
      result.valid.push(entry);
    }
  }
  result.tooMany = result.valid.length > MAX_ADDRESSES;
  return result;
}

const STATE_LABEL: Record<Exclude<DraftState, 'removed'>, string> = {
  draft: 'To review',
  sent: 'Invitation sent',
  unconfirmed: 'Not confirmed',
};

/**
 * Invite several people: a list held in memory only. Each address opens the
 * single Invite a person dialog with nothing carried over from the previous
 * person, and is sent only by its own Send invite. No batch request, no
 * automatic send and no retry. An unclear result stops the list until the
 * person checks People. Closing discards the addresses not yet sent.
 */
@customElement('invite-several')
export class InviteSeveral extends LitElement {
  @property({ type: Boolean, reflect: true }) open = false;
  @property({ attribute: false }) resumed?: ReviewedDraft;
  private reader?: AbortController;
  @state() private verified = false;
  @state() private accessError = '';
  private readonly renewal = new InvitationSession(
    this,
    () => (this.open ? sessionOwner() : undefined),
    () => {
      if (this.open) {
        this.open = false;
        this.close();
      }
    }
  );
  @state() private text = '';
  @state() private phase: 'entry' | 'list' = 'entry';
  @state() private drafts: Draft[] = [];
  @state() private leftOut: { invalid: string[]; duplicate: string[] } = {
    invalid: [],
    duplicate: [],
  };
  @state() private error = '';
  @state() private current: Draft | null = null;
  @state() private halted: Draft | null = null;
  @query('sl-dialog') private dialog?: SlDialog;
  private returnTo = '';
  private focusTarget = '';

  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    css`
      textarea {
        width: 100%;
        min-height: 6rem;
        box-sizing: border-box;
        font: inherit;
        resize: vertical;
      }
      ul.drafts {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      ul.drafts li {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-border-color, transparent);
      }
      ul.drafts .address {
        flex: 1 1 12rem;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .help {
        color: var(--console-help-color);
      }
      .foot {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          min-height: 44px;
        }
      }
    `,
  ];

  protected willUpdate(changed: Map<string, unknown>): void {
    if (!changed.has('open')) return;
    this.reset();
    if (this.open) void this.checkAccess();
  }

  private async checkAccess(): Promise<void> {
    this.reader?.abort();
    this.reader = new AbortController();
    const { signal } = this.reader;
    this.accessError = '';
    try {
      await readInviteAccess(currentConsoleSession(), signal, true);
      if (!(await this.renewal.verified()) || signal.aborted || !this.open)
        return;
    } catch (error) {
      if (!signal.aborted)
        this.accessError =
          error instanceof InviteAccessError
            ? error.message
            : ACCESS_UNAVAILABLE;
      return;
    }
    this.verified = true;
    this.dispatchEvent(new CustomEvent('invite-access-verified'));
    if (this.resumed) {
      const { emails, person } = this.resumed;
      this.drafts = [emails, ...(person.remaining ?? [])].map((email) => ({
        email,
        state: 'draft',
      }));
      this.phase = 'list';
      this.review(this.drafts[0]!);
    } else await this.focusIn('textarea');
  }

  disconnectedCallback(): void {
    this.reset();
    super.disconnectedCallback();
  }

  /** Forget every address and outcome. */
  reset(): void {
    this.reader?.abort();
    this.verified = false;
    this.accessError = '';
    this.text = '';
    this.phase = 'entry';
    this.drafts = [];
    this.leftOut = { invalid: [], duplicate: [] };
    this.error = '';
    this.current = null;
    this.halted = null;
    this.returnTo = '';
    this.focusTarget = '';
  }

  private get remaining(): Draft[] {
    return this.drafts.filter((d) => d.state === 'draft');
  }

  private check(): void {
    const parsed = parseAddresses(this.text);
    if (parsed.tooMany) {
      this.error = `Enter up to ${MAX_ADDRESSES} addresses at a time.`;
      return;
    }
    if (!parsed.valid.length) {
      this.error = 'Enter at least one valid address.';
      return;
    }
    this.error = '';
    // Keep outcomes already reached; only drafts are replaced.
    const settled = this.drafts.filter(
      (d) => d.state === 'sent' || d.state === 'unconfirmed'
    );
    const known = new Set(settled.map((d) => d.email.toLowerCase()));
    const repeat = parsed.valid.filter((e) => known.has(e.toLowerCase()));
    this.drafts = [
      ...settled,
      ...parsed.valid
        .filter((e) => !known.has(e.toLowerCase()))
        .map((email): Draft => ({ email, state: 'draft' })),
    ];
    this.leftOut = {
      invalid: parsed.invalid,
      duplicate: [...parsed.duplicate, ...repeat],
    };
    this.text = '';
    this.phase = 'list';
    void this.focusIn('.primary-action');
  }

  /** Back to the text: only the addresses not yet sent come along. */
  private edit(): void {
    if (this.halted || this.current) return;
    this.text = this.remaining.map((d) => d.email).join('\n');
    this.drafts = this.drafts.filter((d) => d.state !== 'draft');
    this.leftOut = { invalid: [], duplicate: [] };
    this.phase = 'entry';
    void this.focusIn('textarea');
  }

  private review(draft: Draft): void {
    if (
      this.renewal.checking ||
      this.halted ||
      this.current ||
      draft.state !== 'draft'
    )
      return;
    this.current = draft;
    this.returnTo = draft.email;
  }

  private dropDraft(draft: Draft): void {
    if (this.halted || this.current || draft.state !== 'draft') return;
    draft.state = 'removed';
    this.drafts = [...this.drafts];
    void this.focusIn('.primary-action');
  }

  private onSent(
    e: CustomEvent<{ email?: string; email_sent?: boolean }>
  ): void {
    const draft = this.current;
    if (!this.open || !draft || draft.state !== 'draft') return;
    draft.state = 'sent';
    draft.undelivered = e.detail?.email_sent === false;
    if (e.detail?.email) draft.email = e.detail.email;
    this.drafts = [...this.drafts];
  }

  private onEmailSent(): void {
    if (this.current?.state === 'sent') {
      this.current.undelivered = false;
      this.drafts = [...this.drafts];
    }
  }

  private onUncertain(): void {
    const draft = this.current;
    if (!this.open || !draft || draft.state !== 'draft') return;
    draft.state = 'unconfirmed';
    this.halted = draft;
    this.drafts = [...this.drafts];
  }

  private onPersonClosed(e: Event): void {
    e.stopPropagation();
    const draft = this.current;
    if (!draft) return;
    if (draft.state === 'draft') draft.tried = true;
    this.current = null;
    this.drafts = [...this.drafts];
    if (!this.open) return;
    // The list dialog reopens; sl-initial-focus moves focus back here.
    this.focusTarget = this.halted
      ? '.reconcile'
      : this.remaining.length
        ? `[data-email="${CSS.escape(this.returnTo)}"]`
        : '.primary-action';
  }

  /** The person checked People by hand; nothing is sent again. */
  private reconciled(): void {
    this.halted = null;
    void this.focusIn('.primary-action');
  }

  private async focusIn(selector: string, fallback?: string): Promise<void> {
    await this.updateComplete;
    const root = this.renderRoot;
    const el =
      root.querySelector<HTMLElement>(selector) ??
      (fallback ? root.querySelector<HTMLElement>(fallback) : null);
    el?.focus();
  }

  private close(): void {
    this.reset();
    this.dispatchEvent(
      new CustomEvent('invite-several-closed', {
        bubbles: true,
        composed: true,
      })
    );
  }

  private renderEntry() {
    return html`<form
      class="stack"
      @submit=${(e: Event) => {
        e.preventDefault();
        this.check();
      }}
    >
      <p>
        Each person is reviewed and sent on their own, with their own role and
        tool set. Nothing is sent until you choose Send invite for that person.
      </p>
      <label
        ><span class="label">Email addresses</span>
        <textarea
          rows="5"
          autocomplete="off"
          spellcheck="false"
          .value=${this.text}
          @input=${(e: Event) =>
            (this.text = (e.target as HTMLTextAreaElement).value)}
          @keydown=${(e: KeyboardEvent) => {
            if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              this.check();
            }
          }}
          aria-describedby="addresses-help addresses-error"
        ></textarea>
        <span id="addresses-help" class="help"
          >One per line, or separated by commas. Up to ${MAX_ADDRESSES}.</span
        >
      </label>
      <p id="addresses-error" role="alert" class="error">${this.error}</p>
    </form>`;
  }

  private chip(d: Draft) {
    if (d.undelivered)
      return html`<sl-badge variant="warning"
        >Created · Email not sent</sl-badge
      >`;
    if (d.state === 'sent')
      return html`<sl-badge variant="success">${STATE_LABEL.sent}</sl-badge>`;
    if (d.state === 'unconfirmed')
      return html`<sl-badge variant="warning"
        >${STATE_LABEL.unconfirmed}</sl-badge
      >`;
    return html`<sl-badge variant="neutral"
      >${d.tried ? 'Not sent' : STATE_LABEL.draft}</sl-badge
    >`;
  }

  private renderList() {
    const visible = this.drafts.filter((d) => d.state !== 'removed');
    const sent = visible.filter((d) => d.state === 'sent').length;
    const undelivered = visible.filter((d) => d.undelivered).length;
    const unclear = visible.filter((d) => d.state === 'unconfirmed').length;
    const left = this.remaining.length;
    const { invalid, duplicate } = this.leftOut;
    const busy = Boolean(this.halted || this.current);
    return html`<div class="stack">
      <p role="status">
        ${left} to review · ${sent}
        ${undelivered ? `created · ${undelivered} email delivery failed` : 'sent'}${unclear ? ` · ${unclear} not confirmed` : ''}
      </p>
      ${
        this.halted
          ? html`<div role="alert">
              <p>
                Could not confirm the invitation for
                <b>${this.halted.email}</b>. Check People before continuing. It
                will not be sent again from here.
              </p>
              <sl-button
                size="small"
                class="reconcile"
                @click=${this.reconciled}
                >I checked People</sl-button
              >
            </div>`
          : nothing
      }
      ${
        invalid.length || duplicate.length
          ? html`<div class="help">
              ${invalid.length ? html`<p>Not valid, left out: ${invalid.join(', ')}</p>` : nothing}
              ${duplicate.length ? html`<p>Listed twice, left out: ${duplicate.join(', ')}</p>` : nothing}
            </div>`
          : nothing
      }
      <ul class="drafts" aria-label="Addresses">
        ${visible.map(
          (d) =>
            html`<li>
              <span class="address">${d.email}</span>
              ${this.chip(d)}
              ${
                d.state === 'draft'
                  ? html`<sl-button
                        size="small"
                        data-email=${d.email}
                        ?disabled=${busy}
                        @click=${() => this.review(d)}
                        >Review</sl-button
                      ><sl-button
                        size="small"
                        variant="text"
                        ?disabled=${busy}
                        @click=${() => this.dropDraft(d)}
                        >Remove</sl-button
                      >`
                  : nothing
              }
            </li>`
        )}
      </ul>
      ${
        left
          ? html`<p class="help">
              Closing discards the addresses not yet sent.
            </p>`
          : nothing
      }
    </div>`;
  }

  private renderFoot() {
    const left = this.remaining;
    const busy = Boolean(this.halted || this.current);
    const secondary =
      this.phase === 'list' && left.length
        ? html`<sl-button ?disabled=${busy} @click=${this.edit}
            >Edit addresses</sl-button
          >`
        : html`<sl-button @click=${() => this.dialog?.hide()}
            >Cancel</sl-button
          >`;
    const primary =
      this.phase === 'entry'
        ? html`<sl-button
            class="primary-action"
            variant="primary"
            @click=${this.check}
            >Check addresses</sl-button
          >`
        : left.length
          ? html`<sl-button
              class="primary-action"
              variant="primary"
              ?disabled=${busy}
              @click=${() => this.review(left[0]!)}
              >Review next</sl-button
            >`
          : html`<sl-button
              class="primary-action"
              variant="primary"
              ?disabled=${busy}
              @click=${() => this.dialog?.hide()}
              >Done</sl-button
            >`;
    return html`<div slot="footer" class="foot">${secondary}${primary}</div>`;
  }

  render() {
    const reviewing = this.current;
    return html`<sl-dialog
        data-console-form
        ?open=${this.open && !reviewing}
        @sl-initial-focus=${(e: Event) => {
          const target =
            this.focusTarget ||
            (this.phase === 'entry' ? 'textarea' : '.primary-action');
          this.focusTarget = '';
          e.preventDefault();
          void this.focusIn(target, '.primary-action');
        }}
        @sl-after-hide=${(e: Event) => {
          // A hide that ends after a reopen must not reset the new list.
          if (e.target === this.dialog && !this.dialog.open && !this.current)
            this.close();
        }}
      >
        <span slot="label"
          ><span class="title">Invite several people</span></span
        >
        ${
          this.accessError
            ? html`<p role="alert">
                ${this.accessError}
                <sl-button @click=${this.checkAccess}>Retry</sl-button>
              </p>`
            : !this.verified
              ? html`<p role="status">Checking invitation access…</p>`
              : this.phase === 'entry'
                ? this.renderEntry()
                : this.renderList()
        }
        ${this.verified ? this.renderFoot() : nothing}
      </sl-dialog>
      <invite-person
        queued
        .resumed=${reviewing?.email === this.resumed?.emails && !reviewing?.tried ? this.resumed : undefined}
        .remaining=${this.remaining.filter((d) => d !== reviewing).map((d) => d.email)}
        .initialEmail=${reviewing ? reviewing.email : undefined}
        ?open=${this.open && !!reviewing}
        @invite-person-sent=${this.onSent}
        @invite-email-sent=${this.onEmailSent}
        @invite-person-uncertain=${this.onUncertain}
        @invite-person-closed=${this.onPersonClosed}
      ></invite-person>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'invite-several': InviteSeveral;
  }
}
