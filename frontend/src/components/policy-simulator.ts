import { LitElement, html } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  evaluatePolicy,
  type PolicyEvaluationResult,
  type ModelIORule,
  type RecentToolCall,
} from '../api';
import { readSensitiveData } from '../utils/sensitive-data-policy';
import { ruleActionLabel } from '../utils/rule-actions';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';

/**
 * A short name for a recent call: the value of the argument the rule tests
 * first, then other short text values.
 */
export function recentCallLabel(call: RecentToolCall, focusField = ''): string {
  const read = (path: string): unknown =>
    path
      .split('.')
      .reduce<any>(
        (node, key) =>
          node && typeof node === 'object' ? node[key] : undefined,
        call.arguments
      );
  const short = (v: unknown): v is string | number =>
    (typeof v === 'string' || typeof v === 'number') &&
    String(v).length > 0 &&
    String(v).length <= 40;
  const words: string[] = [];
  const focused = focusField ? read(focusField) : undefined;
  if (short(focused) || typeof focused === 'boolean')
    words.push(String(focused));
  for (const value of Object.values(call.arguments)) {
    if (words.length >= 2) break;
    if (short(value) && !words.includes(String(value)))
      words.push(String(value));
  }
  return words.length ? words.join(', ') : 'call';
}

/** Draft testing shared by the rule page and YAML editor. */
@customElement('policy-simulator')
export class PolicySimulator extends LitElement {
  @property({ attribute: false }) draftModel?: ModelIORule;
  @property({ attribute: false }) policyYaml = '';
  @property() toolName = '';
  @property() server = 'builtin';
  @property({ attribute: false }) sampleContext: Record<string, unknown> = {};
  @property() draftYaml: string | undefined;
  @property({ attribute: false }) draftRule:
    Record<string, unknown> | undefined;
  /** The stored rule the draft edits, so the test puts it in that place. */
  @property({ attribute: false }) draftRuleId: string | undefined;
  @property({ attribute: false }) toolSchema: Record<string, any> | null = null;
  /** Recent real calls of the tool, offered as examples to test against. */
  @property({ attribute: false }) recentCalls: RecentToolCall[] = [];
  /** The argument the draft rule tests, named first in recent-call labels. */
  @property() focusField = '';
  @state() private _args = '{}';
  @state() private _modelText = '';
  @state() private _grant = '';
  @state() private _busy = false;
  @state() private _result: PolicyEvaluationResult | null = null;
  @state() private _error = '';
  private _policySnapshot = '';

  createRenderRoot() {
    return this;
  }

  protected willUpdate(changed: Map<string, unknown>) {
    if (changed.has('toolSchema') && this.toolSchema) {
      const defaults: Record<string, unknown> = {
        string: '',
        number: 0,
        integer: 0,
        boolean: false,
        array: [],
        object: {},
      };
      this._args = JSON.stringify(
        Object.fromEntries(
          Object.entries(this.toolSchema.properties || {}).map(
            ([key, field]: [string, any]) => [
              key,
              field.example ??
                field.default ??
                field.enum?.[0] ??
                defaults[field.type] ??
                null,
            ]
          )
        ),
        null,
        2
      );
    }
    if (
      [
        'draftRule',
        'draftRuleId',
        'sampleContext',
        'draftYaml',
        'toolName',
        'server',
        'draftModel',
        'policyYaml',
        '_modelText',
        '_args',
        '_grant',
      ].some((key) => changed.has(key))
    ) {
      const snapshot = JSON.stringify([
        this.draftRuleId,
        this.sampleContext,
        this.draftModel,
        this._modelText,
        this._args,
        this._grant,
        this.draftRule,
        this.draftYaml,
        this.toolName,
        this.server,
      ]);
      if (snapshot !== this._policySnapshot || changed.has('policyYaml')) {
        this._result = null;
        this._error = '';
      }
      this._policySnapshot = snapshot;
    }
  }

  // The evaluation endpoint has no classifier runtime. A timeout fallback
  // would look like a real decision on the sample.
  private get _usesClassifier() {
    return (
      this.draftModel?.detectors?.classifier ||
      this.draftModel?.conditions.some((c) =>
        /\bclassifier\s*\./.test(c.expression)
      )
    );
  }

  private async _simulate() {
    if (this._busy) return;
    await this.updateComplete;
    if (this._busy || this._usesClassifier) return;
    const snapshot = this._policySnapshot;
    this._busy = true;
    this._error = '';
    this._result = null;
    try {
      if (this.draftModel) {
        const sensitive = readSensitiveData(this.policyYaml) as
          { detectors?: unknown } | undefined;
        const result = await evaluatePolicy({
          // This endpoint requires a tool name even for model-only samples.
          name: 'sample',
          model_target: this.draftModel.target,
          model_text: this._modelText,
          draft_yaml: JSON.stringify({
            version: '1.0',
            metadata: { name: 'Model rule sample' },
            model_io: [this.draftModel],
            ...(sensitive?.detectors
              ? { sensitive_data: { detectors: sensitive.detectors } }
              : {}),
          }),
        });
        if (snapshot === this._policySnapshot) this._result = result;
        return;
      }
      const args = JSON.parse(this._args);
      if (!args || typeof args !== 'object' || Array.isArray(args))
        throw new Error('Sample arguments must be a JSON object.');
      const grant = this._grant.trim() ? JSON.parse(this._grant) : undefined;
      if (
        grant !== undefined &&
        (!grant || typeof grant !== 'object' || Array.isArray(grant))
      )
        throw new Error('Synthetic grant must be a JSON object.');
      const result = await evaluatePolicy({
        name: this.toolName,
        server: this.server,
        args,
        ...(grant !== undefined ? { grant } : {}),
        ...(this.draftYaml !== undefined
          ? { draft_yaml: this.draftYaml }
          : {
              ...this.sampleContext,
              draft_rule: this.draftRule,
              // Test it among the tool's live rules: an earlier rule can
              // decide the call before this one is reached (governance-1).
              draft_with_stored_rules: true,
              ...(this.draftRuleId ? { draft_rule_id: this.draftRuleId } : {}),
            }),
        ...(this._modelText ? { model_text: this._modelText } : {}),
      });
      if (snapshot === this._policySnapshot) this._result = result;
    } catch (err) {
      if (snapshot !== this._policySnapshot) return;
      this._error =
        err instanceof Error ? err.message : 'Failed to simulate policy';
    } finally {
      this._busy = false;
    }
  }

  /**
   * A rule as a reader knows it: the draft is "this rule", a stored rule is
   * its place in the evaluation order, never an internal id.
   */
  private _ruleName(id: string): string {
    if (id.startsWith('draft-')) {
      return this.draftYaml !== undefined
        ? `draft rule ${id.slice(6)}`
        : 'this rule';
    }
    const index = (this._result?.checked_rules || []).findIndex(
      (rule) => rule.id === id
    );
    return index >= 0 ? `rule ${index + 1}` : 'another rule';
  }

  render() {
    if (this._usesClassifier)
      return html`<p class="model-io-hint">
        Samples are unavailable for classifier rules. The simulator cannot run a
        classifier.
      </p>`;
    if (this.draftModel)
      return html`<section aria-label="Test this model rule">
        <p class="model-io-hint">
          Use synthetic text. Preloop evaluates this draft with its detectors
          without applying it or creating an approval. Other rules are excluded.
        </p>
        <sl-textarea
          label=${this.draftModel.target === 'model.request' ? 'Sample prompt' : 'Sample response'}
          .value=${this._modelText}
          @sl-input=${(e: Event) => {
            this._modelText = (e.target as HTMLTextAreaElement).value;
          }}
        ></sl-textarea>
        <sl-button
          ?loading=${this._busy}
          ?disabled=${this._busy || !this._modelText.trim()}
          @click=${this._simulate}
          >Simulate</sl-button
        >
        <div role="status">
          ${this._error || (this._result ? (this._result.model_decision ? `Model decision · ${ruleActionLabel(this._result.model_decision)}` : 'No model decision returned.') : '')}
        </div>
      </section>`;
    return html`<section
      aria-label=${this.draftYaml !== undefined ? 'Simulate draft policy' : 'Test this rule'}
    >
      <h4>
        ${this.draftYaml !== undefined ? 'Simulate draft policy' : 'Test this rule'}
      </h4>
      ${
        this.draftYaml !== undefined
          ? html` <sl-input
                label="Tool name"
                .value=${this.toolName}
                @sl-input=${(e: any) => {
                  this.toolName = e.target.value;
                }}
              ></sl-input>
              <sl-input
                label="Tool server or source"
                .value=${this.server}
                @sl-input=${(e: any) => {
                  this.server = e.target.value;
                }}
              ></sl-input>
              <sl-textarea
                label="Model request text (optional)"
                .value=${this._modelText}
                @sl-input=${(e: any) => {
                  this._modelText = e.target.value;
                }}
              ></sl-textarea>`
          : ''
      }
      ${
        this.recentCalls.length
          ? html`<div class="suggestions" data-testid="recent-calls">
              <span class="hint">Try a recent call:</span>
              ${this.recentCalls.map(
                (call) =>
                  html`<button
                    type="button"
                    class="suggestion"
                    @click=${() => {
                      this._args = JSON.stringify(call.arguments, null, 2);
                      this._result = null;
                    }}
                  >
                    ${recentCallLabel(call, this.focusField)}
                  </button>`
              )}
            </div>`
          : ''
      }
      <sl-textarea
        label="Example call (arguments as JSON)"
        .value=${this._args}
        @sl-input=${(e: any) => {
          this._args = e.target.value;
        }}
      ></sl-textarea>
      <details class="more-options">
        <summary>More options</summary>
        <sl-textarea
          label="Synthetic grant JSON (optional)"
          help-text='For grant rules, try {"active":true,"scope":["read"]}. Use synthetic values; introspection is never called.'
          .value=${this._grant}
          @sl-input=${(e: any) => {
            this._grant = e.target.value;
          }}
        ></sl-textarea>
        <p>
          For path rules, also try /etc/../etc and //etc. Conditions use the
          arguments as supplied; paths are not normalized.
        </p>
      </details>
      <sl-button
        ?loading=${this._busy}
        ?disabled=${!this.toolName || this._busy}
        @click=${this._simulate}
        >Simulate</sl-button
      >
      <div role="status" aria-live="polite">
        ${this._error || (this._result ? html`→ ${ruleActionLabel(this._result.decision)}${this._result.matched_rule ? ` (${this._ruleName(this._result.matched_rule)})` : ''}` : '')}
      </div>
      ${
        this._result
          ? html`${this._result.description ? html`<p>${this._result.description}</p>` : ''}
              <ol>
                ${this._result.checked_rules.map((rule) => html`<li>${this._ruleName(rule.id)}: ${rule.error ? `Error: ${rule.error}` : rule.matched ? 'Matched' : 'No match'}</li>`)}
              </ol>
              ${this._result.also_matched_rule_ids.length ? html`<p>Also matched: ${this._result.also_matched_rule_ids.map((id) => this._ruleName(id)).join(', ')}</p>` : ''}`
          : ''
      }
    </section>`;
  }
}
