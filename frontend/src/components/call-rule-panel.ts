import { LitElement, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  DuplicateAccessRuleError,
  evaluatePolicy,
  generatePolicy,
  getMcpServerCatalogEntry,
  getRecentToolCalls,
  saveSuggestedRules,
  suggestServerRules,
  type CodePreset,
  type PolicyEvaluationResult,
  type RecentToolCall,
  type RuleAction,
} from '../api';
import {
  argumentKey,
  comparison,
  everyCall,
  fromWords,
  inferProposals,
  leaves,
  operatorWords,
  preview,
  schemaExamples,
  type Arguments,
  type InputSchema,
  type Operator,
  type Proposal,
} from '../utils/call-rule-proposals';
import { hasOriginalArguments } from '../utils/approval-question';
import { formatLocalTime } from '../utils/date';
import { ruleActionMeta, ruleActionLabel } from '../utils/rule-actions';
import {
  conditionTypeFor,
  type RuleAmount,
  type RuleHint,
} from '../utils/rule-words';
import type { AccessRuleSummary } from './governance-rule-set-editor';
import type { ApprovalWorkflow } from './tool-card';
import type { RuleFormData } from './tool-rule-editor';
import './rule-side-panel';
import './approval-readiness';
import { callRuleStyles } from './call-rule-panel.styles';

const steps = ['Which calls?', 'What should happen?', 'Check'];
const actions: RuleAction[] = ['allow', 'require_approval', 'deny'];
const labels: Record<RuleAction, string> = {
  allow: 'Allow',
  require_approval: 'Ask',
  deny: 'Deny',
};
const outcomes: Record<string, string> = {
  allow: 'Allowed',
  require_approval: 'Held',
  deny: 'Denied',
};

const presetConditions: Record<string, string> = {
  'code.writes': 'Writes and unreadable code',
  'code.read_only': 'Reads',
  'code.requests.exists(r, r.method == "DELETE")': 'Deletes',
  true: 'Every call',
};

interface Call extends RecentToolCall {
  origin: 'Recorded' | 'Approval' | 'Schema example';
}
function inputValue(e: Event): string {
  return (e.target as HTMLInputElement).value;
}

@customElement('call-rule-panel')
export class CallRulePanel extends LitElement {
  @property() toolName = '';
  @property() serverName = '';
  @property() serverId = '';
  @property() configId = '';
  @property({ attribute: false }) toolSchema: InputSchema | null = null;
  @property({ attribute: false }) rules: AccessRuleSummary[] = [];
  @property({ attribute: false }) workflows: ApprovalWorkflow[] = [];
  @property({ type: Boolean }) freeFormCode = false;
  @property({ type: Boolean }) ambiguousHistory = false;
  @property({ attribute: false }) approvalCall: Arguments | null = null;
  @property({ type: Boolean }) focusWords = false;
  @property() initialWorkflow = '';
  @property() initialBefore = '';

  @state() private step = 0;
  @state() private furthest = 0;
  @state() private loading = true;
  @state() private historyError = '';
  @state() private recorded: RecentToolCall[] = [];
  @state() private selected = new Set<number>();
  @state() private expanded = new Set<number>();
  @state() private choices: Proposal[] = [];
  @state() private choice: Proposal | null = null;
  @state() private action: RuleAction = 'require_approval';
  @state() private workflowId = '';
  @state() private beforeId = '';
  @state() private words = '';
  @state() private drafting = false;
  private draftRequest?: AbortController;
  @state() private entryError = '';
  @state() private error: string | DuplicateAccessRuleError = '';
  @state() private manualPath = '';
  @state() private manualOperator: Operator = '==';
  @state() private manualValue = '';
  @state() private presets: CodePreset[] = [];
  @state() private preset: CodePreset | null = null;
  @state() private results: PolicyEvaluationResult[] | null = null;
  @state() private checking = false;
  @state() private checkError = '';
  @state() private saving = false;
  private generation = 0;
  private checkGeneration = 0;
  private hints: RuleHint[] = [];
  private amounts: RuleAmount[] = [];

  static styles = callRuleStyles;

  protected updated(changed: PropertyValues): void {
    if (
      changed.has('toolName') ||
      changed.has('serverId') ||
      changed.has('approvalCall')
    )
      void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    ++this.generation;
    ++this.checkGeneration;
    this.draftRequest?.abort();
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    this.workflowId =
      this.initialWorkflow ||
      this.workflows.find((w) => w.is_default)?.id ||
      '';
    this.beforeId = this.initialBefore;
    this.historyError = this.ambiguousHistory
      ? 'Recent records identify calls by tool name. Multiple tools share this name.'
      : '';
    this.loading = true;
    try {
      const [calls, catalog, presets] = await Promise.all([
        this.ambiguousHistory
          ? []
          : getRecentToolCalls(this.toolName).catch((err: Error) => {
              if (generation === this.generation)
                this.historyError = err.message;
              return [];
            }),
        this.serverId
          ? getMcpServerCatalogEntry(this.serverId).catch(() => null)
          : null,
        this.freeFormCode && this.serverId
          ? suggestServerRules(this.serverId, {
              codeTool: this.toolName,
            }).catch(() => null)
          : null,
      ]);
      if (generation !== this.generation) return;
      this.recorded = calls.filter((c) => hasOriginalArguments(c.arguments));
      if (calls.length && !this.recorded.length)
        this.historyError =
          'Recent records do not contain the original arguments.';
      this.hints = (catalog?.hints || []).filter(
        (h) => h.tool === this.toolName
      );
      this.amounts = (catalog?.amounts || []).filter(
        (a) => a.tool === this.toolName
      );
      this.presets = presets?.code_presets || [];
      if (this.approvalCall) this.chooseCalls(new Set([0]));
      if (this.focusWords) {
        await this.updateComplete;
        this.renderRoot.querySelector<HTMLInputElement>('#words')?.focus();
      }
    } catch (error) {
      if (generation === this.generation)
        this.error =
          error instanceof Error
            ? error.message
            : 'Call history could not be loaded.';
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private get calls(): Call[] {
    const calls: Call[] = this.recorded.map((call) => ({
      ...call,
      origin: 'Recorded',
    }));
    if (this.approvalCall) {
      const key = argumentKey(this.approvalCall);
      const same = calls.findIndex((c) => argumentKey(c.arguments) === key);
      const original = same >= 0 ? calls.splice(same, 1)[0] : null;
      calls.unshift({
        ...original,
        arguments: this.approvalCall,
        origin: 'Approval',
      });
    }
    return calls.length
      ? calls
      : schemaExamples(this.toolSchema).map((args) => ({
          arguments: args,
          origin: 'Schema example',
        }));
  }
  private get sortedRules(): AccessRuleSummary[] {
    return [...this.rules].sort((a, b) => a.priority - b.priority);
  }
  private get workflow(): ApprovalWorkflow | undefined {
    return this.workflows.find((w) => w.id === this.workflowId);
  }
  private get needsWorkflow(): boolean {
    return this.preset
      ? this.preset.rules.some((r) => r.action === 'require_approval')
      : this.action === 'require_approval';
  }

  private get fields(): Map<string, ReturnType<typeof leaves>[number]> {
    const fields = new Map<string, ReturnType<typeof leaves>[number]>();
    for (const args of [
      ...schemaExamples(this.toolSchema),
      ...this.calls.map((c) => c.arguments),
    ]) {
      for (const field of leaves(args))
        fields.set(JSON.stringify(field.path), field);
    }
    return fields;
  }

  private chooseCalls(selected: Set<number>): void {
    this.selected = selected;
    this.preset = null;
    this.entryError = '';
    this.choices = inferProposals(
      this.calls.map((c) => c.arguments),
      selected
    );
    this.choice =
      this.choices.find((p) => p.matchedCalls === selected.size) || null;
    if (selected.size && !this.choice)
      this.entryError =
        'No short condition separates these calls. Choose a broader suggestion or build a condition.';
    this.invalidate();
  }

  private invalidate(): void {
    this.cancelDraft();
    this.error = '';
    this.results = null;
    this.checkError = '';
    ++this.checkGeneration;
    this.checking = false;
  }

  private setChoice(proposal: Proposal): void {
    this.preset = null;
    this.entryError = '';
    this.choice = proposal;
    this.invalidate();
  }

  private async describe(): Promise<void> {
    this.draftRequest?.abort();
    const request = new AbortController();
    this.draftRequest = request;
    this.entryError = '';
    let result = fromWords(
      this.words,
      this.toolName,
      [...this.fields.values()].map((f) => f.path.join('.')),
      this.hints,
      this.amounts,
      this.toolSchema
    );
    if (!result && this.serverName) {
      this.drafting = true;
      try {
        const draft = await generatePolicy({
          prompt: this.words,
          scopeMcpServerName: this.serverName,
          scopeToolName: this.toolName,
          signal: request.signal,
        });
        if (request.signal.aborted) return;
        const change = draft.changes?.find(
          (c) => c.tool === this.toolName && c.server === this.serverName
        );
        const added = change?.rules.filter((r) => r.new) || [];
        if (
          added.length === 1 &&
          actions.includes(added[0].action as RuleAction)
        ) {
          const rule = added[0];
          result = {
            action: rule.action as RuleAction,
            proposal:
              rule.expression && rule.expression !== 'true'
                ? {
                    expression: rule.expression,
                    words:
                      rule.condition_words?.replace(/^when /, '') ||
                      rule.summary,
                  }
                : everyCall,
          };
          const workflow = this.workflows.find(
            (w) => w.name === rule.approval_workflow
          );
          if (workflow) this.workflowId = workflow.id;
        }
        if (!result)
          this.entryError =
            draft.already?.join(' ') ||
            'No single new rule was proposed. Narrow the description or build a condition.';
      } catch (error) {
        if (request.signal.aborted) return;
        this.entryError =
          error instanceof Error
            ? error.message
            : 'Could not draft this description.';
      } finally {
        if (this.draftRequest === request) this.drafting = false;
      }
    }
    if (!result) {
      this.entryError ||=
        'Try an argument and a comparison, or build it by hand.';
      return;
    }
    this.choices = [
      result.proposal,
      ...this.choices.filter(
        (p) => p.expression !== result.proposal.expression
      ),
    ].slice(0, 4);
    this.setChoice(result.proposal);
    if (result.action) this.action = result.action;
  }

  private cancelDraft(): void {
    this.draftRequest?.abort();
    this.drafting = false;
  }

  private build(): void {
    const field = this.fields.get(this.manualPath);
    if (!field || this.manualValue === '') {
      this.entryError = 'Choose an argument and enter its value.';
      return;
    }
    let value: string | number | boolean = this.manualValue;
    if (typeof field.value === 'number') {
      value = Number(value);
      if (!Number.isFinite(value) || !this.manualValue.trim()) {
        this.entryError = 'Enter a number.';
        return;
      }
    } else if (typeof field.value === 'boolean') {
      if (!['true', 'false'].includes(value)) {
        this.entryError = 'Choose true or false.';
        return;
      }
      value = value === 'true';
    }
    const candidate = comparison(field.path, this.manualOperator, value);
    this.choices = [
      candidate,
      ...this.choices.filter((p) => p.expression !== candidate.expression),
    ].slice(0, 4);
    this.setChoice(candidate);
  }

  private get condition(): string {
    return (
      this.preset?.name || this.choice?.words || 'Choose which calls to match'
    );
  }
  private get decision(): string {
    if (this.preset) return this.preset.name;
    return this.action === 'require_approval'
      ? 'Ask ' + (this.workflow?.name || 'for approval')
      : labels[this.action];
  }
  private get sentence(): string {
    if (this.preset) {
      const title = this.preset.name;
      const routing = this.workflow
        ? ` ${this.workflow.name} handles approvals.`
        : '';
      return `For ${this.toolName}, ${title.charAt(0).toLowerCase()}${title.slice(1)}.${routing}`;
    }
    const verbs = {
      allow: 'run',
      require_approval: 'wait for approval',
      deny: 'be denied',
    };
    if (!this.choice)
      return `Choose which ${this.toolName} calls should ${verbs[this.action]}.`;
    const ask = `Ask ${this.workflow?.name || 'for approval'} before running`;
    if (!this.choice.expression) {
      const decision = this.needsWorkflow ? ask : labels[this.action];
      return `${decision} every ${this.toolName} call.`;
    }
    const effect = {
      allow: 'let the call run',
      require_approval: ask.charAt(0).toLowerCase() + ask.slice(1),
      deny: 'deny the call',
    };
    return `For ${this.toolName} calls matching “${this.choice.words}”, ${effect[this.action]}.`;
  }

  private async go(step: number): Promise<void> {
    this.step = step;
    this.furthest = Math.max(this.furthest, step);
    if (step === 2) void this.check();
    await this.updateComplete;
    this.renderRoot
      .querySelector<HTMLElement>('[data-active] .step-toggle')
      ?.focus();
  }

  private get formData(): RuleFormData {
    const before = this.rules.find((r) => r.id === this.beforeId);
    return {
      action: this.action,
      condition_expression: this.choice?.expression || null,
      condition_type: conditionTypeFor(this.choice?.expression || ''),
      is_enabled: true,
      approval_workflow_id: this.needsWorkflow ? this.workflowId || null : null,
      description: this.choice?.expression ? this.choice.words : null,
      ...(before
        ? {
            before_approval_rule_id: before.id,
            before_rule_action: before.action as RuleAction,
          }
        : {}),
    };
  }

  private async check(): Promise<void> {
    const version = ++this.checkGeneration;
    this.results = null;
    this.checkError = '';
    this.checking = true;
    this.error = '';
    const draft = this.formData;
    const presetRules = this.preset?.rules.map((r) => ({
      action: r.action,
      condition_expression: r.expression,
      condition_type: 'cel',
    }));
    try {
      const results = await Promise.all(
        this.calls.map((call) =>
          evaluatePolicy({
            name: this.toolName,
            server: this.serverName || 'builtin',
            args: call.arguments,
            draft_with_stored_rules: true,
            tool_configuration_id: this.configId || undefined,
            draft_before_rule_id: this.beforeId || undefined,
            draft_rule: presetRules?.[0] || draft,
            additional_draft_rules: presetRules?.slice(1),
            preview_fetch_inspection: this.preset?.rules.some(
              (r) => r.enable_fetch_inspection
            ),
          })
        )
      );
      if (version === this.checkGeneration) this.results = results;
    } catch (err) {
      if (version === this.checkGeneration)
        this.checkError =
          err instanceof Error ? err.message : 'Could not check the draft.';
    } finally {
      if (version === this.checkGeneration) this.checking = false;
    }
  }

  private async save(): Promise<void> {
    if (this.saving || !this.canContinue) return;
    this.saving = true;
    this.error = '';
    try {
      if (this.preset) {
        const results = await saveSuggestedRules(
          this.serverId,
          this.preset.rules,
          undefined,
          this.workflowId || undefined
        );
        this.dispatchEvent(
          new CustomEvent('code-rules-added', {
            detail: { results },
            bubbles: true,
            composed: true,
          })
        );
      } else {
        await new Promise<void>((resolve, reject) =>
          this.dispatchEvent(
            new CustomEvent('save-rule', {
              detail: { rule: null, formData: this.formData, resolve, reject },
              bubbles: true,
              composed: true,
            })
          )
        );
      }
      this.dismiss();
    } catch (err) {
      this.error =
        err instanceof DuplicateAccessRuleError
          ? err
          : err instanceof Error
            ? err.message
            : String(err || 'Could not save this rule.');
    } finally {
      this.saving = false;
    }
  }

  private dismiss(): void {
    this.dispatchEvent(
      new CustomEvent('close', { bubbles: true, composed: true })
    );
  }

  private get canContinue(): boolean {
    if (
      this.loading ||
      this.saving ||
      this.drafting ||
      !(this.choice || this.preset)
    )
      return false;
    if (this.step > 0 && this.needsWorkflow && !this.workflow) return false;
    return this.step !== 2 || !this.checking;
  }

  private callLabel(call: Call): string {
    const fields = leaves(call.arguments);
    const brief = fields.filter((f) => String(f.value).length <= 56);
    const compact = brief.length ? brief : fields;
    const currency = compact.find(
      (f) => f.path[f.path.length - 1] === 'currency'
    );
    const amount = compact.find((f) => f.path[f.path.length - 1] === 'amount');
    if (amount && currency)
      return 'amount ' + amount.value + ' ' + currency.value;
    const first = compact.slice(0, 2);
    return (
      first
        .map((f) => f.path.join('.') + ' ' + preview(f.value, 40))
        .join(' · ') || preview(call.arguments)
    );
  }

  private winningRule(result: PolicyEvaluationResult): string {
    if (result.checked_rules.some((rule) => rule.error))
      return 'Evaluation error';
    const id = result.matched_rule;
    if (id?.startsWith('draft-'))
      return this.preset ? 'This preset' : 'This rule';
    const rules = this.sortedRules;
    const position = rules.findIndex((rule) => rule.id === id);
    if (position >= 0) {
      const insertAt = rules.findIndex((rule) => rule.id === this.beforeId);
      const shift = insertAt >= 0 && position >= insertAt ? 1 : 0;
      return `Existing rule ${position + 1 + shift}`;
    }
    if (result.description?.includes('defaults.unknown_tools='))
      return 'Account default';
    return result.description || 'Default decision';
  }

  private callRow(call: Call, index: number, checking = false) {
    const selected = this.selected.has(index) || this.choice === everyCall;
    const result = checking ? this.results?.[index] : undefined;
    const origin = call.called_at
      ? `${call.origin} · ${formatLocalTime(call.called_at)}`
      : call.origin;
    const intent =
      this.selected.size || this.choice === everyCall
        ? selected
          ? 'Selected'
          : 'Unselected'
        : '';
    const source = result
      ? [intent, this.winningRule(result)].filter(Boolean).join(' · ')
      : origin;
    const title = this.callLabel(call);
    const info = html`<span class="call-text"
      ><span class="call-title">${title}</span
      ><span class="source" title=${source}>${source}</span></span
    >`;
    return html`<div class="call">
      <div class="row">
        ${
          checking
            ? html`<div class="pick">${info}</div>`
            : html`<label class="pick"
                ><input
                  type="checkbox"
                  aria-label=${'Select ' + title}
                  .checked=${selected}
                  @change=${() => {
                    const next = new Set(
                      this.choice === everyCall
                        ? this.calls.map((_, i) => i)
                        : this.selected
                    );
                    if (next.has(index)) next.delete(index);
                    else next.add(index);
                    this.chooseCalls(next);
                  }}
                />${info}</label
              >`
        }
        ${result ? html`<span class="outcome ${result.decision}"><sl-icon name=${ruleActionMeta(result.decision).icon}></sl-icon>${outcomes[result.decision] || ruleActionLabel(result.decision)}</span>` : nothing}
        <button
          class="icon-button"
          aria-label=${'Inspect arguments for call ' + (index + 1)}
          aria-expanded=${this.expanded.has(index)}
          @click=${() => {
            const next = new Set(this.expanded);
            if (next.has(index)) next.delete(index);
            else next.add(index);
            this.expanded = next;
          }}
        >
          <sl-icon
            name=${this.expanded.has(index) ? 'chevron-up' : 'chevron-down'}
          ></sl-icon>
        </button>
      </div>
      ${this.expanded.has(index) ? this.arguments(call) : nothing}
    </div>`;
  }

  private arguments(call: Call) {
    return html`<div class="arguments">
      ${leaves(call.arguments)
        .slice(0, 8)
        .map(
          ({ path, value }) =>
            html`<div class="argument">
              <code>${path.join('.')}</code> ${
                typeof value === 'string' && value.length > 80
                  ? html`<details>
                      <summary>
                        ${value.length.toLocaleString()} characters
                      </summary>
                      <pre tabindex="0">${value}</pre>
                    </details>`
                  : html`<span>${String(value)}</span>`
              }
            </div>`
        )}
      <details>
        <summary>Full JSON</summary>
        <pre tabindex="0">${JSON.stringify(call.arguments, null, 2)}</pre>
      </details>
    </div>`;
  }

  private builder() {
    const fields = this.fields;
    const field = fields.get(this.manualPath);
    return html`<details>
      <summary>Build it by hand</summary>
      <div class="builder">
        <label
          >Argument<select
            .value=${this.manualPath}
            @change=${(e: Event) => {
              this.manualPath = inputValue(e);
              this.manualOperator = '==';
              this.manualValue = '';
            }}
          >
            <option value="">Choose argument</option>
            ${[...fields].map(([key, f]) => html`<option value=${key} .selected=${key === this.manualPath}>${f.path.join('.')}</option>`)}
          </select></label
        >
        <label
          >Operator<select
            .value=${this.manualOperator}
            @change=${(e: Event) => (this.manualOperator = inputValue(e) as Operator)}
          >
            ${Object.entries(operatorWords)
              .filter(
                ([op]) =>
                  typeof field?.value === 'number' || ['==', '!='].includes(op)
              )
              .map(
                ([op, label]) =>
                  html`<option
                    value=${op}
                    .selected=${op === this.manualOperator}
                  >
                    ${label}
                  </option>`
              )}
          </select></label
        >
        <label
          >Value<input
            class="text-input"
            .value=${this.manualValue}
            @input=${(e: Event) => (this.manualValue = inputValue(e))}
        /></label>
      </div>
      <button class="quiet" @click=${this.build}>Use condition</button>
    </details>`;
  }

  private whichCalls() {
    const calls = this.calls;
    return html`<p class="muted">Select the calls this rule should catch.</p>
      <div class="bar">
        <h4>
          ${this.loading ? 'Calls' : calls[0]?.origin === 'Schema example' ? 'Schema examples' : 'Recent calls'}
          ${this.loading ? nothing : html`<span class="muted count">· ${calls.length}</span>`}
        </h4>
        <label class="all"
          ><input
            type="checkbox"
            .checked=${this.choice === everyCall}
            ?disabled=${this.loading}
            @change=${(e: Event) => {
              if ((e.target as HTMLInputElement).checked) {
                this.chooseCalls(new Set());
                this.setChoice(everyCall);
              } else this.chooseCalls(new Set());
            }}
          />Every call</label
        >
      </div>
      ${this.historyError ? html`<p class="notice">${this.historyError}</p>` : nothing}
      ${this.loading ? html`<p role="status">Loading calls…</p>` : calls.length ? html`<div class="calls">${calls.map((call, i) => this.callRow(call, i))}</div>` : html`<p class="muted">No recorded calls or schema examples are available.</p>`}
      ${
        this.presets.length
          ? html`<div class="proposals">
              <h4>Code inspection presets</h4>
              ${this.presets.map(
                (p) =>
                  html`<label class="choice"
                    ><input
                      type="radio"
                      name="proposal"
                      .checked=${this.preset === p}
                      @change=${() => {
                        this.choice = null;
                        this.preset = p;
                        this.selected = new Set();
                        this.beforeId = '';
                        this.invalidate();
                      }}
                    />${p.name}</label
                  >`
              )}
              ${this.preset ? html`<p class="muted">Unreadable code is treated as a write.${this.preset.rules.some((r) => r.enable_fetch_inspection) ? ' Saving enables JavaScript fetch inspection.' : ''}</p>` : nothing}
            </div>`
          : nothing
      }
      ${
        this.choices.length
          ? html`<div class="proposals">
              <h4>Suggested condition</h4>
              ${this.choices.map((p) => html`<label class="choice ${this.choice === p ? 'chosen' : ''}"><input type="radio" name="proposal" .checked=${this.choice === p} @change=${() => this.setChoice(p)} />${p.words}${p.matchedCalls !== undefined ? html`<small class="coverage">${p.matchedCalls}/${calls.length}</small>` : nothing}</label>`)}
            </div>`
          : nothing
      }
      <form
        class="words"
        @submit=${(e: Event) => {
          e.preventDefault();
          this.describe();
        }}
      >
        <label class="label" for="words">Or describe it</label>
        <div class="row">
          <input
            class="text-input"
            id="words"
            placeholder="Describe the calls to match"
            .value=${this.words}
            @input=${(e: Event) => {
              this.cancelDraft();
              this.words = inputValue(e);
              this.entryError = '';
            }}
          /><button
            class="quiet"
            ?disabled=${!this.words.trim() || this.drafting}
          >
            ${this.drafting ? 'Drafting…' : 'Draft'}
          </button>
        </div>
      </form>
      ${this.builder()}${this.entryError ? html`<p class="error" role="alert">${this.entryError}</p>` : nothing}`;
  }

  private whatHappens() {
    return html`${
      this.preset
        ? html`<p>${this.preset.name}.</p>`
        : html`<div role="radiogroup" aria-label="Decision" class="cards">
            ${actions.map(
              (a) =>
                html` <label class="card"
                  ><input
                    type="radio"
                    name="decision"
                    .checked=${this.action === a}
                    @change=${() => {
                      this.action = a;
                      this.invalidate();
                    }}
                  />
                  <sl-icon class=${a} name=${ruleActionMeta(a).icon}></sl-icon
                  ><strong>${labels[a]}</strong
                  ><small
                    >${{ allow: 'Let it run', require_approval: 'Wait for review', deny: 'Block the call' }[a]}</small
                  ></label
                >`
            )}
          </div>`
    }
    ${
      this.needsWorkflow
        ? html`<label class="workflow label"
              >Approval workflow<select
                .value=${this.workflowId}
                @change=${(e: Event) => {
                  this.workflowId = inputValue(e);
                  this.invalidate();
                }}
              >
                <option value="">Choose a workflow</option>
                ${this.workflows.map((w) => html`<option value=${w.id} .selected=${w.id === this.workflowId}>${w.name}</option>`)}
              </select></label
            >
            ${this.workflow ? html`<approval-readiness .workflowId=${this.workflowId} workflowPreview routingSummary></approval-readiness>` : nothing}
            ${!this.workflows.length ? html`<a href="/console/tools?tab=workflows" target="_blank" rel="noopener">Create an approval workflow</a>` : nothing}`
        : nothing
    }`;
  }

  private ruleName(rule: AccessRuleSummary): string {
    return (
      ruleActionLabel(rule.action) +
      ' · ' +
      preview(rule.description || rule.condition_expression || 'Every call', 80)
    );
  }

  private presetRulesInOrder() {
    return this.preset?.rules.map((rule) => {
      const match = this.rules.find(
        (existing) =>
          existing.is_enabled &&
          existing.action === rule.action &&
          (existing.condition_expression || 'true') === rule.expression
      );
      if (match) return nothing;
      return html`<li class="draft">
        ${ruleActionLabel(rule.action)} ·
        ${presetConditions[rule.expression || 'true'] || rule.expression}
      </li>`;
    });
  }

  private review() {
    const rules = this.sortedRules;
    const index = this.beforeId
      ? rules.findIndex((r) => r.id === this.beforeId)
      : rules.length;
    return html`<h4 class="section-label">
        ${this.calls[0]?.origin === 'Schema example' ? 'Example checks' : 'Recorded call checks'}
      </h4>
      <div class="calls" aria-busy=${this.checking}>
        ${this.calls.map((call, i) => this.callRow(call, i, true))}
      </div>
      ${this.checking ? html`<p role="status">Checking calls…</p>` : nothing}
      ${this.checkError ? html`<p role="alert" class="error">Call checks unavailable. ${this.checkError}</p>` : nothing}
      ${this.results && !this.calls.length ? html`<p class="muted">No calls available to check.</p>` : nothing}
      ${this.results?.some((r) => r.checked_rules.some((c) => c.error)) ? html`<p class="notice">A condition could not be evaluated. Inspect the rule before saving.</p>` : nothing}
      <div class="bar">
        <h4>Rule order</h4>
        <span class="muted">First match wins</span>
      </div>
      ${
        rules.length && !this.preset
          ? html`<label class="position"
              >Insert this rule<select
                .value=${this.beforeId}
                @change=${(e: Event) => {
                  this.beforeId = inputValue(e);
                  void this.check();
                }}
              >
                ${rules.map((r, i) => (r.is_enabled ? html`<option value=${r.id} .selected=${r.id === this.beforeId}>Before ${i + 1} · ${this.ruleName(r)}</option>` : nothing))}
                <option value="" .selected=${!this.beforeId}>
                  After existing rules
                </option>
              </select></label
            >`
          : nothing
      }
      <ol class="order">
        ${Array.from(
          { length: rules.length + 1 },
          (_, i) => html`
            ${i === index ? (this.preset ? this.presetRulesInOrder() : html`<li class="draft">This rule · ${this.decision}</li>`) : nothing}
            ${rules[i] ? html`<li>${this.ruleName(rules[i])}${!rules[i].is_enabled ? ' (disabled)' : ''}</li>` : nothing}
          `
        )}
      </ol>
      ${
        this.choice?.expression
          ? html`<details>
              <summary>Exact condition</summary>
              <pre>${this.choice.expression}</pre>
            </details>`
          : nothing
      }`;
  }

  render() {
    return html`<rule-side-panel
      heading="Add rule"
      .context=${[this.serverName, this.toolName].filter(Boolean).join(' / ')}
      .busy=${this.saving}
      @panel-close=${this.dismiss}
    >
      ${steps.map(
        (title, i) =>
          html`<section
            class="step ${i < this.step ? 'done' : ''}"
            ?data-active=${this.step === i}
            ?inert=${this.saving}
          >
            <h3 class="step-heading">
              <button
                class="step-toggle"
                aria-expanded=${this.step === i}
                ?disabled=${this.saving || i > this.furthest || (i > 0 && !this.choice && !this.preset) || (i === 2 && this.needsWorkflow && !this.workflow)}
                @click=${() => void this.go(i)}
              >
                <span class="step-number" aria-hidden="true"
                  >${i < this.step ? html`<sl-icon name="check-lg"></sl-icon>` : i + 1}</span
                >${title}
              </button>
            </h3>
            ${
              this.step === i
                ? html`<div class="step-body">
                    ${[() => this.whichCalls(), () => this.whatHappens(), () => this.review()][i]()}
                  </div>`
                : i < this.furthest
                  ? html`<p class="summary">
                      ${[this.condition, this.decision, ''][i]}
                    </p>`
                  : nothing
            }
          </section>`
      )}
      <div slot="footer">
        <p class="sentence" aria-live="polite">${this.sentence}</p>
        ${this.error ? html`<p role="alert" class="error">${this.error instanceof DuplicateAccessRuleError ? html`${this.error.message} <a href=${this.error.href}>Open existing rule</a>` : this.error}</p>` : nothing}
        <div class="actions">
          ${this.step > 0 ? html`<button class="quiet" ?disabled=${this.saving} @click=${() => void this.go(this.step - 1)}>Back</button>` : nothing}
          ${this.step === 2 && this.checkError ? html`<button class="quiet" @click=${this.check}>Retry checks</button>` : nothing}
          <button
            class="primary"
            ?disabled=${!this.canContinue}
            @click=${() => (this.step < 2 ? this.go(this.step + 1) : this.save())}
          >
            ${this.saving ? 'Saving…' : ['Continue', 'Check calls', this.preset ? 'Save preset' : 'Save rule'][this.step]}
          </button>
        </div>
      </div>
    </rule-side-panel>`;
  }
}
