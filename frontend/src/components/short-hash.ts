import { css, html, LitElement, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';

/** A full SHA-256, with or without its algorithm prefix. */
export function isHash(value: string): boolean {
  return /^(sha256:)?[0-9a-f]{64}$/i.test(value);
}

/** The first characters of a hash, enough to tell two apart. */
export function shortHash(value: string): string {
  return value.replace(/^sha256:/i, '').slice(0, 8);
}

/** A hash as eight characters, with the whole value one press away. */
@customElement('short-hash')
export class ShortHash extends LitElement {
  @property() value = '';
  /** What the value identifies, for the copy button's name. */
  @property() label = 'hash';

  static styles = css`
    :host {
      display: inline-flex;
      align-items: center;
      white-space: nowrap;
    }
    code {
      font-family: var(--sl-font-mono);
    }
    sl-copy-button {
      font-size: inherit;
    }
    sl-copy-button::part(button) {
      padding: var(--sl-spacing-3x-small) var(--sl-spacing-2x-small);
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-copy-button::part(button) {
        min-width: 44px;
        min-height: 44px;
      }
    }
  `;

  render(): unknown {
    if (!this.value) return nothing;
    return html`<code title=${this.value}>${shortHash(this.value)}</code
      ><sl-copy-button
        .value=${this.value}
        copy-label=${`Copy full ${this.label}`}
      ></sl-copy-button>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'short-hash': ShortHash;
  }
}
