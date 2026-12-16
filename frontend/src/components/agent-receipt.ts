/**
 * One linked sentence per change the Preloop agent made, with Undo.
 *
 * The sentence, the object and the Undo eligibility come from the audit
 * receipt on the server, never from the model's reply. Undo reviews the
 * exact inverse first (the server rechecks the current version, the person's
 * current rights and the window), then runs it once and links its new event.
 */
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import { recordRead } from '../views/authed/record-list';
import { confirmDialog } from './confirm-dialog';
import { statusBadge } from '../utils/status-badge';

export interface AgentChange {
  audit_id: string;
  change_id: string | null;
  kind: 'change' | 'undo';
  sentence: string;
  object_id: string;
  undo_of: string | null;
  can_undo: boolean;
  undo_reason: string | null;
  expires_at: string | null;
}

/** Undo can be refused with a reason; this keeps the server's sentence. */
export const VERIFY_LATER = 'Could not verify yet. Check again.';

export function auditHref(auditId: string): string {
  return '/console/audit?entry=' + encodeURIComponent(auditId);
}

@customElement('agent-receipt')
export class AgentReceipt extends LitElement {
  @property({ attribute: false }) change: AgentChange | null = null;
  /** The person may read the Audit log. */
  @property({ type: Boolean, attribute: 'can-audit' }) canAudit = false;

  @state() private pending = false;
  @state() private refusal = '';

  static styles = css`
    :host {
      display: block;
    }
    .row {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 4px 10px;
      padding: 8px 0;
      border-top: 1px solid var(--console-hairline);
      font-size: var(--console-text-body);
    }
    .sentence {
      flex: 1 1 12rem;
      min-width: 0;
      overflow-wrap: anywhere;
    }
    a,
    button.link {
      color: var(--console-link-color);
      font: inherit;
      background: none;
      border: 0;
      padding: 0;
      cursor: pointer;
      text-decoration: none;
      min-height: 24px;
    }
    a:hover,
    button.link:hover {
      text-decoration: underline;
    }
    button.link[disabled] {
      color: var(--console-meta-color);
      cursor: default;
      text-decoration: none;
    }
    .reason {
      flex-basis: 100%;
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
    @media (pointer: coarse) {
      a,
      button.link {
        min-height: 44px;
      }
    }
  `;

  private async undo(): Promise<void> {
    const change = this.change;
    if (!change?.change_id || this.pending || !change.can_undo) return;
    this.pending = true;
    this.refusal = '';
    const path =
      '/agent/changes/' + encodeURIComponent(change.change_id) + '/undo';
    try {
      const review = await recordRead<{
        description: string;
        revision: string;
      }>(path + '/preview', undefined, {});
      if (!review.description || !review.revision) throw Error(VERIFY_LATER);
      const ok = await confirmDialog({
        title: 'Undo',
        message: review.description,
        detail: 'Runs with your current permissions and rules.',
        confirmLabel: 'Undo',
        variant: 'danger',
      });
      if (!ok) return;
      const receipt = await recordRead<{ audit_id: string }>(path, undefined, {
        revision: review.revision,
      });
      if (!receipt.audit_id) throw Error(VERIFY_LATER);
      this.dispatchEvent(
        new CustomEvent('agent-changed', {
          detail: { audit_id: receipt.audit_id },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      this.refusal = error instanceof Error ? error.message : VERIFY_LATER;
    } finally {
      this.pending = false;
    }
  }

  render() {
    const change = this.change;
    if (!change) return nothing;
    const undone = change.undo_reason === 'This change was already undone.';
    const reason = this.refusal || (undone ? '' : change.undo_reason);
    return html`<div class="row" data-kind=${change.kind}>
      <span class="sentence" data-testid="receipt-sentence"
        >${change.sentence}</span
      >
      ${undone ? statusBadge('Undone') : nothing}
      ${
        this.canAudit
          ? html`<a href=${auditHref(change.audit_id)}>Audit log</a>`
          : nothing
      }
      ${
        change.kind === 'change' && !undone
          ? html`<button
              class="link"
              type="button"
              data-testid="receipt-undo"
              ?disabled=${!change.can_undo || this.pending}
              aria-describedby=${reason ? 'reason' : nothing}
              @click=${() => void this.undo()}
            >
              ${this.pending ? 'Checking…' : 'Undo'}
            </button>`
          : nothing
      }
      ${
        reason
          ? html`<span class="reason" id="reason" role="status"
              >${reason}</span
            >`
          : nothing
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-receipt': AgentReceipt;
  }
}
