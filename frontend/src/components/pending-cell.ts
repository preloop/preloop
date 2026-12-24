import { html, type TemplateResult } from 'lit';

/**
 * A value that is still being read, in a row that is already usable. It holds
 * the cell's height, does not move and is silent to a screen reader: the list
 * announces itself once it is complete.
 */
export function pendingCell(): TemplateResult {
  return html`<span
    data-pending-cell
    aria-hidden="true"
    style="display:inline-block;vertical-align:middle;inline-size:4ch;block-size:0.8em;background:var(--sl-color-neutral-100);border-radius:var(--sl-border-radius-medium)"
  ></span>`;
}
