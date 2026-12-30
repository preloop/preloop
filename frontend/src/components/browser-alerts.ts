/**
 * Whether this browser may show Preloop's alerts, and the one place that asks.
 *
 * A browser asks a person once. A prompt nobody expected is often refused,
 * and only the browser's own settings undo a refusal, so the request always
 * follows a click on a button that says what it is for.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import consoleStyles from '../styles/console-styles.css?inline';

const OFFER_KEY = 'preloop.browser_alerts.offer';

@customElement('browser-alerts')
export class BrowserAlerts extends LitElement {
  /** An offer in passing: shown until it is answered or put away, once. */
  @property({ type: Boolean, reflect: true }) offer = false;
  @state() private permission: NotificationPermission | 'unsupported' =
    'Notification' in window ? Notification.permission : 'unsupported';
  @state() private answered = localStorage.getItem(OFFER_KEY) === 'seen';

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      :host([offer]) .row {
        padding-block: var(--sl-spacing-medium);
      }
      :host([hidden]) {
        display: none;
      }
      .row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      .row > div:first-child {
        flex: 1 1 18rem;
        min-width: 0;
      }
      p {
        margin: 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .answers {
        display: flex;
        gap: var(--sl-spacing-small);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
    `,
  ];

  private ask = async (): Promise<void> => {
    try {
      this.permission = await Notification.requestPermission();
    } catch {
      this.permission = Notification.permission;
    }
    if (this.permission !== 'default') this.putAway();
  };

  private putAway = (): void => {
    this.answered = true;
    localStorage.setItem(OFFER_KEY, 'seen');
  };

  private get description(): string {
    switch (this.permission) {
      case 'granted':
        return 'On in this browser. Turn them off in the browser’s site settings.';
      case 'denied':
        return 'Blocked in this browser. Allow notifications for this site in the browser’s settings, then reload.';
      case 'unsupported':
        return 'This browser cannot show alerts.';
      default:
        return 'See when an approval waits or a run ends, while Preloop is open in a tab.';
    }
  }

  @state() private testMessage = '';
  private testBrowser(): void {
    try {
      const alert = new Notification('Preloop notification test', {
        body: 'No action is needed.',
      });
      alert.onerror = () => {
        this.testMessage = 'The browser could not show the alert.';
      };
      this.testMessage = 'Test requested in this browser.';
    } catch {
      this.testMessage = 'Check notification permissions in this browser.';
    }
  }

  render(): unknown {
    if (this.offer && (this.answered || this.permission !== 'default'))
      return nothing;
    return html`<div class="row" data-permission=${this.permission}>
      <div>
        Browser alerts
        <p role="status">${this.description} ${this.testMessage}</p>
      </div>
      ${
        this.permission === 'default'
          ? html`<div class="answers">
              <sl-button size="small" data-ask @click=${this.ask}
                >Turn on</sl-button
              >
              ${this.offer ? html`<sl-button size="small" variant="text" data-later @click=${this.putAway}>Not now</sl-button>` : nothing}
            </div>`
          : !this.offer && this.permission === 'granted'
            ? html`<sl-button size="small" @click=${this.testBrowser}
                >Test browser</sl-button
              >`
            : nothing
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'browser-alerts': BrowserAlerts;
  }
}
