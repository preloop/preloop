import { visibleLine } from '../utils/visible-text';
import './approval-request-content';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  evaluatePolicy,
  type AccessRule,
  type PolicyEvaluationResult,
  type RecentToolCall,
} from '../api';
import { visibleApprovalArguments } from '../utils/approval-identity';
import { shortValue } from '../utils/rule-page-draft';
import { transitionRules } from '../utils/rule-motion';
import { ruleActionLabel } from '../utils/rule-actions';

export type PreviewDraft = Pick<
  AccessRule,
  'action' | 'condition_expression' | 'is_enabled'
> & { condition_type: AccessRule['condition_type'] | 'auto' };
type Replay = { call: RecentToolCall; result: PolicyEvaluationResult };

const outcomes: Record<string, string> = {
  allow: 'Allowed',
  require_approval: 'Held',
  deny: 'Denied',
};

function callLabel(args: Record<string, unknown>): string {
  const values = Object.entries(visibleApprovalArguments(args)).filter(
    ([, v]) => v !== null && typeof v !== 'object'
  );
  return shortValue(
    values
      .slice(0, 2)
      .map(
        ([k, v]) =>
          visibleLine(k) + ' ' + shortValue(visibleLine(String(v)), 24)
      )
      .join(' · ') || 'Recorded call',
    60
  );
}

@customElement('rule-call-preview')
export class RuleCallPreview extends LitElement {
  @property() toolName = '';
  @property() server = '';
  @property() ruleId = '';
  @property() configId = '';
  @property() beforeId = '';
  @property() source = '';
  @property({ attribute: false }) draft: PreviewDraft | null = null;
  @property({ attribute: false }) calls: RecentToolCall[] = [];
  @property({ attribute: false }) rules: AccessRule[] = [];
  @property() unavailable = '';
  @state() private rows: Replay[] = [];
  @state() private busy = false;
  @state() private error = '';
  private generation = 0;
  private timer?: number;
  private fingerprint = '';

  static styles = css`
    :host {
      display: block;
      min-width: 0;
    }
    h3 {
      margin: 0;
      font: 600 16px/1.35 var(--sl-font-sans);
    }
    p,
    small {
      font-size: 13px;
      color: var(--console-meta-color);
      line-height: 1.55;
    }
    [aria-busy='true'] {
      opacity: 0.55;
    }
    .totals {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      margin: 16px 0 12px;
    }
    .total {
      display: flex;
      align-items: baseline;
      gap: 6px;
      color: var(--console-meta-color);
      font-size: 13px;
    }
    .total strong {
      font-size: 23px;
      line-height: 1;
      font-weight: 550;
      font-variant-numeric: tabular-nums;
      color: var(--console-body-color);
    }
    .dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      display: inline-block;
      flex: none;
    }
    .allow {
      background: var(--sl-color-success-600);
    }
    .deny {
      background: var(--sl-color-danger-600);
    }
    .require_approval {
      background: var(--sl-color-warning-600);
    }
    .calls {
      max-height: 234px;
      overflow: auto;
      scrollbar-width: thin;
    }
    details {
      border-top: 1px solid var(--console-hairline);
    }
    summary {
      cursor: pointer;
      display: flex;
      align-items: center;
      gap: 8px;
      min-height: 35px;
      font-size: 13px;
    }
    summary::before {
      content: '›';
      color: var(--console-meta-color);
    }
    details[open] summary::before {
      transform: rotate(90deg);
    }
    .subject {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      flex: 1;
    }
    .outcome {
      font-size: 12px;
      display: inline-flex;
      align-items: center;
      gap: 5px;
    }
    pre {
      font-size: 12px;
      line-height: 1.4;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      max-height: 170px;
      overflow: auto;
    }
    a,
    button {
      color: var(--sl-color-primary-600);
    }
    button {
      background: none;
      border: 0;
      padding: 6px 0;
      text-decoration: underline;
      cursor: pointer;
    }
    :focus-visible {
      outline: 2px solid var(--sl-color-primary-600);
      outline-offset: -2px;
    }
    .base {
      margin: 2px 0 0;
    }
    .note {
      margin: 6px 0 0;
    }
    .winner {
      margin: 3px 0 8px;
    }
    @media (max-width: 480px) {
      [aria-busy='true'] {
        opacity: 0.55;
      }
      .totals {
        gap: 4px;
      }
      .total {
        gap: 4px;
      }
      .total strong {
        font-size: 21px;
      }
    }
  `;

  protected updated(): void {
    const key = JSON.stringify([
      this.toolName,
      this.server,
      this.configId,
      this.ruleId,
      this.beforeId,
      this.source,
      this.draft,
      this.calls,
      this.unavailable,
    ]);
    if (key === this.fingerprint) return;
    this.fingerprint = key;
    this.schedule();
  }
  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.generation++;
    window.clearTimeout(this.timer);
    this.fingerprint = '';
  }
  private schedule(): void {
    const version = ++this.generation;
    window.clearTimeout(this.timer);
    this.error = '';
    this.busy = !!this.draft && !!this.calls.length && !this.unavailable;
    if (!this.busy) this.rows = [];
    if (this.busy)
      this.timer = window.setTimeout(() => void this.replay(version), 240);
  }
  private async replay(version: number): Promise<void> {
    const request = {
      name: this.toolName,
      server: this.server,
      draft_rule: this.draft,
      draft_with_stored_rules: true,
      context: { tool_source: this.source },
      ...(this.beforeId ? { draft_before_rule_id: this.beforeId } : {}),
      ...(this.configId ? { tool_configuration_id: this.configId } : {}),
      ...(this.ruleId ? { draft_rule_id: this.ruleId } : {}),
    };
    try {
      const rows: Replay[] = [];
      const calls = this.calls;
      // Stop scheduling samples when the draft changes or the panel closes.
      for (let i = 0; i < calls.length; i += 2) {
        if (version !== this.generation) return;
        const batch = await Promise.all(
          calls.slice(i, i + 2).map(async (call) => ({
            call,
            result: await evaluatePolicy({ ...request, args: call.arguments }),
          }))
        );
        rows.push(...batch);
      }
      if (version !== this.generation) return;
      await transitionRules({ results: this }, async () => {
        if (version === this.generation) {
          this.rows = rows;
          this.busy = false;
          await this.updateComplete;
        }
        return { results: this };
      });
    } catch (error) {
      if (version === this.generation)
        this.error =
          error instanceof Error ? error.message : 'Preview unavailable.';
    } finally {
      if (version === this.generation) this.busy = false;
    }
  }
  private winner(result: PolicyEvaluationResult): string {
    if (result.matched_rule?.startsWith('draft-'))
      return 'This rule decided the call.';
    const rule = this.rules.find((r) => r.id === result.matched_rule);
    if (rule)
      return (
        (rule.description || ruleActionLabel(rule.action)) +
        ' decided the call.'
      );
    return result.description || 'The tool’s fallback decided the call.';
  }
  render() {
    const matches = this.rows.filter(
      ({ result }) => result.matched_rule === 'draft-1'
    ).length;
    return html`<h3>Effect on recent calls</h3>
      <p class="base" role="status">
        ${this.busy ? 'Checking recent calls…' : this.rows.length && !this.error ? 'This rule decided ' + matches + ' of ' + this.rows.length + ' calls in the proposed order.' : ''}
      </p>
      ${
        this.unavailable
          ? html`<p>${this.unavailable}</p>`
          : this.error
            ? html`<p role="alert">
                ${this.error} <button @click=${this.schedule}>Retry</button>
              </p>`
            : !this.draft
              ? html`<p>Complete the condition to check recent calls.</p>`
              : !this.calls.length
                ? html`<p>No recent calls with retained arguments.</p>`
                : !this.rows.length
                  ? html`<div
                      style=${'min-height:' + (54 + Math.min(this.calls.length, 6) * 36) + 'px'}
                    ></div>`
                  : html` <div class="totals" aria-busy=${this.busy}>
                        ${Object.entries(outcomes).map(([key, label]) => html`<span class="total"><i class="dot ${key}"></i><strong>${this.rows.filter((r) => r.result.decision === key).length}</strong> ${label.toLowerCase()}</span>`)}
                      </div>
                      <div class="calls" aria-busy=${this.busy}>
                        ${this.rows.map(
                          ({ call, result }) =>
                            html`<details>
                              <summary>
                                <span class="subject"
                                  >${call.event_id === 'approval' ? 'Approval call' : callLabel(call.arguments)}</span
                                >
                                ${result.matched_rule === 'draft-1' ? html`<small>This rule</small>` : nothing}
                                <span class="outcome"
                                  ><i class="dot ${result.decision}"></i
                                  >${outcomes[result.decision] || ruleActionLabel(result.decision)}</span
                                >
                              </summary>
                              <p class="winner">
                                ${this.winner(result)}
                                ${call.event_id && call.event_id !== 'approval' ? html`<a href=${'/console/audit?event=' + encodeURIComponent(call.event_id)} target="_blank" rel="noopener">Open call in audit ↗</a>` : nothing}
                              </p>
                              ${result.checked_rules.some((r) => r.error) ? html`<p>Condition evaluation error. ${result.checked_rules.find((r) => r.error)?.error}</p>` : nothing}
                              <approval-request-content
                                outline
                                .args=${call.arguments}
                                .inspection=${call.inspection}
                              ></approval-request-content>
                            </details>`
                        )}
                      </div>`
      }
      <slot></slot>`;
  }
}
