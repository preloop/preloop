import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import './ladder-call-preview';
import './code-rule-presets';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import {
  saveSuggestedRules,
  generatePolicy,
  type RuleAction,
  type PolicyExampleCheck,
} from '../api';
import type { McpDefault } from '../types';
import type { ApprovalWorkflow } from './tool-card';
import type { ToolWithRules } from './tools-editor-component';
import type { AccessRuleSummary } from './governance-rule-set-editor';
import { schemaPaths, type SchemaPath } from '../utils/rule-words';
import {
  decisions,
  operators,
  callExpression,
  conditionWords,
  draftExpression,
  readCondition,
  editableTerms,
  shownValue,
  spokenComparison,
  type ApprovalStart,
  type LadderDraft,
  type Term,
} from '../utils/ladder-rule';

interface ProposedRung {
  action: RuleAction;
  expression: string | null;
  description: string | null;
  workflow: string;
}

@customElement('tool-rule-ladder')
export class ToolRuleLadder extends LitElement {
  @property({ attribute: false }) tool!: ToolWithRules;
  @property({ attribute: false }) workflows: ApprovalWorkflow[] = [];
  @property({ attribute: false }) mcpDefault: McpDefault | null = null;
  @property({ attribute: false }) nativeDefault: boolean | null = null;
  @property({ attribute: false }) approval: ApprovalStart | null = null;
  /** A server-level draft can be appended to several selected tools. */
  @property({ attribute: false }) targets: ToolWithRules[] = [];
  @property({ type: Boolean }) readOnly = false;
  @state() private draft: LadderDraft | null = null;
  @state() private editing = '';
  @state() private ghost: 'approval' | 'words' | null = null;
  @state() private fields: string[] = [];
  @state() private nextSuggestions: ProposedRung[] = [];
  @state() private checks: PolicyExampleCheck[] = [];
  @state() private targetFilter = '';
  @state() private targetNames: string[] = [];
  @state() private words = '';
  @state() private proposing = false;
  @state() private busy = false;
  @state() private error = '';
  @state() private match: string | null = null;
  @state() private presets = false;
  @state() private announce = '';
  private dragId = '';
  private authorGeneration = 0;
  private authorRequest?: AbortController;

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.authorRequest?.abort();
    this.authorGeneration++;
    this.proposing = false;
  }

  private get rules(): AccessRuleSummary[] {
    return [...(this.tool?.access_rules || [])].sort(
      (a, b) => a.priority - b.priority || a.id.localeCompare(b.id)
    );
  }
  private toolPaths(tool: ToolWithRules): SchemaPath[] {
    return schemaPaths(
      tool.schema?.properties ? tool.schema : { properties: tool.parameters }
    );
  }
  private get paths(): SchemaPath[] {
    const selected = this.targets
      .filter((t) => this.targetNames.includes(t.name))
      .map((t) => this.toolPaths(t));
    return this.toolPaths(this.tool).filter((p) =>
      selected.every((paths) =>
        paths.some((q) => q.path === p.path && q.type === p.type)
      )
    );
  }
  private get beforeId(): string | undefined {
    return this.ghost === 'approval' ? this.approval?.beforeId : undefined;
  }
  private get position(): number {
    const id = this.editing || this.beforeId;
    const i = id ? this.rules.findIndex((rule) => rule.id === id) : -1;
    return i < 0 ? this.rules.length : i;
  }
  private get order(): string[] {
    const ids = this.rules.map((r) => r.id);
    if (this.draft) ids.splice(this.position, this.editing ? 1 : 0, 'draft-1');
    return ids;
  }
  private blank(): LadderDraft {
    return {
      action: 'require_approval',
      workflow: this.workflows.find((w) => w.is_default)?.id || '',
      terms: [],
      description: null,
      enabled: true,
    };
  }
  protected willUpdate(changed: PropertyValues<this>): void {
    const old = changed.get('tool') as ToolWithRules | undefined;
    if (
      changed.has('tool') &&
      (!old ||
        old.name !== this.tool.name ||
        old.source_id !== this.tool.source_id)
    ) {
      this.clear();
      this.words = '';
      this.presets = false;
      this.targetNames = this.targets.length ? [this.tool.name] : [];
      this.announce = '';
    }
    if (changed.has('approval') && this.approval && !this.readOnly) {
      this.start();
      this.ghost = 'approval';
      this.fields = Object.keys(this.approval.arguments);
      this.draft = {
        ...this.draft!,
        workflow: this.approval.workflow || this.draft!.workflow,
      };
    }
  }
  private clear(): void {
    this.draft = null;
    this.editing = '';
    this.ghost = null;
    this.fields = [];
    this.checks = [];
    this.nextSuggestions = [];
    this.error = '';
    this.match = null;
    this.authorGeneration++;
    this.authorRequest?.abort();
    this.authorRequest = undefined;
    this.proposing = false;
  }
  private focusControl(selector: string): void {
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>(selector)?.focus()
    );
  }
  private start(rule?: AccessRuleSummary): void {
    if (this.readOnly || this.busy) return;
    this.clear();
    this.targetFilter = '';
    this.editing = rule?.id || '';
    this.draft = rule
      ? {
          action: rule.action as RuleAction,
          workflow: rule.approval_workflow_id || '',
          terms: editableTerms(rule.condition_expression),
          expression: rule.condition_expression || undefined,
          description: rule.description,
          enabled: rule.is_enabled,
        }
      : this.blank();
    this.focusControl('.draft select, .draft button');
  }
  private patch(change: Partial<LadderDraft>): void {
    if (this.draft) {
      this.draft = { ...this.draft, ...change };
      this.error = '';
    }
  }
  private setField(value: string, index = 0): void {
    const terms = [...(this.draft?.terms || [])];
    if (!value) terms.splice(index, 1);
    else {
      const field = this.paths.find((p) => p.path === value);
      if (!field) return;
      terms[index] = {
        field: value,
        operator: '==',
        type: field.type || 'string',
        value: field.suggestions[0] || '',
      };
    }
    this.patch({ terms, expression: undefined });
  }
  private setTerm(index: number, change: Partial<Term>): void {
    if (this.draft)
      this.patch({
        expression: undefined,
        terms: this.draft.terms.map((term, i) =>
          i === index ? { ...term, ...change } : term
        ),
      });
  }
  private expression(): string | null {
    if (!this.draft) return null;
    if (this.ghost === 'approval' && this.approval)
      return callExpression(this.approval.arguments, this.fields);
    return draftExpression(this.draft);
  }
  private savedConditionType(expression: string | null): string | undefined {
    const rule = this.editing
      ? this.rules.find((r) => r.id === this.editing)
      : undefined;
    return rule && expression === rule.condition_expression
      ? rule.condition_type
      : undefined;
  }
  private query(): Record<string, unknown> | null {
    const identity = this.tool.config_id
      ? { tool_configuration_id: this.tool.config_id }
      : {};
    if (!this.draft) return { stored: true, ...identity };
    try {
      const expression = this.expression();
      return {
        ...identity,
        draft_rule: {
          action: this.draft.action,
          condition_expression: expression,
          condition_type: this.savedConditionType(expression) || 'auto',
          is_enabled: this.draft.enabled,
        },
        draft_with_stored_rules: true,
        ...(this.editing && { draft_rule_id: this.editing }),
        ...(this.beforeId && { draft_before_rule_id: this.beforeId }),
      };
    } catch {
      return null;
    }
  }
  private workflowLabel(id: string | null): string {
    const wf =
      this.workflows.find((w) => w.id === id) ||
      (!id ? this.workflows.find((w) => w.is_default) : undefined);
    if (!wf) return id ? 'Selected workflow' : 'Default workflow';
    const time = wf.timeout_seconds;
    return (
      wf.name +
      (time
        ? ' · ' + (time % 60 === 0 ? time / 60 + ' min' : time + ' sec')
        : '')
    );
  }
  private get fallback(): [string, string] {
    if (
      this.tool.missing_tool ||
      this.tool.shadowed ||
      this.tool.is_supported === false
    )
      return ['Unavailable', 'Tool availability'];
    if (this.readOnly && this.tool.source === 'mcp')
      return ['Set by owner', 'Shared server policy'];
    if (!this.tool.is_enabled) return ['Deny', 'Tool disabled'];
    const hasRules =
      this.rules.some((r) => r.is_enabled && r.id !== this.editing) ||
      this.draft?.enabled;
    if (this.tool.approval_workflow_id && !hasRules)
      return [
        'Ask for approval',
        'Tool workflow · ' + this.workflowLabel(this.tool.approval_workflow_id),
      ];
    if (this.tool.source === 'mcp') {
      const a = this.mcpDefault;
      return [
        a === 'approve_first_use'
          ? 'Ask on first use'
          : a
            ? decisions[a]
            : 'Unavailable',
        'Account default',
      ];
    }
    if (this.tool.source === 'agent')
      return [
        this.nativeDefault === null
          ? 'Unavailable'
          : this.nativeDefault
            ? 'Ask for approval'
            : 'Allow',
        'Account default',
      ];
    return ['Allow', 'Tool policy default'];
  }
  private async save(): Promise<void> {
    if (!this.draft || this.busy || this.readOnly) return;
    let expression: string | null;
    try {
      expression = this.expression();
    } catch (e) {
      this.error = (e as Error).message;
      return;
    }
    const names =
      this.targets.length && !this.editing
        ? this.targetNames
        : [this.tool.name];
    if (!names.length) {
      this.error = 'Choose at least one tool.';
      return;
    }
    this.busy = true;
    this.error = '';
    const formData = {
      action: this.draft.action,
      condition_expression: expression,
      condition_type: this.savedConditionType(expression) || 'cel',
      description: this.draft.description,
      is_enabled: this.draft.enabled,
      approval_workflow_id:
        this.draft.action === 'require_approval'
          ? this.draft.workflow || null
          : null,
    };
    try {
      if (this.targets.length && !this.editing) {
        await saveSuggestedRules(
          this.tool.source_id!,
          names.map((tool) => ({
            tool,
            action: formData.action,
            expression,
            description: formData.description,
          })),
          undefined,
          formData.approval_workflow_id
        );
        this.dispatchEvent(
          new CustomEvent('ladder-rules-saved', {
            bubbles: true,
            composed: true,
          })
        );
      } else {
        await new Promise<void>((resolve, reject) =>
          this.dispatchEvent(
            new CustomEvent('save-rule', {
              bubbles: true,
              composed: true,
              detail: {
                tool: this.tool,
                existingRule: this.editing
                  ? this.rules.find((r) => r.id === this.editing)
                  : null,
                formData,
                beforeId: this.beforeId,
                beforeAction: this.approval?.beforeAction,
                resolve,
                reject,
              },
            })
          )
        );
      }
      this.finishApproval();
      const remaining = this.nextSuggestions;
      const checks = this.checks;
      this.clear();
      this.announce = 'Rule saved.';
      if (remaining.length) this.useSuggestion(remaining, checks);
      else this.focusControl('.add');
    } catch (e) {
      this.error = e instanceof Error ? e.message : String(e);
    } finally {
      this.busy = false;
    }
  }
  private finishApproval(): void {
    if (this.ghost === 'approval')
      this.dispatchEvent(
        new CustomEvent('approval-draft-closed', {
          bubbles: true,
          composed: true,
        })
      );
  }
  private cancel(): void {
    if (this.busy) return;
    this.finishApproval();
    const remaining = this.nextSuggestions;
    const checks = this.checks;
    this.clear();
    if (remaining.length) this.useSuggestion(remaining, checks);
    else this.focusControl('.add');
  }
  private useSuggestion(
    rules: ProposedRung[],
    checks: PolicyExampleCheck[]
  ): void {
    const [r, ...rest] = rules;
    this.editing = '';
    this.draft = {
      ...this.blank(),
      action: r.action,
      workflow: r.workflow,
      terms: editableTerms(r.expression),
      expression: r.expression || undefined,
      description: r.description || null,
    };
    this.ghost = 'words';
    this.nextSuggestions = rest;
    this.checks = checks;
    this.focusControl('.draft select');
  }
  private async propose(): Promise<void> {
    if (this.proposing || !this.words.trim() || this.readOnly || this.draft)
      return;
    const id = ++this.authorGeneration;
    this.error = '';
    this.proposing = true;
    try {
      if (this.tool.source !== 'mcp') {
        const local = spokenComparison(this.words, this.tool.name, this.paths);
        if (!local)
          throw new Error(
            'Try a numeric comparison using an argument name, or add a rule by hand.'
          );
        this.draft = {
          ...this.blank(),
          action: local.action,
          terms: [local.term],
        };
        this.ghost = 'words';
        this.focusControl('.draft select');
        return;
      }
      this.authorRequest = new AbortController();
      const result = await generatePolicy({
        signal: this.authorRequest.signal,
        prompt:
          this.words +
          '\nPropose additional tool rules. Keep the existing rules. Use the units in the input schema.' +
          (this.tool.free_form_code
            ? ' This tool runs free-form code. Use only every-call rules here.'
            : ''),
        includeCurrentConfig: true,
        scopeMcpServerName: this.tool.source_name,
        scopeToolName: this.tool.name,
      });
      if (id !== this.authorGeneration) return;
      const changes =
        result.changes?.filter(
          (c) => c.server === this.tool.source_name && c.tool === this.tool.name
        ) || [];
      const rules: ProposedRung[] = changes.flatMap((change) =>
        change.rules
          .filter((r) => r.new)
          .map((r) => {
            if (!Object.prototype.hasOwnProperty.call(decisions, r.action))
              throw new Error(
                'The proposed decision is unavailable for this tool.'
              );
            if (
              this.tool.free_form_code &&
              !['', 'true'].includes(r.expression.trim())
            )
              throw new Error(
                'Choose a code inspection preset to distinguish reads from writes.'
              );
            const workflow = r.approval_workflow
              ? this.workflows.find((w) => w.name === r.approval_workflow)
              : undefined;
            if (r.approval_workflow && !workflow)
              throw new Error('The proposed workflow is unavailable.');
            return {
              action: r.action as RuleAction,
              expression: r.expression,
              description: null,
              workflow: workflow?.id || this.blank().workflow,
            };
          })
      );
      if (!rules.length)
        throw new Error(
          result.already?.join(' ') || 'No new rule was proposed for this tool.'
        );
      this.useSuggestion(rules, result.checks || []);
    } catch (e) {
      if (id === this.authorGeneration)
        this.error = e instanceof Error ? e.message : 'Could not draft a rule.';
    } finally {
      if (id === this.authorGeneration) {
        this.authorRequest = undefined;
        this.proposing = false;
      }
    }
  }
  private move(id: string, delta: number): void {
    if (this.busy || this.draft || this.readOnly) return;
    const rules = this.rules;
    const index = rules.findIndex((r) => r.id === id),
      dest = index + delta;
    if (index < 0 || dest < 0 || dest >= rules.length) return;
    rules.splice(dest, 0, rules.splice(index, 1)[0]);
    this.dispatchEvent(
      new CustomEvent('reorder-rules', {
        bubbles: true,
        composed: true,
        detail: {
          tool: this.tool,
          previous: this.rules.map((r) => r.id),
          reorderedRules: rules.map((r, priority) => ({ id: r.id, priority })),
          resolve: () => {
            const sentences = rules.map((rule, index) => {
              const decision = decisions[rule.action as RuleAction];
              const workflow =
                rule.action === 'require_approval'
                  ? ' using ' +
                    this.workflowLabel(
                      rule.approval_workflow_id ||
                        this.tool.approval_workflow_id
                    )
                  : '';
              return `${index + 1}. ${conditionWords(rule.condition_expression)}, ${decision}${workflow}${rule.is_enabled ? '' : ', disabled'}.`;
            });
            const [action, source] = this.fallback;
            this.announce = [
              ...sentences,
              `Otherwise, ${action}. ${source}.`,
            ].join(' ');
            this.focusControl('[data-rule="' + id + '"] .grip');
          },
        },
      })
    );
  }
  private matchLabel(id: string) {
    return this.match === id
      ? html`<span class="match"
          ><sl-icon name="check2"></sl-icon> Matches this call</span
        >`
      : nothing;
  }
  private renderSaved(rule: AccessRuleSummary, number: number) {
    return html`<li
      class="rung ${this.match === rule.id ? 'caught' : ''}"
      data-rule=${rule.id}
      @dragover=${(e: DragEvent) => {
        if (this.dragId) e.preventDefault();
      }}
      @drop=${(e: DragEvent) => {
        e.preventDefault();
        if (this.dragId)
          this.move(
            this.dragId,
            this.rules.findIndex((r) => r.id === rule.id) -
              this.rules.findIndex((r) => r.id === this.dragId)
          );
        this.dragId = '';
      }}
      @keydown=${(e: KeyboardEvent) => {
        if (e.altKey && ['ArrowDown', 'ArrowUp'].includes(e.key)) {
          e.preventDefault();
          this.move(rule.id, e.key === 'ArrowDown' ? 1 : -1);
        }
      }}
    >
      <span class="marker">${number}</span>
      <div class="line">
        <span>${conditionWords(rule.condition_expression)}</span
        ><span class="arrow">→</span>
        <strong class=${rule.action}
          >${decisions[rule.action as RuleAction] || rule.action}</strong
        >
        ${rule.action === 'require_approval' ? html`<span class="meta">${this.workflowLabel(rule.approval_workflow_id || this.tool.approval_workflow_id)}</span>` : nothing}
        ${this.matchLabel(rule.id)}
        ${!rule.is_enabled ? html`<span class="meta">Disabled</span>` : nothing}
        ${
          !this.readOnly
            ? html`<span class="actions">
                <button
                  class="icon"
                  aria-label=${'Edit rule ' + number}
                  title="Edit rule"
                  ?disabled=${!!this.draft}
                  @click=${() => this.start(rule)}
                >
                  <sl-icon name="pencil"></sl-icon>
                </button>
                <button
                  class="icon"
                  aria-label=${'Delete rule ' + number}
                  title="Delete rule"
                  ?disabled=${!!this.draft}
                  @click=${() => this.dispatchEvent(new CustomEvent('delete-rule', { bubbles: true, composed: true, detail: { rule, tool: this.tool } }))}
                >
                  <sl-icon name="trash"></sl-icon>
                </button>
                <button
                  class="grip icon"
                  draggable=${!this.draft}
                  ?disabled=${!!this.draft}
                  aria-label=${'Reorder rule ' + number + ', Alt plus up or down'}
                  title="Drag or press Alt + ↑ / ↓"
                  @dragstart=${(e: DragEvent) => {
                    this.dragId = rule.id;
                    e.dataTransfer?.setData('text/plain', rule.id);
                  }}
                  @dragend=${() => (this.dragId = '')}
                >
                  <sl-icon name="grip-vertical"></sl-icon>
                </button>
              </span>`
            : nothing
        }
      </div>
      ${
        rule.condition_expression &&
        !readCondition(rule.condition_expression) &&
        rule.condition_expression !== 'true'
          ? html`<details class="exact">
              <summary>Condition</summary>
              <code>${rule.condition_expression}</code>
            </details>`
          : nothing
      }
    </li>`;
  }
  private valueSlot(term: Term, index: number) {
    const path = this.paths.find((p) => p.path === term.field);
    return html`<sl-dropdown
      hoist
      placement="bottom-start"
      @sl-after-show=${(e: Event) => (e.currentTarget as HTMLElement).querySelector<HTMLElement>('input,textarea')?.focus()}
    >
      <button slot="trigger" class="slot" aria-label="Change comparison value">
        ${shownValue(term.value || 'Enter value', 25)} ▾
      </button>
      <div class="popover">
        <label
          >${term.field}<input
            aria-label="Comparison value"
            .value=${term.value}
            @input=${(e: Event) => this.setTerm(index, { value: (e.target as HTMLInputElement).value })}
        /></label>
        ${path?.description ? html`<small>${path.description}</small>` : nothing}
        ${path?.suggestions.map((v) => html`<button @click=${() => this.setTerm(index, { value: v })}>${v}</button>`)}
        <button
          @click=${(e: Event) => (e.currentTarget as HTMLElement).closest('sl-dropdown')?.hide()}
        >
          Done
        </button>
      </div></sl-dropdown
    >`;
  }
  private targetSlot() {
    const visible = this.targets.filter((t) =>
      t.name.toLowerCase().includes(this.targetFilter.toLowerCase())
    );
    const compatible = (tool: ToolWithRules): boolean => {
      const paths = this.toolPaths(tool);
      return (this.draft?.terms || []).every((term) =>
        paths.some(
          (p) =>
            p.path === term.field &&
            (p.type === term.type ||
              (term.type === 'number' && p.type === 'integer'))
        )
      );
    };
    const selectable = visible.filter(compatible);
    const toggle = (names: string[], checked: boolean) => {
      this.targetNames = checked
        ? [...new Set([...this.targetNames, ...names])]
        : this.targetNames.filter(
            (n) => n === this.tool.name || !names.includes(n)
          );
    };
    return html`<sl-dropdown hoist
      ><button slot="trigger" class="slot" aria-label="Choose tools">
        ${this.targetNames.length === 1 ? this.targetNames[0] : this.targetNames.length + ' tools'}
        ▾
      </button>
      <div class="popover choices">
        <input
          aria-label="Filter tools"
          placeholder="Find tools…"
          .value=${this.targetFilter}
          @input=${(e: Event) => (this.targetFilter = (e.target as HTMLInputElement).value)}
        />
        <button
          @click=${() =>
            toggle(
              selectable.map((t) => t.name),
              true
            )}
        >
          Select visible (${selectable.length})
        </button>
        ${visible.map((t) => html`<label><input type="checkbox" ?disabled=${t.name === this.tool.name || !compatible(t)} .checked=${this.targetNames.includes(t.name)} @change=${(e: Event) => toggle([t.name], (e.target as HTMLInputElement).checked)} />${t.name}</label>`)}
      </div></sl-dropdown
    >`;
  }
  private queuedSuggestions() {
    return this.nextSuggestions.map(
      (r, i) =>
        html`<li class="rung ghost">
          <span class="marker">${this.rules.length + i + 2}</span>
          <div class="draft-box">
            <div class="draft-title">Proposed rule</div>
            <div class="line">
              ${conditionWords(r.expression || null)} → ${decisions[r.action]}
            </div>
            <code class="condition">${r.expression}</code>
            <div class="draft-actions">
              <button
                ?disabled=${!this.query()}
                @click=${() => {
                  const current: ProposedRung = {
                    expression: this.expression(),
                    action: this.draft!.action,
                    description: this.draft!.description,
                    workflow: this.draft!.workflow,
                  };
                  this.useSuggestion(
                    [
                      r,
                      current,
                      ...this.nextSuggestions.filter((_, idx) => idx !== i),
                    ],
                    this.checks
                  );
                }}
              >
                Check this proposal
              </button>
              <button
                @click=${() => (this.nextSuggestions = this.nextSuggestions.filter((_, idx) => idx !== i))}
              >
                Discard
              </button>
            </div>
          </div>
        </li>`
    );
  }
  private termSlots(term: Term | undefined, index: number) {
    const d = this.draft!;
    const custom = !!d.expression && d.expression !== 'true' && !d.terms.length;
    const validOps = Object.entries(operators).filter(
      ([op]) =>
        ['==', '!='].includes(op) ||
        (['integer', 'number'].includes(term?.type || '')
          ? ['>', '>=', '<', '<='].includes(op)
          : term?.type === 'string' && ['contains', 'startsWith'].includes(op))
    );
    return html`<select
        aria-label=${index ? 'Argument ' + (index + 1) : 'When'}
        @change=${(e: Event) => this.setField((e.target as HTMLSelectElement).value, index)}
      >
        <option value="" ?selected=${!term && !custom}>
          ${d.terms.length > 1 ? 'Remove condition' : 'every call'}
        </option>
        ${custom ? html`<option value="custom" selected>the saved condition matches</option>` : nothing}
        ${this.paths.map((p) => html`<option value=${p.path} ?selected=${p.path === term?.field}>${p.path}</option>`)}
        ${term && !this.paths.some((p) => p.path === term.field) ? html`<option selected>${term.field}</option>` : nothing}
      </select>
      ${
        term
          ? html`<select
                aria-label="Operator"
                @change=${(e: Event) => this.setTerm(index, { operator: (e.target as HTMLSelectElement).value })}
              >
                ${validOps.map(([op, label]) => html`<option value=${op} ?selected=${op === term.operator}>${label}</option>`)}</select
              >${this.valueSlot(term, index)}`
          : nothing
      }`;
  }
  private renderDraft() {
    const d = this.draft!;
    const term = d.terms[0];
    const fromCall = this.ghost === 'approval' && this.approval;
    return html`<li
      class="rung draft ${this.ghost ? 'ghost' : ''} ${this.match === 'draft-1' ? 'caught' : ''}"
      @keydown=${(e: KeyboardEvent) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          this.cancel();
        }
        if (
          e.key === 'Enter' &&
          !e.isComposing &&
          !(e.composedPath()[0] as HTMLElement).closest(
            'button,summary,input[type=checkbox]'
          )
        ) {
          e.preventDefault();
          void this.save();
        }
      }}
    >
      <span class="marker">${this.position + 1}</span>
      <div class="draft-box">
        <div class="draft-title">
          ${this.ghost === 'approval' ? 'Proposed from this approval' : this.ghost === 'words' ? 'Proposed rule' : this.editing ? 'Edit rule' : 'New rule'}
          ${this.matchLabel('draft-1')}
        </div>
        <div class="sentence">
          ${fromCall || term || d.expression ? 'When' : 'On'}
          ${this.targets.length && !this.editing ? this.targetSlot() : nothing}
          ${
            fromCall
              ? html`<sl-dropdown hoist
                  ><button slot="trigger" class="slot">
                    ${this.fields.length ? 'the call matches ' + this.fields.length + ' arguments' : 'every call'}
                    ▾
                  </button>
                  <div class="popover choices">
                    ${Object.entries(fromCall.arguments).map(
                      ([key, v]) =>
                        html`<label
                          ><input
                            type="checkbox"
                            .checked=${this.fields.includes(key)}
                            @change=${(e: Event) => {
                              this.fields = (e.target as HTMLInputElement)
                                .checked
                                ? [...this.fields, key]
                                : this.fields.filter((k) => k !== key);
                            }}
                          /><span
                            >${key}<small
                              >${shownValue(typeof v === 'string' ? v : JSON.stringify(v), 80)}</small
                            ></span
                          ></label
                        >`
                    )}
                  </div></sl-dropdown
                >`
              : html`${d.terms.length ? d.terms.map((t, i) => html`${i ? 'and ' : nothing}${this.termSlots(t, i)}`) : this.termSlots(undefined, 0)}
                ${term && this.paths.length > 1 ? html`<button class="more" title="Add another condition" aria-label="Add another condition" @click=${() => this.setField(this.paths.find((p) => !d.terms.some((t) => t.field === p.path))?.path || this.paths[0].path, d.terms.length)}>+ and</button>` : nothing}`
          }
          <span class="arrow">→</span>
          <select
            aria-label="Decision"
            class=${d.action}
            @change=${(e: Event) => this.patch({ action: (e.target as HTMLSelectElement).value as RuleAction })}
          >
            ${Object.entries(decisions).map(([value, label]) => html`<option value=${value} ?selected=${value === d.action}>${label.toLowerCase()}</option>`)}
          </select>
          ${
            d.action === 'require_approval'
              ? html`<select
                  aria-label="Approval workflow and time limit"
                  @change=${(e: Event) => this.patch({ workflow: (e.target as HTMLSelectElement).value })}
                >
                  <option value="" ?selected=${!d.workflow}>
                    Default workflow
                  </option>
                  ${this.workflows.map((w) => html`<option value=${w.id} ?selected=${w.id === d.workflow}>${this.workflowLabel(w.id)}</option>`)}
                </select>`
              : nothing
          }
        </div>
        ${
          fromCall
            ? html`<div class="compact-data">
                ${this.fields.map((key) => {
                  const v = fromCall.arguments[key];
                  return html`<span
                    ><b>${key}</b>
                    ${shownValue(typeof v === 'string' ? v : JSON.stringify(v), 32)}${typeof v === 'string' && v.length > 48 ? ' (' + v.length + ' characters)' : ''}</span
                  >`;
                })}
              </div>`
            : nothing
        }
        ${this.ghost === 'words' || (d.expression && !d.terms.length && d.expression !== 'true') ? html`<div class="condition"><code>${this.query() ? this.expression() || 'Every call' : 'Incomplete condition'}</code></div>` : nothing}
        ${
          this.checks.length
            ? html`<details>
                <summary>Checks for the original proposal</summary>
                ${this.checks.map((c) => html`<div>${c.label} · ${c.outcome_text}</div>`)}
              </details>`
            : nothing
        }
        ${
          this.editing
            ? html`<details class="exact">
                <summary>Rule details</summary>
                <label
                  >Description<input
                    .value=${d.description || ''}
                    @input=${(e: Event) => this.patch({ description: (e.target as HTMLInputElement).value || null })} /></label
                ><label
                  ><input
                    type="checkbox"
                    .checked=${d.enabled}
                    @change=${(e: Event) => this.patch({ enabled: (e.target as HTMLInputElement).checked })}
                  />Enabled</label
                >
              </details>`
            : nothing
        }
        <div class="draft-actions">
          <button
            class="primary"
            ?disabled=${this.busy || (!!this.targets.length && !this.targetNames.length)}
            @click=${this.save}
          >
            ${this.busy ? 'Saving…' : this.ghost ? 'Accept rule' : 'Save rule'}
          </button>
          <button class="quiet" ?disabled=${this.busy} @click=${this.cancel}>
            ${this.ghost ? 'Discard' : 'Cancel'}</button
          ><span class="key-hint">Enter to save · Esc to cancel</span>
        </div>
      </div>
    </li>`;
  }
  render() {
    if (!this.tool) return nothing;
    const byId = new Map(this.rules.map((rule) => [rule.id, rule]));
    const [action, source] = this.fallback;
    return html`<section aria-label=${'Decision ladder for ' + this.tool.name}>
      <header class="heading">
        <div>
          <h3>Decision ladder</h3>
          <span class="meta">The first matching rule wins.</span>
        </div>
        ${!this.readOnly ? html`<button class="add" ?disabled=${!!this.draft || this.proposing} @click=${() => this.start()}><sl-icon name="plus-lg"></sl-icon> Add a rule</button>` : nothing}
      </header>
      <ol aria-label="Rule order">
        ${repeat(
          this.order,
          (id) => id,
          (id, index) =>
            id === 'draft-1'
              ? this.renderDraft()
              : this.renderSaved(byId.get(id)!, index + 1)
        )}
        ${this.queuedSuggestions()}
        <li class="rung fallback ${this.match === 'fallback' ? 'caught' : ''}">
          <span class="marker" aria-hidden="true">↳</span>
          <div class="line">
            <span>Otherwise</span><span class="arrow">→</span
            ><strong>${action}</strong>${
              this.tool.source === 'mcp' &&
              this.tool.source_id &&
              source === 'Account default'
                ? html`<a class="meta" href="/console/policies?defaults=1"
                    >${source}</a
                  >`
                : html`<span class="meta">${source}</span>`
            }${this.matchLabel('fallback')}
          </div>
        </li>
      </ol>
      ${
        this.tool.free_form_code && !this.readOnly && this.tool.source_id
          ? html`<details
              class="presets"
              @toggle=${(e: Event) => (this.presets = (e.target as HTMLDetailsElement).open)}
            >
              <summary>Code inspection presets</summary>
              ${this.presets ? html`<code-rule-presets .serverId=${this.tool.source_id} .toolName=${this.tool.name}></code-rule-presets>` : nothing}
            </details>`
          : nothing
      }
      <ladder-call-preview
        .toolName=${this.tool.name}
        .server=${this.tool.source === 'mcp' ? this.tool.source_name : 'builtin'}
        .source=${this.tool.source}
        .unavailable=${source === 'Tool availability' ? 'This tool is unavailable.' : source === 'Shared server policy' ? 'The owner manages this server’s policy.' : ''}
        .rulesVersion=${JSON.stringify([this.tool.access_rules, this.fallback, this.tool.is_enabled])}
        .order=${this.order}
        .query=${this.query()}
        .approvalCall=${this.approval?.arguments || null}
        @ladder-match=${(e: CustomEvent<string | null>) => (this.match = e.detail)}
      ></ladder-call-preview>
      ${
        !this.readOnly
          ? html`<form
              class="words"
              @submit=${(e: Event) => {
                e.preventDefault();
                void this.propose();
              }}
            >
              <label for="words">Describe it in words</label>
              <div>
                <input
                  id="words"
                  placeholder="What should happen, and when?"
                  .value=${this.words}
                  @input=${(e: Event) => (this.words = (e.target as HTMLInputElement).value)}
                /><button
                  ?disabled=${!this.words.trim() || !!this.draft || this.proposing}
                >
                  ${this.proposing ? 'Drafting…' : 'Propose'}
                </button>
              </div>
            </form>`
          : nothing
      }
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}<span
        class="sr"
        role="status"
        aria-live="polite"
        >${this.announce}</span
      >
    </section>`;
  }
  static styles = css`
    :host {
      display: block;
      min-width: 0;
      color: var(--sl-color-neutral-900);
    }
    section {
      box-sizing: border-box;
      max-width: 980px;
      padding: 16px 18px;
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: 5px;
      background: var(--sl-color-neutral-0);
      font-size: 14px;
    }
    h3 {
      margin: 0 0 3px;
      font-size: 16px;
      font-weight: 600;
      letter-spacing: -0.02em;
    }
    .heading,
    .line,
    .sentence,
    .actions,
    .draft-actions,
    .words div,
    .add {
      display: flex;
      align-items: center;
    }
    .heading {
      justify-content: space-between;
      gap: 12px;
    }
    .meta,
    .key-hint,
    small {
      font-size: 12px;
      color: var(--console-meta-color);
    }
    button,
    select,
    input {
      font: inherit;
      color: inherit;
    }
    button,
    select,
    .slot {
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 4px;
      background: var(--sl-color-neutral-0);
      cursor: pointer;
    }
    button,
    select {
      padding: 5px 9px;
      min-height: 30px;
    }
    button:disabled {
      opacity: 0.55;
      cursor: default;
    }
    button:hover:enabled,
    select:hover {
      border-color: var(--sl-color-primary-500);
    }
    button:focus-visible,
    select:focus-visible,
    input:focus-visible,
    summary:focus-visible {
      outline: 2px solid var(--sl-color-primary-500);
      outline-offset: 2px;
    }
    .add {
      gap: 6px;
      white-space: nowrap;
      font-size: 13px;
      font-weight: 550;
    }
    ol {
      padding: 0;
      margin: 13px 0 12px;
      list-style: none;
    }
    .rung {
      position: relative;
      padding: 4px 0 4px 38px;
      min-height: 35px;
      display: grid;
      align-content: center;
      box-sizing: border-box;
    }
    .rung::before {
      content: '';
      position: absolute;
      inset: 0 auto 0 13px;
      border-left: 1px solid var(--sl-color-neutral-300);
      pointer-events: none;
    }
    .rung:first-child::before {
      top: 50%;
    }
    .rung:last-child::before {
      bottom: 50%;
    }
    .rung:only-child::before {
      display: none;
    }
    .marker {
      position: absolute;
      top: 50%;
      transform: translateY(-50%);
      left: 1px;
      display: grid;
      place-items: center;
      box-sizing: border-box;
      width: 26px;
      height: 26px;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 50%;
      background: var(--sl-color-neutral-0);
      font-size: 12px;
      font-variant-numeric: tabular-nums;
      font-weight: 600;
    }
    .line,
    .sentence {
      flex-wrap: wrap;
      gap: 6px 9px;
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .line {
      border-radius: 4px;
      padding: 4px 6px;
    }
    .line strong {
      font-weight: 600;
    }
    button.more {
      border: 0;
      background: transparent;
      color: var(--console-link-color, var(--sl-color-primary-700));
      font-size: 12px;
      padding: 3px;
    }
    .arrow {
      color: var(--console-meta-color);
    }
    .allow {
      color: var(--sl-color-success-700);
    }
    .require_approval {
      color: var(--sl-color-warning-700);
    }
    .deny {
      color: var(--sl-color-danger-700);
    }
    .actions {
      margin-left: auto;
      gap: 2px;
    }
    .icon,
    .quiet {
      border-color: transparent;
      background: transparent;
    }
    .icon {
      padding: 3px 5px;
      color: var(--console-meta-color);
      min-height: 28px;
      display: grid;
      place-items: center;
    }
    .grip {
      cursor: grab;
    }
    .fallback .marker {
      border-style: dashed;
      font-size: 15px;
    }
    .match {
      display: inline-flex;
      align-items: center;
      gap: 3px;
      color: var(--sl-color-primary-700);
      font-size: 11px;
      font-weight: 550;
    }
    .draft-title .match {
      margin-left: 8px;
    }
    a.meta {
      text-decoration: underline;
      text-underline-offset: 2px;
    }
    .caught > .marker {
      border: 2px solid var(--sl-color-primary-500);
      color: var(--sl-color-primary-700);
    }
    .caught > .line {
      background: var(--sl-color-primary-50);
    }
    .draft-box {
      border: 1px solid var(--sl-color-primary-400);
      border-radius: 4px;
      background: var(--sl-color-primary-50);
      padding: 11px 12px;
      min-width: 0;
    }
    .ghost .draft-box {
      border-style: dashed;
    }
    .draft-title {
      font-size: 12px;
      font-weight: 600;
      color: var(--sl-color-primary-700);
      margin-bottom: 8px;
    }
    select,
    .slot {
      background: var(--sl-color-neutral-0);
      max-width: 100%;
      font-size: 13px;
    }
    .draft-actions {
      gap: 6px;
      flex-wrap: wrap;
      margin-top: 10px;
      font-size: 13px;
    }
    .primary {
      background: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
      border-color: var(--sl-color-primary-600);
      font-weight: 600;
    }
    .key-hint {
      margin-left: auto;
    }
    .compact-data {
      display: flex;
      flex-wrap: wrap;
      gap: 4px 12px;
      margin: 8px 0;
      font-size: 12px;
      overflow-wrap: anywhere;
    }
    .compact-data b {
      font-weight: 600;
    }
    .condition,
    .exact code {
      font-size: 12px;
      overflow-wrap: anywhere;
      white-space: pre-wrap;
    }
    .condition {
      margin-top: 8px;
    }
    .popover {
      box-sizing: border-box;
      max-width: min(310px, 80vw);
      max-height: 250px;
      overflow: auto;
      padding: 12px;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 4px;
      background: var(--sl-color-neutral-0);
      color: var(--sl-color-neutral-900);
      box-shadow: var(--sl-shadow-medium);
    }
    .popover label,
    .exact label {
      display: block;
      font-size: 13px;
    }
    input:not([type='checkbox']) {
      box-sizing: border-box;
      min-width: 0;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 4px;
      padding: 6px 8px;
      background: var(--sl-color-neutral-0);
    }
    .popover input:not([type='checkbox']),
    .popover small {
      display: block;
      width: 100%;
      margin: 4px 0 8px;
    }
    .choices label {
      display: flex;
      align-items: flex-start;
      gap: 5px;
      padding: 4px 0;
      overflow-wrap: anywhere;
    }
    summary {
      cursor: pointer;
    }
    .exact {
      font-size: 12px;
      color: var(--console-meta-color);
      padding: 3px 6px;
    }
    .presets {
      border-top: 1px solid var(--sl-color-neutral-200);
      padding: 10px 0;
      font-size: 13px;
    }
    .presets summary,
    .words label {
      font-weight: 600;
    }
    .words {
      border-top: 1px solid var(--sl-color-neutral-200);
      padding-top: 12px;
      margin-top: 12px;
    }
    .words label {
      display: block;
      margin-bottom: 6px;
      font-size: 13px;
    }
    .words div {
      gap: 6px;
    }
    .words input {
      flex: 1;
    }
    .words button {
      font-size: 13px;
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
      font-size: 13px;
      overflow-wrap: anywhere;
    }
    .sr {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip-path: inset(50%);
    }
    @media (max-width: 600px) {
      section {
        padding: 11px 9px;
      }
      .rung {
        padding-left: 29px;
      }
      .marker {
        width: 22px;
        height: 22px;
      }
      .rung::before {
        left: 11px;
      }
      .key-hint {
        display: none;
      }
      .line,
      .sentence {
        gap: 5px;
      }
      .draft-box {
        padding: 9px;
      }
      .actions {
        margin-left: 0;
      }
      .line {
        padding: 4px 2px;
      }
      .heading {
        align-items: flex-start;
      }
      .words input {
        width: 0;
      }
    }
  `;
}

declare global {
  interface HTMLElementTagNameMap {
    'tool-rule-ladder': ToolRuleLadder;
  }
}
