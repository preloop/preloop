import { LitElement, css, html, unsafeCSS } from 'lit';
import type { SupportAssistant } from '../../components/support-assistant';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '../../components/view-header';
import consoleStyles from '../../styles/console-styles.css?inline';

/** The event the support assistant listens for to open itself. */
export const OPEN_SUPPORT_EVENT = 'preloop-open-support';

/**
 * The support address. Help is the support assistant that sits over every
 * console page; this page gives it a stable address (and a Settings one)
 * and opens it, so a bookmarked or typed support link never lands on Not
 * found. Registered only where the server offers support.
 */
@customElement('support-view')
export class SupportView extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
    `,
  ];

  @state() private available?: boolean;

  protected async firstUpdated(): Promise<void> {
    const assistant =
      document.querySelector<SupportAssistant>('support-assistant');
    await assistant?.ready;
    if (!this.isConnected) return;
    this.available = assistant?.available === true;
    if (this.available) this.open();
  }

  private open(): void {
    window.dispatchEvent(new Event(OPEN_SUPPORT_EVENT));
  }

  render() {
    return html`<view-header
      headerText="Support"
      description=${this.available !== false ? 'Ask Preloop support about this account. Replies stay in your conversation.' : 'Support is unavailable. Try again later.'}
    >
      <sl-button
        slot="main-column"
        variant="primary"
        ?disabled=${!this.available}
        size="small"
        @click=${() => this.open()}
        >Ask Preloop support</sl-button
      >
    </view-header>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'support-view': SupportView;
  }
}
