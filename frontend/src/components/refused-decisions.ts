import { css, html, LitElement, nothing } from 'lit';
import { customElement } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import {
  onRefusals,
  putAwayRefusal,
  refusedDecisions,
} from '../console-refusals';

/**
 * Decisions the server refused, above every page until each is put away. The
 * row they came from is often gone by then, and with it any message on it.
 */
@customElement('refused-decisions')
export class RefusedDecisions extends LitElement {
  private unsubscribe?: () => void;

  static styles = css`
    :host {
      display: block;
    }
    ul {
      margin: 0;
      padding: 0;
      list-style: none;
      max-height: 40vh;
      overflow-y: auto;
      background: var(--console-surface);
    }
    li {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0 var(--sl-spacing-small);
      padding: var(--sl-spacing-x-small) var(--console-page-padding-x, 24px);
      border-bottom: 1px solid var(--console-hairline);
      border-inline-start: 3px solid var(--sl-color-warning-600);
      font-size: var(--console-text-body, 14px);
      line-height: 1.45;
    }
    p {
      flex: 1 1 20rem;
      min-width: 0;
      margin: 0;
      overflow-wrap: anywhere;
    }
    small {
      display: block;
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
    a,
    button {
      display: inline-flex;
      align-items: center;
      min-height: 32px;
      padding: 0 var(--sl-spacing-2x-small);
      border: 0;
      border-radius: var(--sl-border-radius-small);
      background: none;
      color: var(--console-link-color);
      font: inherit;
      text-decoration: none;
      cursor: pointer;
    }
    a:hover,
    button:hover {
      text-decoration: underline;
    }
    a:focus-visible,
    button:focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: var(--sl-focus-ring-offset);
    }
    @media (max-width: 767px), (pointer: coarse) {
      a,
      button {
        min-height: 44px;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    this.unsubscribe = onRefusals(() => this.requestUpdate());
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unsubscribe?.();
  }

  private putAway(id: string): void {
    putAwayRefusal(id);
    void this.updateComplete.then(() => {
      const next = this.renderRoot.querySelector<HTMLElement>('button');
      const root = this.getRootNode() as Document | ShadowRoot;
      (next ?? root.querySelector<HTMLElement>('#console-main'))?.focus({
        preventScroll: true,
      });
    });
  }

  render(): unknown {
    const items = refusedDecisions();
    // The live region is there before its first line, so it is announced.
    return html`<div role="alert">
      ${
        items.length
          ? html`<ul aria-label="Decisions that did not count">
              ${repeat(
                items,
                (item) => item.id,
                (item) =>
                  html`<li data-refused=${item.id}>
                    <p>${item.text}<small>${item.about}</small></p>
                    <a href=${item.href}>Open case</a>
                    <button
                      type="button"
                      aria-label=${`OK, put away: ${item.about}`}
                      @click=${() => this.putAway(item.id)}
                    >
                      OK
                    </button>
                  </li>`
              )}
            </ul>`
          : nothing
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'refused-decisions': RefusedDecisions;
  }
}
