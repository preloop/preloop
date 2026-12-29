import { css, html, LitElement, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  heldChoice,
  heldUntil,
  isHeld,
  onHeld,
  undoHeld,
} from '../approval-hold';
import type { InboxRow } from '../console-inbox-item';
import { deliberatePressesOnly } from '../utils/deliberate-press';
import { opensFirst } from '../utils/extension-risk';
import { stepOf } from '../utils/extension-step';
import './hold-countdown';

/** A press this soon after rows moved was aimed at what stood there before. */
const SETTLE_MS = 600;

export interface ExtensionStepDetail {
  rows: InboxRow[];
  approve: boolean;
}

/**
 * Approve and Deny for the exact versions on screen: one row, or a group of
 * alike ones. The Inbox holds the decision, sends it and says what became of
 * it, so a row that closes or scrolls away never loses it.
 */
@customElement('inbox-extension-step')
export class InboxExtensionStep extends LitElement {
  @property({ attribute: false }) rows: readonly InboxRow[] = [];
  /** What the buttons are about, for a screen reader. */
  @property() about = '';
  /** Why the last try did not count. */
  @property() problem = '';
  @property({ type: Boolean }) busy = false;
  /** Offer to open the row in place of Approve. */
  @property({ type: Boolean }) look = false;
  /** Only Deny: these are opened one by one before they are approved. */
  @property({ type: Boolean }) denyOnly = false;
  /** When rows last moved, so a press aimed at another row is not one here. */
  @property({ attribute: false }) movedAt = -Infinity;
  private moved = false;
  private unwatch?: () => void;

  constructor() {
    super();
    deliberatePressesOnly(this);
  }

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
      display: inline-flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: flex-end;
      gap: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    [role='alert'] {
      flex-basis: 100%;
      overflow-wrap: anywhere;
    }
    sl-button[variant='success']::part(base) {
      background: color-mix(
        in srgb,
        var(--sl-color-success-500) 16%,
        transparent
      );
      border-color: transparent;
      color: var(--sl-color-success-800);
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: 44px;
      }
    }
  `;

  private decide(approve: boolean): void {
    if (this.busy) return;
    this.moved = performance.now() - this.movedAt < SETTLE_MS;
    if (this.moved) {
      this.requestUpdate();
      return;
    }
    this.dispatchEvent(
      new CustomEvent<ExtensionStepDetail>('inbox-extension-step', {
        detail: { rows: [...this.rows], approve },
        bubbles: true,
        composed: true,
      })
    );
  }

  /** Focus Undo while there is one. */
  focusUndo(): boolean {
    const undo = this.renderRoot.querySelector<HTMLElement>('[data-undo]');
    undo?.focus({ preventScroll: true });
    return !!undo;
  }

  render(): unknown {
    const { rows, about } = this;
    if (!rows.length) return nothing;
    if (rows.every((row) => isHeld(row.id))) {
      const approve = heldChoice(rows[0].id) !== false;
      return html`<span role="status"
          ><hold-countdown .until=${heldUntil(rows[0].id)}
            >${approve ? 'Approving' : 'Denying'}</hold-countdown
          ></span
        ><sl-button
          size="small"
          data-undo
          aria-label=${`Undo: ${about}`}
          @click=${() => undoHeld(...rows.map((row) => row.id))}
          >Undo</sl-button
        >`;
    }
    const many = rows.length > 1 ? ` ${rows.length.toLocaleString()}` : '';
    const problem = this.moved ? 'The list moved. Press again.' : this.problem;
    return html`<sl-button
        size="small"
        data-deny
        aria-label=${`Deny${many}: ${about}`}
        ?disabled=${this.busy}
        @click=${() => this.decide(false)}
        >Deny${many}</sl-button
      >${this.denyOnly ? nothing : this.look ? this.renderLook() : this.renderApprove(many)}${problem ? html`<div role="alert">${problem}</div>` : nothing}`;
  }

  private renderLook(): unknown {
    return html`<sl-button
      size="small"
      data-look
      aria-label=${`Review: ${this.about}`}
      @click=${() => this.dispatchEvent(new CustomEvent('inbox-extension-look', { bubbles: true, composed: true }))}
      >Review</sl-button
    >`;
  }

  private renderApprove(many: string): unknown {
    const { about } = this;
    return html`<sl-button
      size="small"
      variant=${this.rows.some((row) => opensFirst(row) || stepOf(row) === 'confirm') ? 'default' : 'success'}
      data-approve
      aria-label=${`${many ? `Approve${many}` : 'Approve this version'}: ${about}`}
      ?loading=${this.busy}
      ?disabled=${this.busy}
      @click=${() => this.decide(true)}
      >${many ? `Approve${many}` : 'Approve this version'}</sl-button
    >`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-extension-step': InboxExtensionStep;
  }
}
