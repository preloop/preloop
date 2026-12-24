import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import './inbox-server-request';
import type { InboxRow } from '../console-inbox-item';
import consoleStyles from '../styles/console-styles.css?inline';

/** An access request from People, as the routed read will project it. */
export interface AccessEvidence {
  request_id: string;
  proposal?: boolean;
  person: string;
  role?: string | null;
  tool_set?: string | null;
  requested?: string | null;
  reason?: string | null;
  agent_access?: boolean;
  refused_case_id?: string | null;
  preview_revision?: string | null;
}

/**
 * Facts for one access request, then Give access through the shared grant
 * dialog or Deny.
 *
 * The grant itself, its What this allows preview and the preview revision
 * check belong to the People slice. This element names the change and hands
 * off with the request id; it never writes a grant on its own.
 */
@customElement('inbox-access')
export class InboxAccess extends LitElement {
  @property({ attribute: false }) row?: InboxRow;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      /* The one decision action reads as a tint, like the mock, not a paint. */
      sl-button[variant='success']::part(base) {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 16%,
          transparent
        );
        border-color: transparent;
        color: var(--sl-color-success-800);
      }
      sl-button[variant='success']::part(base):hover {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 24%,
          transparent
        );
      }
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
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-small);
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        align-items: center;
      }
      a {
        color: var(--console-link-color);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
          min-width: 44px;
        }
      }
    `,
  ];

  focusDecision(options?: FocusOptions): boolean {
    const target =
      this.renderRoot
        .querySelector('inbox-server-request')
        ?.renderRoot.querySelector<HTMLElement>('sl-button') ??
      this.renderRoot.querySelector<HTMLElement>('sl-button');
    target?.focus(options);
    return Boolean(target);
  }

  private give(evidence: AccessEvidence, approved: boolean): void {
    // The People slice listens and opens the shared grant dialog, which
    // shows What this allows and rechecks the preview revision.
    this.dispatchEvent(
      new CustomEvent('inbox-access-decide', {
        detail: { requestId: evidence.request_id, approved, row: this.row },
        bubbles: true,
        composed: true,
      })
    );
  }

  render(): unknown {
    const evidence = this.row?.evidence as unknown as
      AccessEvidence | undefined;
    if (!evidence) return nothing;
    if (this.row?.evidence.server_request)
      return html`<inbox-server-request
        .row=${this.row}
      ></inbox-server-request>`;
    if (evidence.proposal && evidence.refused_case_id) {
      const id = encodeURIComponent(evidence.refused_case_id);
      return html`<p>${evidence.reason}</p>
        <a href=${'/console/approvals/' + id}>Original case</a>
        ${this.row?.eligible ? html`<a href=${'/console/rules/edit?from_approval=' + id + '&proposal=' + encodeURIComponent(evidence.request_id)}>Review rule proposal</a>` : nothing}`;
    }
    if (this.row?.state === 'decided' || !this.row?.eligible)
      return html`<a
        href=${'/console/people/access?status=' + encodeURIComponent(evidence.request_id)}
        >Open my request</a
      >`;
    const tool = evidence.requested ?? 'more tools';
    return html`<dl>
        <div class="fact">
          <dt>Person</dt>
          <dd>
            ${evidence.person}${evidence.role ? ` · ${evidence.role}` : ''}${
              evidence.tool_set ? ` · ${evidence.tool_set}` : ''
            }
          </dd>
        </div>
        <div class="fact">
          <dt>Asks for</dt>
          <dd>${tool}</dd>
        </div>
        ${
          evidence.reason
            ? html`<div class="fact">
                <dt>Reason</dt>
                <dd>${evidence.reason}</dd>
              </div>`
            : nothing
        }
      </dl>
      <p>
        Review whether ${evidence.person} can use ${tool} under the shared
        rules.
      </p>
      <div class="actions">
        <sl-button
          size="small"
          variant="success"
          @click=${() => this.give(evidence, true)}
          >${evidence.agent_access ? 'Review access' : 'Give access'}</sl-button
        >
        <sl-button size="small" @click=${() => this.give(evidence, false)}
          >Deny</sl-button
        >
        ${
          evidence.refused_case_id
            ? html`<a
                href=${`/console/approvals/${encodeURIComponent(evidence.refused_case_id)}`}
                >Open refused case</a
              >`
            : nothing
        }
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-access': InboxAccess;
  }
}
