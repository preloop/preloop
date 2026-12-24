import { LitElement, html, css } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import type SlTooltip from '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';

/**
 * A figure that needs a sentence, with the sentence on the figure itself.
 *
 * Hover, keyboard focus and a tap all open it, and a screen reader hears it
 * with the value. It replaces a legend line above the table.
 */
@customElement('explained-value')
export class ExplainedValue extends LitElement {
  @property() value = '';
  @property() reason = '';

  /** A tap also focuses the button; opening again must not close it. */
  private explain(event: Event): void {
    const button = event.currentTarget as HTMLElement;
    void (button.closest('sl-tooltip') as SlTooltip).show();
  }

  render(): unknown {
    return html`<sl-tooltip hoist trigger="hover focus">
      <span slot="content">${this.reason}</span>
      <button
        type="button"
        aria-label=${this.value + '. ' + this.reason}
        @click=${this.explain}
      >
        ${this.value}
      </button>
    </sl-tooltip>`;
  }

  static styles = css`
    :host {
      display: inline;
    }
    button {
      position: relative;
      padding: 0;
      border: 0;
      background: none;
      color: inherit;
      font: inherit;
      font-variant-numeric: inherit;
      text-align: inherit;
      text-decoration: underline dotted var(--console-meta-color);
      text-underline-offset: 3px;
      cursor: help;
    }
    button:focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: 2px;
      border-radius: 2px;
    }
    @media (max-width: 767px), (pointer: coarse) {
      button::after {
        content: '';
        position: absolute;
        inset: -12px -10px;
      }
    }
  `;
}

declare global {
  interface HTMLElementTagNameMap {
    'explained-value': ExplainedValue;
  }
}
