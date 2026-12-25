import { disclose } from '../console-motion';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { entryScript, pollRelease } from '../services/console-release';

/** How often a visible tab asks whether it still runs the current release. */
export const RELEASE_CHECK_MS = 30 * 60_000;
/** A release is announced once a second answer agrees, not mid-rollout. */
export const RELEASE_CONFIRM_MS = 2 * 60_000;

/**
 * Tells a tab left open across a release that a newer console is ready.
 *
 * A tab keeps the code it was opened with, for days if nobody reloads it.
 * This only offers the reload: the page never reloads by itself, because it
 * may hold a draft. Development builds have no named script and never ask.
 */
@customElement('console-reload-notice')
export class ConsoleReloadNotice extends LitElement {
  /** The script this tab runs. */
  @property({ attribute: false }) loaded = entryScript(document);
  @property({ attribute: false }) check = pollRelease;
  @property({ attribute: false }) reload = (): void => location.reload();
  @state() private ready = '';
  @state() private dismissed = '';
  private seen = '';
  private asked = Date.now();
  private timer?: number;
  private asking = false;

  static styles = css`
    :host {
      display: block;
    }
    .notice {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 8px var(--console-page-padding-x, 24px);
      background: var(--console-surface);
      border-bottom: 1px solid var(--console-hairline);
      color: var(--console-body-color);
      font-size: var(--console-text-body, 14px);
      line-height: 1.4;
    }
    sl-icon {
      flex-shrink: 0;
      color: var(--console-meta-color);
    }
    p {
      flex: 1;
      min-width: 0;
      margin: 0;
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    document.addEventListener('visibilitychange', this.returned);
    this.plan(RELEASE_CHECK_MS);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    document.removeEventListener('visibilitychange', this.returned);
    window.clearTimeout(this.timer);
  }

  private plan(wait: number): void {
    window.clearTimeout(this.timer);
    if (!this.loaded || !this.isConnected || document.hidden) return;
    this.timer = window.setTimeout(() => void this.ask(), wait);
  }

  /** A tab hidden for hours asks soon after it is opened again. */
  private returned = (): void => {
    const due = this.asked + RELEASE_CHECK_MS - Date.now();
    this.plan(Math.max(due, 5_000));
  };

  private async ask(): Promise<void> {
    if (this.asking) return;
    this.asking = true;
    this.asked = Date.now();
    // Offline, a proxy page or an older server says nothing about a release.
    const current = await this.check().catch(() => undefined);
    this.asking = false;
    if (!this.isConnected) return;
    let wait = RELEASE_CHECK_MS;
    if (current && current !== this.loaded) {
      if (current === this.seen) this.ready = current;
      else wait = RELEASE_CONFIRM_MS;
      this.seen = current;
    } else if (current) this.seen = this.ready = '';
    this.plan(wait);
  }

  render(): unknown {
    return html`<div role="status">
      ${disclose(
        !!this.ready && this.ready !== this.dismissed,
        () =>
          html`<div class="notice">
            <sl-icon name="arrow-clockwise" aria-hidden="true"></sl-icon>
            <p>
              A newer version of the console is ready. Reload when it suits you.
            </p>
            <sl-button size="small" @click=${() => this.reload()}
              >Reload</sl-button
            >
            <sl-icon-button
              name="x-lg"
              label="Dismiss"
              @click=${() => (this.dismissed = this.ready)}
            ></sl-icon-button>
          </div>`
      )}
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'console-reload-notice': ConsoleReloadNotice;
  }
}
