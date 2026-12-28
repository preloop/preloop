import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { getAllowance, type AllowanceStatus } from '../allowance-api';
import { disclose } from '../console-motion';
import { consoleHref } from '../console-route-aliases';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatUsd } from '../utils/money';
import { whenQuiet } from '../utils/when-quiet';

const DISMISSED = 'preloop.allowance_notice.dismissed';
export const ALLOWANCE_HREF = '/console/spend/allowance';

/**
 * How much of the built-in model allowance is used, once a line is crossed.
 *
 * On Overview, Spend and Models. The new Home lists the same warning as an
 * Inbox item, so it is not repeated there. Renders nothing before the first
 * line, and nothing at all on a server without the billing extension. A
 * dismissal is for one line on every page: the next line shows it again.
 */
@customElement('allowance-notice')
export class AllowanceNotice extends LitElement {
  /** On Spend: say what is used before any line is crossed, too. */
  @property({ type: Boolean }) always = false;

  @state() private status: AllowanceStatus | null = null;
  @state() private dismissed = '';

  /** Settles when the answer is in; unset until it is asked for. */
  loaded?: Promise<void>;
  private cancel?: () => void;
  private request?: AbortController;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      .notice {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-medium);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface);
        font-size: var(--console-text-body);
      }
      /* Amber only when somebody has to act soon. */
      .notice.act {
        border-color: color-mix(
          in srgb,
          var(--sl-color-warning-500) 35%,
          transparent
        );
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 10%,
          transparent
        );
      }
      .words {
        flex: 1 1 24rem;
        min-width: 0;
        font-variant-numeric: tabular-nums;
      }
      p {
        margin: 0;
      }
      p + p {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      strong {
        font-weight: 600;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }
      a {
        color: var(--console-link-color);
        font-size: var(--console-text-meta);
      }
      button {
        min-width: 32px;
        min-height: 32px;
        border: 0;
        background: none;
        color: var(--console-meta-color);
        font: inherit;
        cursor: pointer;
      }
      button:hover {
        background: var(--console-hover-tint);
      }
      @media (max-width: 767px), (pointer: coarse) {
        button {
          min-width: 44px;
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    try {
      this.dismissed = localStorage.getItem(DISMISSED) ?? '';
    } catch {
      // Without storage the notice stays until the page is left.
    }
    // The page that was opened asks for its own rows first.
    const load = () => {
      this.loaded = this.load();
    };
    if (this.always) load();
    else this.cancel = whenQuiet(load);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.cancel?.();
    this.request?.abort();
  }

  private async load(): Promise<void> {
    if (!localStorage.getItem('accessToken')) return;
    this.request = new AbortController();
    // A notice nobody asked for stays silent when it cannot be read.
    this.status = await getAllowance(this.request.signal).catch(() => null);
  }

  private dismiss(key: string): void {
    this.dismissed = key;
    try {
      localStorage.setItem(DISMISSED, key);
    } catch {
      // Dismissed for this visit only.
    }
  }

  private renderNotice(status: AllowanceStatus) {
    const notice = status.notice!;
    return html`<div
      class="notice ${notice.line >= 90 ? 'act' : ''}"
      role="status"
      data-line=${notice.line}
    >
      <div class="words">
        <p><strong>${notice.title}.</strong> ${notice.text}</p>
        <p>${status.at_limit[0]} ${status.renewal}</p>
      </div>
      <div class="actions">
        ${status.ways.map((way) =>
          way.path
            ? html`<sl-button size="small" href=${consoleHref(way.path)}
                >${way.label}</sl-button
              >`
            : nothing
        )}
        <a href=${consoleHref(ALLOWANCE_HREF)}>See where it went</a>
        <button
          aria-label="Dismiss"
          title="Dismiss until the next line"
          @click=${() => this.dismiss(notice.key)}
        >
          &times;
        </button>
      </div>
    </div>`;
  }

  private renderUse(status: AllowanceStatus) {
    const { spent_usd, limit_usd, basis } = status.allowance;
    return html`<div class="notice" data-testid="allowance-use">
      <div class="words">
        <p>
          Built-in models: ${formatUsd(Number(spent_usd))} of
          ${formatUsd(Number(limit_usd))}
          ${basis === 'monthly' ? 'used this month.' : 'one-time credit used.'}
        </p>
      </div>
      <a href=${consoleHref(ALLOWANCE_HREF)}>See where it went</a>
    </div>`;
  }

  render() {
    const status = this.status;
    const shown = !!status?.notice && status.notice.key !== this.dismissed;
    return html`${disclose(shown, () => this.renderNotice(status!))}${
      status && !shown && this.always ? this.renderUse(status) : nothing
    }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'allowance-notice': AllowanceNotice;
  }
}
