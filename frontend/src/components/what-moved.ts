import { LitElement, css, html, type TemplateResult } from 'lit';
import { customElement, query } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import { consoleMoves } from '../utils/console-moves';

/** Which Classic page is where now, from Help at any time. */
@customElement('what-moved')
export class WhatMoved extends LitElement {
  static styles = [
    consoleDialogStyles,
    css`
      p {
        margin: 0 0 var(--sl-spacing-small);
        color: var(--console-body-color);
      }
      ul {
        margin: 0;
        padding: 0;
        list-style: none;
      }
      li {
        padding: var(--sl-spacing-x-small) 0;
        border-top: 1px solid var(--console-hairline);
        color: var(--console-meta-color);
      }
      a {
        color: var(--console-link-color, var(--sl-color-primary-700));
      }
      a:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      @media (max-width: 767px), (pointer: coarse) {
        li {
          padding: var(--sl-spacing-small) 0;
        }
      }
    `,
  ];

  @query('sl-dialog') private dialog!: SlDialog;

  firstUpdated(): void {
    void this.dialog.show();
  }

  render(): TemplateResult {
    return html`<sl-dialog
      label="What moved"
      @sl-after-hide=${() => this.remove()}
    >
      <p>Your data and settings are the same in both consoles.</p>
      <ul>
        ${consoleMoves().map(
          (move) =>
            html`<li>
              <a href=${move.href} @click=${() => void this.dialog.hide()}
                >${move.now}</a
              >
              replaces ${move.was}
            </li>`
        )}
      </ul>
    </sl-dialog>`;
  }
}

/** Open the list over the page. A second call keeps the one that is open. */
export function openWhatMoved(): void {
  if (document.querySelector('what-moved')) return;
  document.body.append(document.createElement('what-moved'));
}

declare global {
  interface HTMLElementTagNameMap {
    'what-moved': WhatMoved;
  }
}
