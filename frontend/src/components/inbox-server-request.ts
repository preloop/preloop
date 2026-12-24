import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import type { InboxRow } from '../console-inbox-item';
import consoleStyles from '../styles/console-styles.css?inline';
import { answerServerRequest } from '../utils/server-requests';
import type { InboxDecidedDetail } from './inbox-decision';

interface Evidence {
  request_id: string;
  person: string;
  requested: string;
  url?: string | null;
  reasons?: { person: string; reason: string }[];
  reason?: string;
  decision_reason?: string | null;
  server_id?: string | null;
  state?: string;
}

/** A server members ask for: connect it, or decline with a reason. */
@customElement('inbox-server-request')
export class InboxServerRequest extends LitElement {
  @property({ attribute: false }) row?: InboxRow;
  @state() private declining = false;
  @state() private reason = '';
  @state() private busy = false;
  @state() private message = '';
  @state() private done = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      dl {
        margin: 0;
      }
      .fact {
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      dd {
        margin: 2px 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      p {
        margin: 0 0 var(--sl-spacing-x-small);
      }
      sl-input {
        flex: 1 1 100%;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        align-items: center;
        margin-top: var(--sl-spacing-small);
      }
      a {
        color: var(--console-link-color);
      }
      [role='alert'] {
        margin: var(--sl-spacing-x-small) 0 0;
        font-size: var(--console-text-meta);
        color: var(--sl-color-warning-800);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
      }
    `,
  ];

  private async decline(evidence: Evidence): Promise<void> {
    const reason = this.reason.trim();
    if (this.busy || !this.row) return;
    if (!reason) {
      this.message = 'Say why, so the person knows what to do instead.';
      this.renderRoot.querySelector<HTMLElement>('sl-input')?.focus();
      return;
    }
    const { id } = this.row;
    this.busy = true;
    this.message = '';
    try {
      await answerServerRequest(evidence.request_id, { reason });
      this.done = true;
      this.dispatchEvent(
        new CustomEvent<InboxDecidedDetail>('inbox-decided', {
          detail: {
            id,
            approved: false,
            text: `${evidence.requested} declined`,
            href: `/console/inbox?item=${encodeURIComponent(id)}`,
          },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      this.message = (error as Error).message;
    } finally {
      this.busy = false;
    }
  }

  private async open(): Promise<void> {
    this.declining = true;
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('sl-input')?.focus();
  }

  private async close(): Promise<void> {
    this.declining = false;
    this.message = '';
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('[data-decline]')?.focus();
  }

  render(): unknown {
    const evidence = this.row?.evidence as unknown as Evidence | undefined;
    if (!evidence) return nothing;
    if (this.done) return html`<p role="status">Declined.</p>`;
    if (this.row?.state === 'decided' || !this.row?.eligible)
      return evidence.state === 'connected'
        ? html`<p>An admin connected ${evidence.requested}.</p>
            ${evidence.server_id ? html`<a href=${`/console/tools?server=${encodeURIComponent(evidence.server_id)}`}>Open ${evidence.requested}</a>` : nothing}`
        : html`<p>An admin declined: ${evidence.decision_reason}</p>
            <a href="/console/tools">Tools</a>`;
    return html`<dl>
        ${(evidence.reasons ?? []).map(
          (item) =>
            html`<div class="fact">
              <dt>${item.person}</dt>
              <dd>${item.reason}</dd>
            </div>`
        )}
        ${
          evidence.url
            ? html`<div class="fact">
                <dt>Address</dt>
                <dd>${evidence.url}</dd>
              </div>`
            : nothing
        }
      </dl>
      <div class="actions">
        ${
          this.declining
            ? html`<sl-input
                  size="small"
                  name="reason"
                  label="Why not?"
                  help-text=${`${evidence.person} will read this.`}
                  maxlength="300"
                  .value=${this.reason}
                  @sl-input=${(e: Event) => (this.reason = (e.target as HTMLInputElement).value)}
                  @keydown=${(e: KeyboardEvent) => {
                    e.stopPropagation();
                    if (e.key === 'Enter' && !e.isComposing)
                      void this.decline(evidence);
                    else if (e.key === 'Escape') void this.close();
                  }}
                ></sl-input>
                <sl-button
                  size="small"
                  data-send
                  ?loading=${this.busy}
                  @click=${() => this.decline(evidence)}
                  >Decline the request</sl-button
                >
                <sl-button
                  size="small"
                  ?disabled=${this.busy}
                  @click=${() => this.close()}
                  >Back</sl-button
                >`
            : html`<sl-button
                  size="small"
                  variant="primary"
                  href=${`/console/tools?dialog=connect&server_request=${encodeURIComponent(evidence.request_id)}`}
                  >Connect</sl-button
                >
                <sl-button
                  size="small"
                  data-decline
                  @click=${() => void this.open()}
                  >Decline</sl-button
                >`
        }
      </div>
      ${this.message ? html`<p role="alert">${this.message}</p>` : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-server-request': InboxServerRequest;
  }
}
