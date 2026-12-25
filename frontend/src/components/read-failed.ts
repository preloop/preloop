import { LitElement, css, html, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import consoleStyles from '../styles/console-styles.css?inline';

/**
 * Whether a failed read is the server's answer that a card is not here (404)
 * or not for this person (403). Anything else is a fault worth saying.
 */
export function notOffered(error: unknown): boolean {
  const status = (error as { status?: unknown } | null)?.status;
  return status === 403 || status === 404;
}

/** The element that has keyboard focus, through every shadow root. */
function focused(): Element | null {
  let active = document.activeElement;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement;
  return active;
}

/** Says in place that something could not be loaded, and loads it again. */
@customElement('read-failed')
export class ReadFailed extends LitElement {
  @property() message = '';
  /** Reads again. The owner removes this element when that worked. */
  @property({ attribute: false }) retry: () => Promise<void> = async () => {};
  /** Takes the focus when the button goes away with it. */
  @property({ attribute: false }) focusAfter: () => HTMLElement | null = () =>
    null;
  @state() private busy = false;

  private async again(): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    const button = focused();
    try {
      await this.retry();
    } finally {
      this.busy = false;
    }
    // Let the owner render its card before looking for a lost focus.
    await new Promise((done) => requestAnimationFrame(() => done(null)));
    // Only a focus that was lost moves, never one the person moved.
    const now = focused();
    if (button && !button.isConnected && (!now || now === document.body))
      this.focusAfter()?.focus();
  }

  render() {
    return html`<p role="status">
        ${this.busy ? 'Trying again…' : this.message}
      </p>
      <sl-button size="small" ?loading=${this.busy} @click=${this.again}
        >Try again</sl-button
      >`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }
      p {
        margin: 0;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
    `,
  ];
}
