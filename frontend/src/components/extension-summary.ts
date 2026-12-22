/**
 * One extension in a review of many: what it is, where it runs, and what
 * nobody has checked. A block of its own, because the list draws its rows in
 * its own shadow root, where the dialog's styles do not reach.
 */
import { css, html, LitElement, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import { agentKindLabel } from '../utils/agent-kinds';
import { SOURCE_LABELS } from './extension-decision';
import {
  capability,
  decisionLabel,
  label,
  type Review,
} from './extension-evidence';
import './short-hash';

@customElement('extension-summary')
export class ExtensionSummary extends LitElement {
  @property({ attribute: false }) review!: Review;
  /** The hashes this decision covers. */
  @property({ attribute: false }) hashes: string[] = [];
  /** Where to read or decide this one alone. */
  @property() href = '';
  /** Why the shared decision leaves this one out. */
  @property() excluded = '';
  /** What the chosen decision does here, on the last look before saving. */
  @property() outcome = '';

  static styles = css`
    :host {
      display: block;
      padding-block: var(--sl-spacing-small);
      overflow-wrap: anywhere;
    }
    .name {
      font-weight: var(--sl-font-weight-semibold);
    }
    .kind,
    dl {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
    dl {
      display: grid;
      align-items: baseline;
      grid-template-columns: max-content minmax(0, 1fr);
      gap: var(--sl-spacing-3x-small) var(--sl-spacing-medium);
      margin: var(--sl-spacing-2x-small) 0 0;
    }
    dt,
    dd {
      margin: 0;
    }
    dd {
      color: var(--sl-color-neutral-900);
    }
    .open {
      color: var(--sl-color-warning-700);
    }
    a {
      color: var(--console-link-color);
    }
  `;

  /** What the evidence does not show. An empty list is itself a claim. */
  private get unverified(): string[] {
    const r = this.review;
    const files = this.hashes.map((hash) =>
      r.files.find((file) => file.content_hash === hash)
    );
    const withheld = files.reduce((n, f) => n + (f?.withheld_count ?? 0), 0);
    return [
      !this.hashes.length
        ? 'No readable content'
        : files.some((f) => !f || f.verification !== 'verified')
          ? 'Content text missing or not checked against its hash'
          : '',
      withheld
        ? `${withheld} withheld ${withheld === 1 ? 'file' : 'files'}`
        : '',
      r.sessions ? '' : 'No load reported in 90 days',
      r.runtime ? '' : 'Use on devices is not checked',
    ].filter(Boolean);
  }

  render(): unknown {
    const r = this.review;
    const machines = r.devices.length;
    return html`<div class="name">
        ${r.latest?.details?.name || r.extension_id}
      </div>
      ${r.latest?.details?.name && r.latest.details.name !== r.extension_id ? html`<div class="kind">${r.extension_id}</div>` : nothing}
      <div class="kind">
        ${label(r)}${r.versions.length ? ' ' + r.versions.join(', ') : ', version not reported'}
        · ${agentKindLabel(r.agent_kind)} · ${decisionLabel(r)}
      </div>
      <div>${capability(r)}</div>
      <dl>
        <dt>Source</dt>
        <dd>
          ${r.sources.map((s) => SOURCE_LABELS[s]).join(', ') || 'Not reported'}
          · ${r.scopes.join(', ') || 'scope unknown'}
        </dd>
        <dt>Devices</dt>
        <dd>
          ${machines} · ${r.installations}
          ${r.installations === 1 ? 'installation' : 'installations'}
        </dd>
        ${
          this.excluded
            ? html`<dt>Not included</dt>
                <dd class="open">
                  ${this.excluded} <a href=${this.href}>Review individually</a>
                </dd>`
            : html`<dt>Unverified</dt>
                <dd class=${this.unverified.length ? 'open' : ''}>
                  ${this.unverified.join('. ') || 'Nothing noted'}
                </dd>
                <dt>Content</dt>
                <dd>
                  ${this.hashes.map((hash) => html`<short-hash label="content hash" .value=${hash}></short-hash> `)}
                  <a href=${this.href}>Read its content</a>
                </dd>`
        }
        ${
          this.outcome
            ? html`<dt>After saving</dt>
                <dd>${this.outcome}</dd>`
            : nothing
        }
      </dl>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'extension-summary': ExtensionSummary;
  }
}
