import { css, html, LitElement, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  dismissalText,
  dismissInboxItems,
  inboxClosed,
  isRequestRow,
  undoDismissal,
} from '../console-inbox-dismiss';
import { pendingDecision, type InboxRow } from '../console-inbox-item';
import { isHeld, onHeld } from '../approval-hold';
import { deliberatePressesOnly } from '../utils/deliberate-press';
import { requestTitle, type InboxDecidedDetail } from './inbox-decision';

/** A press this soon after rows moved was aimed at what stood there before. */
const SETTLE_MS = 600;

/**
 * Dismiss on one row of the Inbox or Home.
 *
 * The row stays until the server has answered. It then leaves the way a
 * decided row does, through `inbox-decided`, with what happened in its place.
 */
@customElement('inbox-dismiss')
export class InboxDismiss extends LitElement {
  @property({ attribute: false }) row?: InboxRow;
  /** When rows last moved, so a press aimed at another row is not one here. */
  @property({ attribute: false }) movedAt = -Infinity;

  @state() private busy = false;
  @state() private message = '';

  constructor() {
    super();
    deliberatePressesOnly(this);
  }

  private unwatch?: () => void;

  connectedCallback(): void {
    super.connectedCallback();
    this.unwatch = onHeld(() => this.requestUpdate());
  }

  disconnectedCallback(): void {
    this.unwatch?.();
    super.disconnectedCallback();
  }

  static styles = css`
    :host {
      display: inline-block;
      flex: none;
    }
    sl-button::part(base) {
      color: var(--console-meta-color);
    }
    sl-button:hover::part(base) {
      color: var(--sl-color-neutral-900);
    }
    [role='alert'] {
      max-width: 18rem;
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: 44px;
      }
    }
  `;

  /** Close the row without deciding it. */
  async dismiss(): Promise<void> {
    const { row } = this;
    if (!row?.can_dismiss || this.busy || isHeld(row.id)) return;
    if (performance.now() - this.movedAt < SETTLE_MS) {
      this.message = 'The list moved. Press Dismiss again.';
      return;
    }
    this.setAttribute('aria-busy', 'true');
    const settle = pendingDecision(this, row, false);
    this.busy = true;
    this.message = '';
    try {
      const [outcome] = await dismissInboxItems([row]);
      const text =
        outcome.result === 'dismissed'
          ? `Dismissed: ${requestTitle(row)}`
          : dismissalText(outcome);
      const gone = ['dismissed', 'already_decided', 'not_found'];
      if (gone.includes(outcome.result) && this.isConnected)
        this.dispatchEvent(
          new CustomEvent<InboxDecidedDetail>('inbox-decided', {
            detail: {
              id: row.id,
              approved: false,
              text,
              ...(isRequestRow(row) && {
                href: `/console/approvals/${encodeURIComponent(row.id.slice('approval:'.length))}`,
              }),
              ...(outcome.can_restore && {
                undo: () => undoDismissal(row.id),
              }),
            },
            bubbles: true,
            composed: true,
          })
        );
      else this.message = text;
      settle(!gone.includes(outcome.result));
      inboxClosed();
    } catch (error) {
      settle(true);
      const status = (error as { status?: number }).status;
      this.message =
        status !== undefined && status < 500
          ? 'You may not dismiss this item.'
          : 'Could not confirm it. Check the Inbox before you try again.';
    } finally {
      this.removeAttribute('aria-busy');
      this.busy = false;
    }
  }

  render(): unknown {
    const { row } = this;
    if (!row?.can_dismiss || isHeld(row.id)) return nothing;
    return html`<sl-button
        size="small"
        variant="text"
        data-dismiss
        title="Closes it without a decision. Nothing is started."
        aria-label=${`Dismiss: ${requestTitle(row)}`}
        aria-busy=${this.busy}
        ?disabled=${this.busy}
        @click=${() => void this.dismiss()}
        >${this.busy ? 'Dismissing…' : 'Dismiss'}</sl-button
      >${this.message ? html`<div role="alert">${this.message}</div>` : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-dismiss': InboxDismiss;
  }
}
