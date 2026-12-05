import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';

import consoleStyles from '../styles/console-styles.css?inline';
import {
  precheckDecidingRule,
  precheckDecisionLabel,
  precheckDecisionVariant,
  precheckItemLabel,
  precheckReasonLabel,
  type PrecheckCheckResult,
  type PrecheckDocument,
  type PrecheckItem,
} from '../utils/flow-precheck';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import { isSafeSubjectUrl } from '../utils/execution-subject';

/**
 * A pre-check decision (#2541): the decision, why, the rule that decided,
 * and each check with its matched items.
 *
 * The flow form's "Evaluate now" and the execution page both show one, so
 * a dry run and the real run read the same. No boxes inside the card that
 * holds it (DESIGN.md depth limit): checks are separated by hairlines and
 * ranked by weight, and the items are a plain list of links.
 */
@customElement('flow-precheck-decision')
export class FlowPrecheckDecision extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        font-size: var(--console-text-body);
      }
      .head {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      .summary {
        margin: 0;
      }
      .rule,
      .meta-line {
        margin: var(--sl-spacing-2x-small) 0 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .checks {
        list-style: none;
        margin: var(--sl-spacing-small) 0 0;
        padding: 0;
      }
      .check {
        padding: var(--sl-spacing-small) 0;
        border-top: 1px solid var(--console-hairline);
      }
      .check-head {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: var(--sl-spacing-x-small);
      }
      .check-id {
        font-weight: 600;
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
      }
      .check-summary {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .items {
        margin: var(--sl-spacing-2x-small) 0 0;
        padding-left: var(--sl-spacing-large);
      }
      .items li {
        margin: 2px 0;
      }
      .items a {
        color: var(--console-link-color);
      }
      .reasons {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
    `,
  ];

  /** The decision document (`payload.precheck`, or the dry run's). */
  @property({ attribute: false })
  document: PrecheckDocument | null = null;

  /** The one-line summary, when the caller has it (dry run, skip row). */
  @property()
  summary = '';

  /** A dry run says "Would run"; a real run says "Ran". */
  @property({ type: Boolean, attribute: 'dry-run' })
  dryRun = false;

  private renderItem(item: PrecheckItem) {
    const label = precheckItemLabel(item);
    // Item URLs are tracker data (a commit status target_url is free text),
    // so only http(s) and same-origin paths become links.
    const href = item.url && isSafeSubjectUrl(item.url) ? item.url : null;
    const reasons = (item.reasons || []).map((reason) =>
      reason.replace(/_/g, ' ')
    );
    return html`<li data-precheck-item>
      ${
        href
          ? html`<a href=${href} target="_blank" rel="noopener noreferrer"
              >${label}</a
            >`
          : label
      }
      ${
        reasons.length
          ? html` <span class="reasons">${reasons.join(', ')}</span>`
          : nothing
      }
    </li>`;
  }

  private renderCheck(id: string, result: PrecheckCheckResult) {
    const items = result.items || [];
    const count = Number(result.count ?? items.length) || 0;
    return html`<li class="check" data-precheck-check=${id}>
      <div class="check-head">
        <span class="check-id">${id}</span>
        <sl-badge class="chip" pill variant="neutral"
          >${result.matched ? 'Matched' : 'No match'}</sl-badge
        >
        <span class="check-summary"
          >${result.summary || `${count} found`}${
            result.truncated ? ' (list truncated)' : ''
          }</span
        >
      </div>
      ${
        items.length
          ? html`<ul class="items">
              ${items.map((item) => this.renderItem(item))}
            </ul>`
          : nothing
      }
    </li>`;
  }

  render() {
    const document = this.document;
    if (!document) return nothing;
    const decision = document.decision || '';
    const reason = precheckReasonLabel(document.reason);
    const rule = precheckDecidingRule(document);
    const checks = Object.entries(document.checks || {});
    const evaluated = document.evaluated_at;
    return html`
      <div class="head">
        <sl-badge
          class="chip ${precheckDecisionVariant(decision) === 'danger' ? 'solid' : ''}"
          pill
          variant=${precheckDecisionVariant(decision)}
          data-precheck-decision=${decision}
          >${precheckDecisionLabel(decision, this.dryRun)}</sl-badge
        >
        ${reason ? html`<span class="meta">${reason}</span>` : nothing}
        ${document.forced ? html`<span class="meta">forced</span>` : nothing}
      </div>
      ${this.summary ? html`<p class="summary">${this.summary}</p>` : nothing}
      ${
        rule
          ? html`<p class="rule" data-precheck-rule>Decided by ${rule}</p>`
          : nothing
      }
      ${
        document.disabled
          ? html`<p class="meta-line">
              Pre-checks are switched off on this server, so every run starts
              without one.
            </p>`
          : nothing
      }
      ${
        evaluated
          ? html`<p class="meta-line" title=${formatLocalDateTime(evaluated)}>
              Evaluated ${formatRelativeTime(evaluated)}
            </p>`
          : nothing
      }
      ${
        checks.length
          ? html`<ul class="checks">
              ${checks.map(([id, result]) => this.renderCheck(id, result))}
            </ul>`
          : nothing
      }
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'flow-precheck-decision': FlowPrecheckDecision;
  }
}
