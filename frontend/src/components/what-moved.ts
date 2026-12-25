import { LitElement, css, html, type TemplateResult } from 'lit';
import { customElement, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import { loadCapabilities } from '../capabilities';
import {
  ciAdministration,
  completeCiCapabilities,
} from '../ci-administration-api';
import { consoleMoves } from '../utils/console-moves';

/** How long the list waits to learn what this server is set up for. */
const SETUP_WAIT_MS = 400;

async function setUp(): Promise<ReadonlySet<string>> {
  const [ready, ci] = await Promise.all([
    loadCapabilities(),
    ciAdministration.capabilities().catch(() => null),
  ]);
  const all = new Set<string>(ready);
  if (completeCiCapabilities(ci) && ci?.can_view) all.add('ci');
  return all;
}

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

  @state() private ready: ReadonlySet<string> = new Set();

  async firstUpdated(): Promise<void> {
    const read = setUp().then((ready) => {
      this.ready = ready;
    });
    await Promise.race([
      read,
      new Promise((resolve) => setTimeout(resolve, SETUP_WAIT_MS)),
    ]);
    await this.updateComplete;
    if (this.isConnected) void this.dialog.show();
  }

  render(): TemplateResult {
    return html`<sl-dialog
      label="What moved"
      @sl-after-hide=${() => this.remove()}
    >
      <p>Your data and settings are the same in both consoles.</p>
      <ul>
        ${consoleMoves(this.ready).map(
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
