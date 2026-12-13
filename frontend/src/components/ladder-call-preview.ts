import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  evaluatePolicy,
  getRecentToolCalls,
  type PolicyEvaluationResult,
  type RecentToolCall,
} from '../api';
import { recentCallLabel } from './policy-simulator';
import { shownValue } from '../utils/ladder-rule';

interface Sample {
  label: string;
  args: Record<string, unknown>;
}
const outcomes: Record<string, string> = {
  allow: 'Allowed',
  require_approval: 'Held',
  deny: 'Denied',
};

@customElement('ladder-call-preview')
export class LadderCallPreview extends LitElement {
  @property() toolName = '';
  @property() server = 'builtin';
  @property() source = '';
  @property() unavailable = '';
  @property() rulesVersion = '';
  @property({ attribute: false }) query: Record<string, unknown> | null = null;
  @property({ attribute: false }) order: string[] = [];
  @property({ attribute: false }) approvalCall: Record<string, unknown> | null =
    null;
  @state() private calls: RecentToolCall[] = [];
  @state() private results: (PolicyEvaluationResult | string)[] = [];
  @state() private selected = 0;
  @state() private pasteOpen = false;
  @state() private pasted: Record<string, unknown> | null = null;
  @state() private input = '';
  @state() private error = '';
  @state() private loading = false;
  @state() private historyError = false;
  private generation = 0;
  private scope = '';
  private signature = '';
  private timer?: number;

  static styles = css`
    :host {
      display: block;
      border-top: 1px solid var(--sl-color-neutral-200);
      padding-top: 12px;
      font-size: 13px;
    }
    .call-heading,
    header,
    .calls,
    .outcome,
    .paste {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    header {
      justify-content: space-between;
      margin-bottom: 8px;
    }
    h4 {
      font-size: 14px;
      margin: 0;
    }
    button,
    textarea {
      font: inherit;
      color: inherit;
    }
    button {
      cursor: pointer;
      background: var(--sl-color-neutral-0);
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 4px;
      padding: 5px 9px;
    }
    button[aria-pressed='true'] {
      border-color: var(--sl-color-primary-500);
      background: var(--sl-color-primary-50);
    }
    button:focus-visible,
    summary:focus-visible,
    textarea:focus-visible {
      outline: 2px solid var(--sl-color-primary-500);
      outline-offset: 2px;
    }
    header button {
      background: none;
      border: 0;
      color: var(--console-link-color, var(--sl-color-primary-700));
    }
    .meta {
      font-size: 12px;
      color: var(--console-meta-color);
    }
    .calls button {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      min-height: 32px;
    }
    .allow {
      color: var(--sl-color-success-700);
    }
    .deny {
      color: var(--sl-color-danger-700);
    }
    .require_approval {
      color: var(--sl-color-warning-700);
    }
    .outcome {
      margin: 8px 0 0;
    }
    summary {
      cursor: pointer;
    }
    pre,
    textarea {
      box-sizing: border-box;
      max-width: 100%;
      width: 100%;
      max-height: 130px;
      overflow: auto;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      font-size: 12px;
    }
    pre {
      margin: 6px 0;
      background: var(--sl-color-neutral-0);
      padding: 8px;
    }
    .paste {
      margin: 8px 0;
    }
    .paste textarea {
      padding: 8px;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 4px;
      background: var(--sl-color-neutral-0);
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
    }
  `;

  private get samples(): Sample[] {
    const calls = this.calls.filter(
      (call) =>
        !this.approvalCall ||
        JSON.stringify(call.arguments) !== JSON.stringify(this.approvalCall)
    );
    const samples = calls.map((call) => ({
      label: shownValue(recentCallLabel(call), 34),
      args: call.arguments,
    }));
    if (this.approvalCall)
      samples.unshift({ label: 'Approval call', args: this.approvalCall });
    if (this.pasted)
      samples.unshift({ label: 'Pasted call', args: this.pasted });
    return samples;
  }

  protected willUpdate(): void {
    const scope = JSON.stringify([
      this.toolName,
      this.server,
      this.source,
      this.unavailable,
    ]);
    if (scope !== this.scope) {
      this.scope = scope;
      this.calls = [];
      this.results = [];
      this.selected = 0;
      this.pasted = null;
      this.input = '';
      this.error = '';
      this.historyError = false;
      this.loading = !this.unavailable;
      if (!this.unavailable)
        void getRecentToolCalls(this.toolName)
          .then((calls) => {
            if (this.scope === scope) this.calls = calls;
          })
          .catch(() => {
            if (this.scope === scope) this.historyError = true;
          })
          .finally(() => {
            if (this.scope === scope) this.loading = false;
          });
    }
    const signature = JSON.stringify([
      scope,
      this.source,
      this.unavailable,
      this.rulesVersion,
      this.query,
      this.order,
      this.samples,
    ]);
    if (signature === this.signature) return;
    this.signature = signature;
    const generation = ++this.generation;
    window.clearTimeout(this.timer);
    this.results = [];
    this.highlight(null);
    const query = this.query;
    if (this.unavailable || !query || !this.samples.length) return;
    this.timer = window.setTimeout(async () => {
      const results = await Promise.all(
        this.samples.map(async (sample) => {
          try {
            return await evaluatePolicy({
              name: this.toolName,
              server: this.server,
              context: { tool_source: this.source },
              args: sample.args,
              ...query,
            });
          } catch (e) {
            return e instanceof Error
              ? e.message
              : 'Could not check this call.';
          }
        })
      );
      if (generation !== this.generation || !this.isConnected) return;
      this.results = results;
      this.choose(this.selected);
    }, 220);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.clearTimeout(this.timer);
    this.generation++;
    this.signature = '';
  }
  private highlight(id: string | null): void {
    this.dispatchEvent(
      new CustomEvent('ladder-match', {
        detail: id,
        bubbles: true,
        composed: true,
      })
    );
  }
  private choose(index: number): void {
    this.selected = index;
    const result = this.results[index];
    this.highlight(
      typeof result === 'object'
        ? result.matched_rule || (result.fallback_source ? 'fallback' : null)
        : null
    );
  }
  private outcome(result: PolicyEvaluationResult): string {
    return result.fallback_source === 'native'
      ? 'Native account default'
      : outcomes[result.decision] || result.decision;
  }
  private checkPaste(): void {
    try {
      const args: unknown = JSON.parse(this.input);
      if (!args || Array.isArray(args) || typeof args !== 'object')
        throw new Error();
      this.selected = 0;
      this.pasted = args as Record<string, unknown>;
      this.pasteOpen = false;
      this.error = '';
    } catch {
      this.error = 'Paste a JSON object containing the call arguments.';
    }
  }
  render() {
    if (this.unavailable)
      return html`<header><h4>Try it</h4></header>
        <span class="meta">${this.unavailable}</span>`;
    const samples = this.samples;
    const picked = samples[this.selected],
      result = this.results[this.selected];
    const winner =
      typeof result === 'object' && result.matched_rule
        ? this.order.indexOf(result.matched_rule) + 1
        : 0;
    return html`<header>
        <div class="call-heading">
          <h4>Try it</h4>
          ${this.calls.length ? html`<span class="meta">${this.calls.length} recent ${this.calls.length === 1 ? 'call' : 'calls'}</span>` : nothing}
        </div>
        <button
          type="button"
          aria-expanded=${this.pasteOpen}
          @click=${async () => {
            this.pasteOpen = !this.pasteOpen;
            this.error = '';
            await this.updateComplete;
            if (this.pasteOpen)
              this.renderRoot.querySelector('textarea')?.focus();
          }}
        >
          Paste a call
        </button>
      </header>
      ${this.pasteOpen ? html`<div class="paste"><textarea aria-label="Call arguments as JSON" rows="3" placeholder='{"amount": 5000}' .value=${this.input} @input=${(e: Event) => (this.input = (e.target as HTMLTextAreaElement).value)}></textarea><button @click=${this.checkPaste}>Check call</button></div>` : nothing}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <div class="calls" aria-label="Recorded and pasted calls">
        ${samples.map((sample, i) => {
          const r = this.results[i];
          return html`<button
            aria-pressed=${i === this.selected}
            @click=${() => this.choose(i)}
          >
            ${sample.label}${typeof r === 'object' ? html`<span class=${r.decision}>${this.outcome(r)}</span>` : nothing}
          </button>`;
        })}
      </div>
      ${!samples.length ? html`<span class="meta">${this.loading ? 'Loading recent calls…' : this.historyError ? 'Recent calls could not be loaded. Paste arguments to try this ladder.' : 'No recent calls. Paste arguments to try this ladder.'}</span>` : nothing}
      ${
        picked
          ? html`<div class="outcome" role="status">
                ${typeof result === 'string' ? result : result ? html`<strong class=${result.decision}>${this.outcome(result)}</strong> · ${winner ? 'Rung ' + winner : result.matched_rule ? 'Another policy matched' : result.fallback_source ? 'Otherwise' : result.description || 'Policy decision'}${result.checked_rules.some((r) => r.error) ? ' · Condition error' : ''}` : this.unavailable || (this.query ? 'Checking calls…' : 'Complete the rule to check these calls.')}
              </div>
              <details>
                <summary class="meta">Call arguments</summary>
                ${picked.label !== 'Approval call' && picked.label !== 'Pasted call' ? html`<p class="meta">Recent calls are grouped by tool name in this account. These arguments are checked against the open tool’s rules.</p>` : nothing}
                <pre>${JSON.stringify(picked.args, null, 2)}</pre>
              </details>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'ladder-call-preview': LadderCallPreview;
  }
}
