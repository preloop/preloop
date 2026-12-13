import { LitElement, html, css, unsafeCSS, type PropertyValues } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { pageTitle } from '../utils/page-title';
import { lastInputModality, trackInputModality } from '../utils/input-modality';

export { pageTitle };

@customElement('view-header')
export class ViewHeader extends LitElement {
  @property({ type: String })
  headerText = '';

  @property({ type: String })
  description = '';

  @property({ type: String })
  width = '';

  connectedCallback(): void {
    super.connectedCallback();
    trackInputModality();
  }

  private _onHeadingFocus(event: FocusEvent): void {
    const heading = event.currentTarget as HTMLElement;
    heading.toggleAttribute(
      'data-quiet-focus',
      lastInputModality() !== 'keyboard'
    );
  }

  private _onHeadingBlur(event: FocusEvent): void {
    (event.currentTarget as HTMLElement).removeAttribute('data-quiet-focus');
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        /* The header owns the gap to the page content below it. Pages must
           not add their own spacers or negative margins to compensate. */
        margin-bottom: var(--sl-spacing-large);
      }
      /* The shared .header margin and the column's flex gap are for page
         sections. Inside the header they stacked to ~44px between the
         title and the line that explains it, so the description read as
         the start of the page body. Spacing here is set per slot instead. */
      .main-column {
        gap: 0;
      }
      .header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-medium);
        margin-bottom: 0;
      }
      ::slotted([slot='top']) {
        margin-bottom: var(--sl-spacing-small);
      }
      /* The shell focuses this heading after each navigation for screen
         readers. The ring is for keyboard users; a pointer or direct load
         marks the focus quiet. */
      h1[data-quiet-focus]:focus {
        outline: none;
      }
      h1 {
        margin: 0;
        font-size: var(--console-text-h1);
        line-height: 2rem;
        font-weight: 600;
        letter-spacing: -0.01em;
      }
      .description,
      ::slotted([slot='description']) {
        margin: var(--sl-spacing-2x-small) 0 0;
        color: var(--console-help-color);
        font-size: var(--console-text-prose);
        line-height: var(--console-prose-leading);
        max-inline-size: var(--console-reading-width);
        overflow-wrap: anywhere;
      }
      /* Page-level meta ("Updated just now") sits opposite the title, in the
         meta register: it says when, not what. */
      ::slotted([slot='meta']) {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-variant-numeric: tabular-nums;
      }
      /* Phones: the title and its actions cannot share one nowrap row, so the
         actions drop to their own full-width row and wrap inside it. Without
         this the primary button is clipped at the right edge (390px). */
      @media (max-width: 640px) {
        .header {
          flex-wrap: wrap;
          align-items: flex-start;
        }
        ::slotted([slot='main-column']) {
          width: 100%;
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
        }
      }
    `,
  ];

  /**
   * Every console page renders one view-header, so it is the one place that
   * can name the browser tab after the page. Without it every tab, history
   * entry and bookmark carried the marketing tagline.
   */
  protected updated(changed: PropertyValues<this>): void {
    super.updated(changed);
    if (changed.has('headerText') && this.headerText) {
      document.title = pageTitle(this.headerText);
      this.dispatchEvent(
        new CustomEvent('console-view-heading-ready', {
          bubbles: true,
          composed: true,
        })
      );
    }
  }

  render() {
    return html`
      <div class="column-layout ${this.width}">
        <div class="main-column">
          <slot name="top"></slot>
          <div class="header">
            <h1
              tabindex="-1"
              @focus=${this._onHeadingFocus}
              @blur=${this._onHeadingBlur}
              style="display: flex; align-items: center; gap: 12px;"
            >
              <slot name="title-prefix"></slot>${this.headerText}
            </h1>
            <slot name="main-column"></slot>
            <slot name="meta"></slot>
          </div>
          ${
            this.description
              ? html`<p class="description">${this.description}</p>`
              : html`<slot name="description"></slot>`
          }
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'view-header': ViewHeader;
  }
}
