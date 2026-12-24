import { tabPoll } from '../services/tab-poll';
import { parseUTCDate } from '../utils/date';
import { LitElement, html, css } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { getApprovalBypassStatus, revokeAllApprovalBypasses } from '../api';
import type { ApprovalBypassStatus } from '../types';

/**
 * Persistent warning banner shown whenever approval gating is relaxed.
 *
 * Design intent: a bypass must be impossible to forget. The banner is
 * unmissable, states plainly what is switched off, counts down to expiry, and
 * carries a one-click "Restore approvals" action so re-tightening is never
 * more than a single tap away.
 *
 * Colors follow DESIGN.md semantic states, through the Shoelace tokens so
 * they track the console theme: warning amber for a muted-but-still-gating
 * bypass, danger red accents when approvals are actually being skipped. A
 * bypass is a warning condition and is never rendered in neutral chrome.
 */
@customElement('approval-bypass-banner')
export class ApprovalBypassBanner extends LitElement {
  @state()
  private status: ApprovalBypassStatus | null = null;

  @state()
  private revoking = false;

  /** Ticks once a second so the countdown stays honest. */
  @state()
  private now = Date.now();

  private generation = 0;
  private pollTimer?: number;
  private tickTimer?: number;

  static styles = css`
    :host {
      display: block;
    }

    .banner {
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 12px 16px;
      border-radius: 4px;
      /* Theme tokens, not hex: the console theme is a class on <html> that
         the reader picks, and it need not match the OS. */
      border-left: 4px solid var(--sl-color-warning-600);
      background: color-mix(
        in srgb,
        var(--sl-color-warning-500) 12%,
        transparent
      );
      color: var(--console-body-color, var(--sl-color-neutral-900));
      font-size: 14px;
      line-height: 1.4;
    }

    /* Approvals are actually being skipped - the more severe state. */
    .banner.bypassing {
      border-left-color: var(--sl-color-danger-600);
      background: color-mix(
        in srgb,
        var(--sl-color-danger-500) 12%,
        transparent
      );
    }

    .icon {
      flex-shrink: 0;
      font-size: 18px;
      line-height: 1;
    }

    .text {
      flex: 1;
      min-width: 0;
    }

    .title {
      font-weight: 600;
    }

    .detail {
      opacity: 0.85;
      font-size: 13px;
    }

    button {
      flex-shrink: 0;
      background: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
      border: none;
      border-radius: 4px;
      padding: 8px 14px;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      transition: opacity 150ms ease-out;
    }

    button:hover:not(:disabled) {
      opacity: 0.9;
    }

    button:disabled {
      opacity: 0.6;
      cursor: default;
    }

    .actions {
      display: flex;
      gap: 12px;
      align-items: center;
    }

    .policies-link {
      color: inherit;
      text-decoration: underline;
      font-size: 13px;
      font-weight: 600;
      opacity: 0.95;
      padding: 6px 10px;
      border-radius: var(--sl-border-radius-small);
    }
  `;

  private refreshVisible = (): void => {
    if (document.visibilityState !== 'visible') return;
    this.now = Date.now();
    void this.refresh();
  };

  connectedCallback() {
    super.connectedCallback();
    this.refreshVisible();
    document.addEventListener('visibilitychange', this.refreshVisible);
    // Poll so a bypass opened from the phone shows up in an open console tab.
    this.pollTimer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void this.refresh(true);
    }, 30000);
    this.tickTimer = window.setInterval(() => {
      if (this.status?.active && document.visibilityState === 'visible')
        this.now = Date.now();
    }, 1000);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    ++this.generation;
    document.removeEventListener('visibilitychange', this.refreshVisible);
    if (this.pollTimer) window.clearInterval(this.pollTimer);
    if (this.tickTimer) window.clearInterval(this.tickTimer);
  }

  /** Reload bypass status, failing silently (the banner is advisory chrome). */
  private async refresh(poll = false) {
    const generation = ++this.generation;
    try {
      const status = await (poll
        ? tabPoll('bypass', () => getApprovalBypassStatus(true))
        : getApprovalBypassStatus());
      if (generation === this.generation) this.status = status;
    } catch {
      // An active bypass stays on screen when one background check fails.
      if (generation === this.generation && !poll) this.status = null;
    }
  }

  private async handleRestore() {
    this.revoking = true;
    try {
      await revokeAllApprovalBypasses();
      await this.refresh();
      this.dispatchEvent(
        new CustomEvent('bypasses-revoked', {
          bubbles: true,
          composed: true,
        })
      );
    } catch {
      // Leave the banner up; the bypass is still active and must stay visible.
    } finally {
      this.revoking = false;
    }
  }

  /** Human-readable time remaining until the soonest expiry. */
  private countdown(): string {
    const expiry = this.status?.soonest_expiry;
    if (!expiry) return '';
    const msLeft = parseUTCDate(expiry).getTime() - this.now;
    if (msLeft <= 0) return 'expiring now';
    const minutes = Math.floor(msLeft / 60000);
    if (minutes < 1) return 'less than a minute left';
    if (minutes < 60) return `${minutes} min left`;
    const hours = Math.floor(minutes / 60);
    const remainder = minutes % 60;
    return remainder > 0 ? `${hours}h ${remainder}m left` : `${hours}h left`;
  }

  render() {
    if (!this.status?.active) return html``;

    const bypassing = this.status.auto_approve_active;
    const autoApproved = this.status.bypasses.reduce(
      (sum, b) => sum + (b.auto_approved_count ?? 0),
      0
    );

    return html`
      <div class="banner ${bypassing ? 'bypassing' : ''}" role="alert">
        <span class="icon" aria-hidden="true">${bypassing ? '⚠' : '🔕'}</span>
        <div class="text">
          <div class="title">
            ${
              bypassing
                ? 'Approvals are being auto-approved without review'
                : 'Approval notifications are muted'
            }
          </div>
          <div class="detail">
            ${
              bypassing
                ? html`${autoApproved} tool
                  ${autoApproved === 1 ? 'call has' : 'calls have'} run
                  unsupervised. ${this.countdown()}.`
                : html`Agents are still blocked waiting for you.
                  ${this.countdown()}.`
            }
          </div>
        </div>
        <div class="actions">
          <a class="policies-link" href="/console/tools">Review policies</a>
          <button
            @click=${this.handleRestore}
            ?disabled=${this.revoking}
            part="restore"
          >
            ${this.revoking ? 'Restoring…' : 'Restore approvals'}
          </button>
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'approval-bypass-banner': ApprovalBypassBanner;
  }
}
