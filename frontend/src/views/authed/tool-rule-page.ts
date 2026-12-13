import { LitElement, html, nothing, type TemplateResult } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { live } from 'lit/directives/live.js';
import { Router, type RouterLocation } from '../../router';
import {
  createAccessRule,
  createToolConfiguration,
  updateAccessRule,
  getTools,
  getApprovalWorkflows,
  getMCPServer,
  getApprovalRequest,
  getUserProfile,
  getUsers,
  getTeams,
  getRecentToolCalls,
  getMcpServerCatalogEntry,
  generatePolicy,
  evaluatePolicy,
  DuplicateAccessRuleError,
  type AccessRule,
  type RecentToolCall,
  type CatalogServer,
  type PolicyExampleCheck,
  type RuleAction,
} from '../../api';
import type { Tool, ApprovalWorkflow } from '../../components/tool-card';
import { hasPermission } from '../../permissions';
import {
  approvalRuleHref,
  isUnmatchedHookCall,
} from '../../utils/approval-question';
import { withoutApprovalMetadata } from '../../utils/approval-identity';
import {
  schemaPaths,
  type SchemaPath,
  CODE_RULE_GUIDANCE,
} from '../../utils/rule-words';
import {
  conditionWords,
  draftThreshold,
  expressionFor,
  operatorWords,
  operatorsFor,
  parseConditions,
  ruleReturnHref,
  shortValue,
  type ArgumentCondition,
} from '../../utils/rule-page-draft';
import { ruleActionMeta, ruleActionLabel } from '../../utils/rule-actions';
import {
  approvalDestinations,
  joinWords,
} from '../../utils/approval-destinations';
import { formatCallDuration } from '../../utils/duration';
import { showToast } from '../../components/confirm-dialog';
import '../../components/code-rule-presets';
import '../../components/rule-call-preview';
import type { PreviewDraft } from '../../components/rule-call-preview';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { rulePageStyles } from './tool-rule-page.styles';

type Step = 'decision' | 'when' | 'who' | '';
type Mode = 'every' | 'conditions' | 'raw';
type PinnedCall = { id: string; args: Record<string, unknown> };
const actionNames: Record<RuleAction, string> = {
  allow: 'Allow',
  require_approval: 'Ask for approval',
  deny: 'Deny',
};
const actions: RuleAction[] = ['allow', 'require_approval', 'deny'];

function conditionFromCall(field: string, value: unknown): ArgumentCondition {
  const type =
    value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value;
  return {
    field,
    type,
    operator: value === '' ? 'empty' : '==',
    value: typeof value === 'string' ? value : JSON.stringify(value),
  };
}

@customElement('tool-rule-page')
export class ToolRulePage extends LitElement {
  static styles = rulePageStyles;
  @state() private tool: Tool | null = null;
  @state() private loadError = '';
  @state() private error: string | DuplicateAccessRuleError = '';
  @state() private back = '/console/tools';
  @state() private action: RuleAction = 'require_approval';
  @state() private step: Step = 'decision';
  @state() private mode: Mode = 'every';
  @state() private rows: ArgumentCondition[] = [];
  @state() private join: 'AND' | 'OR' = 'AND';
  @state() private raw = '';
  @state() private description = '';
  @state() private enabled = true;
  @state() private workflowId = '';
  @state() private workflows: ApprovalWorkflow[] = [];
  @state() private directory = new Map<string, string>();
  @state() private pinned: PinnedCall | null = null;
  @state() private calls: RecentToolCall[] = [];
  @state() private callMessage = '';
  @state() private position = 0;
  @state() private editing: AccessRule | null = null;
  @state() private wordsOpen = false;
  @state() private words = '';
  @state() private drafting = false;
  @state() private wordsError = '';
  @state() private exampleChecks: string[] = [];
  @state() private saving = false;
  @state() private showPresets = false;
  @state() private catalog: CatalogServer | null = null;
  private paths: SchemaPath[] = [];
  private originalExpression: string | null | undefined;
  private loadVersion = 0;
  private draftVersion = 0;
  private pinnedPrefill = false;
  private anchor: AccessRule | null = null;

  onAfterEnter(location: RouterLocation): void {
    void this.load(location);
  }

  disconnectedCallback(): void {
    this.loadVersion++;
    this.draftVersion++;
    super.disconnectedCallback();
  }

  private async load(location: RouterLocation): Promise<void> {
    const version = ++this.loadVersion;
    this.draftVersion++;
    this.tool = null;
    this.loadError = '';
    this.error = '';
    this.back = ruleReturnHref(location.searchParams);
    this.pinned = null;
    this.calls = [];
    this.callMessage = 'Loading recorded calls…';
    this.rows = [];
    this.join = 'AND';
    this.raw = '';
    this.catalog = null;
    this.pinnedPrefill = false;
    this.anchor = null;
    this.words = '';
    this.wordsError = '';
    this.exampleChecks = [];
    this.drafting = false;
    this.saving = false;
    const { source, tool: toolName, rule: id } = location.params;
    const approvalId = location.searchParams.get('from_approval');
    try {
      const profile = await getUserProfile();
      if (!hasPermission(profile.permissions, 'manage_tools'))
        throw new Error('You need permission to manage tools to edit a rule.');
      const [tools, workflows, server, request] = await Promise.all([
        getTools() as Promise<Tool[]>,
        getApprovalWorkflows(),
        ['builtin', 'agent'].includes(source) ? null : getMCPServer(source),
        approvalId ? getApprovalRequest(approvalId) : null,
      ]);
      if (version !== this.loadVersion) return;
      const targets = tools.filter(
        (t) =>
          t.name === toolName &&
          (t.source_id || t.source) === source &&
          (!request?.tool_configuration_id ||
            t.config_id === request.tool_configuration_id) &&
          (id === 'new' || t.access_rules?.some((r) => r.id === id))
      );
      const tool = targets.length === 1 ? targets[0] : null;
      // Rescans retain configured rows so their rules remain editable.
      if (!tool || (tool.missing_tool && !tool.config_id))
        throw new Error('This tool is unavailable.');
      if (server?.read_only || server?.is_shared)
        throw new Error('This server’s rules are read-only.');
      this.paths = schemaPaths(tool.schema);
      this.editing =
        id === 'new'
          ? null
          : tool.access_rules?.find((r) => r.id === id) || null;
      if (id !== 'new' && !this.editing)
        throw new Error('This rule no longer belongs to the tool.');
      this.workflows = workflows;
      const rule = this.editing;
      const sorted = [...(tool.access_rules || [])].sort(
        (a, b) => a.priority - b.priority || a.id.localeCompare(b.id)
      );
      tool.access_rules = sorted;
      this.position = rule
        ? sorted.findIndex((r) => r.id === rule.id)
        : sorted.length;
      this.action = rule?.action || 'require_approval';
      this.enabled = rule?.is_enabled ?? true;
      this.workflowId =
        rule?.approval_workflow_id ||
        tool.approval_workflow_id ||
        workflows.find((w) => w.is_default)?.id ||
        '';
      this.description = rule?.description || '';
      this.readExpression(
        rule?.condition_expression || '',
        rule?.condition_type
      );
      this.originalExpression = rule?.condition_expression;
      this.wordsOpen = location.searchParams.get('input') === 'words';
      this.step = this.wordsOpen ? 'when' : 'decision';
      this.showPresets = Boolean(tool.free_form_code && !rule);
      if (request && approvalId) {
        if (
          rule ||
          !approvalRuleHref(request) ||
          request.tool_name !== tool.name ||
          (isUnmatchedHookCall(request) &&
            (tool.source !== 'agent' || tool.missing_tool)) ||
          (request.tool_configuration_id
            ? request.tool_configuration_id !== tool.config_id
            : tools.filter(
                (t) =>
                  t.name === tool.name &&
                  (!request.server_name ||
                    t.source_name === request.server_name)
              ).length !== 1 ||
              (request.server_name && request.server_name !== tool.source_name))
        )
          throw new Error(
            'The original tool or call arguments are unavailable.'
          );
        const context = request.rule_context;
        if (
          ['tool_access_rule', 'rule_evaluation_error'].includes(
            context?.source
          )
        ) {
          this.anchor =
            sorted.find((r) => r.id === context.rule_id && r.is_enabled) ||
            null;
          if (
            !this.anchor ||
            (context.source === 'tool_access_rule' &&
              this.anchor.action !== 'require_approval')
          )
            throw new Error('The original approval rule has changed.');
          this.position = sorted.indexOf(this.anchor);
        }
        const args = withoutApprovalMetadata(request.tool_args);
        this.pinned = { id: approvalId, args };
        this.rows = Object.entries(args).map(([field, value]) =>
          conditionFromCall(field, value)
        );
        this.mode = this.rows.length ? 'conditions' : 'every';
        // Keys containing dots must be represented as literal map keys.
        if (Object.keys(args).some((k) => k.includes('.')))
          this.readExpression(
            Object.entries(args)
              .map(
                ([k, v]) =>
                  'args[' + JSON.stringify(k) + '] == ' + JSON.stringify(v)
              )
              .join(' && ')
          );
        this.workflowId = request.approval_workflow_id || this.workflowId;
        this.pinnedPrefill = true;
        this.step = 'when';
      }
      this.tool = tool;
      this.directory = new Map([
        [profile.id, profile.full_name || profile.username],
      ]);
      void this.loadDirectory(profile.permissions, version);
      if (tool.source_id)
        void getMcpServerCatalogEntry(tool.source_id)
          .then((c) => {
            if (version === this.loadVersion) this.catalog = c;
          })
          .catch(() => {});
      if (tool.missing_tool) {
        this.callMessage = 'This tool is no longer listed by its server.';
      } else if (tools.some((t) => t !== tool && t.name === tool.name)) {
        this.callMessage =
          'Recorded calls do not distinguish between tools with this name.';
      } else {
        try {
          const calls = await getRecentToolCalls(tool.name, { recorded: true });
          if (version === this.loadVersion) {
            this.calls = calls;
            this.callMessage = '';
          }
        } catch (error) {
          if (version === this.loadVersion)
            this.callMessage = (error as Error).message;
        }
      }
    } catch (error) {
      if (version === this.loadVersion) {
        this.tool = null;
        this.loadError = (error as Error).message;
      }
    }
  }

  private async loadDirectory(
    permissions: string[] | null | undefined,
    version: number
  ): Promise<void> {
    const moreUsers = this.workflows.some((w) =>
      w.approver_user_ids?.some((id) => !this.directory.has(id))
    );
    const moreTeams = this.workflows.some((w) => w.approver_team_ids?.length);
    const [users, teams] = await Promise.all([
      moreUsers && hasPermission(permissions, 'view_users')
        ? getUsers().catch(() => null)
        : null,
      moreTeams && hasPermission(permissions, 'view_teams')
        ? getTeams().catch(() => null)
        : null,
    ]);
    if (version !== this.loadVersion) return;
    const names = new Map(this.directory);
    for (const user of users?.users || [])
      names.set(
        user.id,
        user.full_name || user.username || 'Assigned approver'
      );
    for (const team of teams?.teams || []) names.set(team.id, team.name);
    this.directory = names;
  }
  private readExpression(expr: string, evaluator?: string): void {
    this.raw = expr;
    if (
      !expr ||
      expr.trim() === 'true' ||
      (evaluator === 'simple' && expr.trim().toLowerCase() === 'true')
    ) {
      this.mode = 'every';
      this.rows = [];
      return;
    }
    const parsed = parseConditions(expr, this.paths);
    if (parsed) {
      this.mode = 'conditions';
      this.rows = parsed.rows;
      this.join = parsed.join;
    } else {
      this.mode = 'raw';
      this.rows = [];
    }
  }
  private markChanged(): void {
    this.originalExpression = undefined;
    this.exampleChecks = [];
    this.wordsError = '';
    this.error = '';
    this.draftVersion++;
    this.drafting = false;
  }
  private get expression(): string | null {
    if (this.originalExpression !== undefined) return this.originalExpression;
    if (this.mode === 'every') return null;
    if (this.mode === 'raw') {
      if (!this.raw.trim())
        throw new Error('Enter an expression or choose Every call.');
      return this.raw.trim();
    }
    if (!this.rows.length)
      throw new Error('Add a condition or choose Every call.');
    return this.rows
      .map(expressionFor)
      .join(this.join === 'AND' ? ' && ' : ' || ');
  }
  private get draft(): PreviewDraft | null {
    try {
      return {
        action: this.action,
        condition_expression: this.expression,
        condition_type:
          this.editing && this.originalExpression !== undefined
            ? this.editing.condition_type
            : 'cel',
        is_enabled: this.enabled,
      };
    } catch {
      return null;
    }
  }
  private get workflow(): ApprovalWorkflow | undefined {
    return this.workflows.find((w) => w.id === this.workflowId);
  }
  private get whenWords(): string {
    if (this.mode === 'every') return 'Every call';
    if (this.mode === 'raw') return 'the custom expression matches';
    return (
      this.rows
        .map(conditionWords)
        .join(this.join === 'AND' ? ' and ' : ' or ') ||
      'an unfinished condition'
    );
  }
  private get sentence(): string {
    const tool = this.tool?.name || 'this tool';
    if (!this.enabled)
      return 'This rule is disabled and will be skipped for ' + tool + '.';
    const action =
      this.action === 'require_approval'
        ? 'Ask ' +
          (this.workflow?.name || 'the selected workflow') +
          ' to approve'
        : actionNames[this.action];
    return this.mode === 'every'
      ? action + ' every call to ' + tool + '.'
      : action + ' calls to ' + tool + ' when ' + this.whenWords + '.';
  }
  private get siblings(): AccessRule[] {
    return (this.tool?.access_rules || []).filter(
      (r) => r.id !== this.editing?.id
    );
  }
  private advance(to: Step): void {
    this.step = to;
    void this.updateComplete.then(() => {
      const el = this.renderRoot.querySelector<HTMLElement>(
        to ? '#' + to + '-toggle' : '#advanced-toggle'
      );
      el?.focus({ preventScroll: true });
    });
  }
  private choose(action: RuleAction): void {
    this.draftVersion++;
    this.drafting = false;
    this.action = action;
    this.exampleChecks = [];
    this.error = '';
    this.advance('when');
  }
  private next(): void {
    try {
      void this.expression;
    } catch (error) {
      this.error = (error as Error).message;
      return;
    }
    this.advance(this.action === 'require_approval' ? 'who' : '');
  }
  private emptyRow(): ArgumentCondition {
    return { field: '', type: 'string', operator: '==', value: '' };
  }
  private changeRow(index: number, patch: Partial<ArgumentCondition>): void {
    this.markChanged();
    this.pinnedPrefill = false;
    this.rows = this.rows.map((r, i) => (i === index ? { ...r, ...patch } : r));
  }
  private useChip(row: ArgumentCondition): void {
    this.markChanged();
    this.mode = 'conditions';
    this.step = 'when';
    this.rows = this.pinnedPrefill
      ? [row]
      : [...this.rows.filter((r) => r.field !== row.field), row];
    this.pinnedPrefill = false;
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>('.row:last-of-type input')
        ?.focus()
    );
  }
  private async draftWords(): Promise<void> {
    const tool = this.tool;
    if (!tool || !this.words.trim() || this.drafting) return;
    const version = ++this.draftVersion;
    this.drafting = true;
    this.wordsError = '';
    this.exampleChecks = [];
    try {
      const local = draftThreshold(
        this.words,
        tool.name,
        this.paths,
        this.catalog?.hints || [],
        this.catalog?.amounts || []
      );
      if (local) {
        this.originalExpression = undefined;
        this.mode = 'conditions';
        this.rows = local.rows;
        this.join = 'AND';
        this.action = local.action;
        const threshold = local.rows[local.rows.length - 1];
        const base = this.calls[0]?.arguments || {};
        const examples = [
          Number(threshold.value),
          Number(threshold.value) +
            (['<', '>='].includes(threshold.operator) ? -1 : 1),
        ];
        const checks = await Promise.all(
          examples.map(async (value) => {
            const args = JSON.parse(JSON.stringify(base));
            let parent = args;
            const path = threshold.field.split('.');
            for (const key of path.slice(0, -1)) {
              parent[key] = { ...parent[key] };
              parent = parent[key];
            }
            parent[path[path.length - 1]] = value;
            const result = await evaluatePolicy({
              name: tool.name,
              server: tool.source_name,
              args,
              draft_rule: this.draft,
            });
            const matched = result.checked_rules.some(
              (r) => r.id === 'draft-1' && r.matched && !r.error
            );
            if (result.checked_rules.some((r) => r.error))
              throw new Error('The example condition could not be evaluated.');
            return (
              threshold.field +
              ' ' +
              value +
              ' · ' +
              (matched ? 'matches' : 'does not match')
            );
          })
        );
        if (version === this.draftVersion) this.exampleChecks = checks;
      } else {
        if (!tool.source_id)
          throw new Error('Choose an argument to build this condition.');
        const result = await generatePolicy({
          prompt: this.words,
          scopeMcpServerName: tool.source_name,
          scopeToolName: tool.name,
        });
        if (version !== this.draftVersion) return;
        if (result.already?.length) throw new Error(result.already.join(' '));
        const proposed =
          result.changes?.flatMap((c) =>
            c.rules
              .filter((r) => r.new)
              .map((rule) => ({ rule, tool: c.tool, server: c.server }))
          ) || [];
        if (
          proposed.length !== 1 ||
          proposed[0].tool !== tool.name ||
          (proposed[0].server && proposed[0].server !== tool.source_name)
        )
          throw new Error(
            'The description must produce one rule for this tool.'
          );
        const rule = proposed[0].rule;
        if (
          !actions.includes(rule.action as RuleAction) ||
          (tool.free_form_code &&
            !['', 'true'].includes(rule.expression.trim()))
        )
          throw new Error(
            'Use an inspection preset for a code-dependent decision.'
          );
        const parsed = parseConditions(rule.expression, this.paths);
        if (!parsed && !['', 'true'].includes(rule.expression.trim()))
          throw new Error(
            'The proposed condition cannot be represented in the argument builder. Refine the description.'
          );
        this.originalExpression = undefined;
        this.readExpression(rule.expression);
        this.action = rule.action as RuleAction;
        if (rule.approval_workflow) {
          const workflow = this.workflows.find(
            (w) => w.name === rule.approval_workflow
          );
          this.workflowId = workflow?.id || '';
        }
        this.exampleChecks = (result.checks || []).map(
          (c: PolicyExampleCheck) => c.label + ' · ' + c.outcome_text
        );
      }
    } catch (error) {
      if (version === this.draftVersion)
        this.wordsError = (error as Error).message;
    } finally {
      if (version === this.draftVersion) this.drafting = false;
    }
  }
  private async save(): Promise<void> {
    const tool = this.tool;
    if (!tool || this.saving) return;
    const version = this.loadVersion;
    this.error = '';
    try {
      const expr = this.expression;
      if (this.action === 'require_approval' && !this.workflow)
        throw new Error('Choose an approval workflow.');
      this.saving = true;
      const payload = {
        action: this.action,
        condition_expression: expr,
        ...(this.editing && this.originalExpression !== undefined
          ? { condition_type: this.editing.condition_type }
          : {}),
        description: this.description.trim() || null,
        is_enabled: this.enabled,
        approval_workflow_id:
          this.action === 'require_approval' ? this.workflowId : null,
        expected_rule_ids: (tool.access_rules || []).map((r) => r.id),
        priority: this.position,
      };
      if (this.editing) await updateAccessRule(this.editing.id, payload);
      else {
        const anchor =
          this.siblings[this.position]?.id === this.anchor?.id
            ? this.anchor
            : null;
        if (!tool.config_id) {
          const config = await createToolConfiguration({
            account_id: '',
            tool_name: tool.name,
            upstream_name: tool.upstream_name,
            tool_source: tool.source,
            mcp_server_id: tool.source_id,
          });
          tool.config_id = config.id;
        }
        await createAccessRule(tool.config_id!, {
          ...payload,
          ...(anchor
            ? {
                before_approval_rule_id: anchor.id,
                before_rule_action: anchor.action,
              }
            : {}),
        });
      }
      if (version !== this.loadVersion || !this.isConnected) return;
      showToast('Rule saved.', 'success');
      Router.go(this.back);
    } catch (error) {
      if (version !== this.loadVersion) return;
      this.error =
        error instanceof DuplicateAccessRuleError
          ? error
          : (error as Error).message;
    } finally {
      if (version === this.loadVersion) this.saving = false;
    }
  }

  private block(
    id: Step,
    number: number,
    title: string,
    summary: string,
    body: TemplateResult
  ): TemplateResult {
    const open = this.step === id;
    return html`<section class="step ${open ? 'active' : ''}">
      <button
        type="button"
        class="step-toggle"
        id=${id + '-toggle'}
        aria-expanded=${open}
        aria-controls=${id + '-body'}
        @click=${() => (this.step = open ? '' : id)}
      >
        <span class="step-no" aria-hidden="true">${number}</span
        ><span class="step-name">${title}</span>
        ${!open ? html`<span class="summary">${summary}</span>` : nothing}<sl-icon
          class="chev"
          name=${open ? 'chevron-up' : 'chevron-down'}
        ></sl-icon>
      </button>
      <div class="step-body" id=${id + '-body'} ?hidden=${!open}>
        ${open ? body : nothing}
      </div>
    </section>`;
  }
  private renderDecision(): TemplateResult {
    return html`<div class="choices" aria-label="Decision">
        ${actions.map(
          (a) =>
            html`<button
              class="choice"
              aria-pressed=${this.action === a}
              @click=${() => this.choose(a)}
            >
              <sl-icon class=${a} name=${ruleActionMeta(a).icon}></sl-icon
              ><span>${actionNames[a]}</span>
            </button>`
        )}
      </div>
      ${
        this.tool?.free_form_code && !this.editing
          ? html`<details
                class="preset"
                ?open=${this.showPresets}
                @toggle=${(e: Event) => (this.showPresets = (e.target as HTMLDetailsElement).open)}
              >
                <summary>Code inspection presets</summary>
                <code-rule-presets
                  save-label="Save preset"
                  .toolName=${this.tool.name}
                  .serverId=${this.tool.source_id || ''}
                  @code-rules-added=${(event: Event) => {
                    if (
                      !this.isConnected ||
                      !(event.currentTarget as HTMLElement).isConnected
                    )
                      return;
                    showToast('Preset rules saved.', 'success');
                    Router.go(this.back);
                  }}
                ></code-rule-presets>
              </details>
              <p class="help">${CODE_RULE_GUIDANCE}</p>`
          : nothing
      }`;
  }
  private row(row: ArgumentCondition, i: number): TemplateResult {
    const field = this.paths.find((p) => p.path === row.field);
    const setField = (e: Event) => {
      const value = (e.target as HTMLInputElement).value;
      const path = this.paths.find((p) => p.path === value);
      this.changeRow(i, {
        field: value,
        type: path?.type || 'string',
        operator: '==',
        value: '',
      });
    };
    return html`<div class="row">
      <label
        >Argument
        ${
          this.paths.length
            ? html`<select
                aria-label=${'Argument ' + (i + 1)}
                @change=${setField}
              >
                ${!field ? html`<option value=${row.field} selected>${row.field || 'Choose an argument'}</option>` : nothing}
                ${this.paths.map((p) => html`<option value=${p.path} ?selected=${p.path === row.field}>${p.path} · ${p.type || 'value'}</option>`)}
              </select>`
            : html`<input
                aria-label="Argument name"
                .value=${live(row.field)}
                @input=${(e: Event) => this.changeRow(i, { field: (e.target as HTMLInputElement).value })}
              />`
        }</label
      >
      ${field?.description ? html`<p class="help">${field.description}</p>` : nothing}
      <div class="row-fields">
        <label
          >Operator<select
            aria-label=${'Operator ' + (i + 1)}
            @change=${(e: Event) => this.changeRow(i, { operator: (e.target as HTMLSelectElement).value })}
          >
            ${operatorsFor(row.type).map((op) => html`<option value=${op} ?selected=${op === row.operator}>${operatorWords[op]}</option>`)}
          </select></label
        >
        <label
          >Value${
            row.type === 'boolean'
              ? html`<select
                  aria-label=${'Value ' + (i + 1)}
                  @change=${(e: Event) => this.changeRow(i, { value: (e.target as HTMLSelectElement).value })}
                >
                  <option value="" ?selected=${!row.value}>Choose…</option>
                  ${['true', 'false'].map((v) => html`<option ?selected=${v === row.value}>${v}</option>`)}
                </select>`
              : html`<input
                  ?disabled=${row.operator === 'empty'}
                  aria-label=${'Value ' + (i + 1)}
                  .value=${live(row.value)}
                  placeholder=${row.operator === 'in' ? 'One, two, three' : row.type === 'object' ? 'JSON object' : 'Enter value'}
                  @input=${(e: Event) => this.changeRow(i, { value: (e.target as HTMLInputElement).value })}
                />`
          }</label
        >
      </div>
      ${
        row.value.length > 80 && row.type === 'string'
          ? html`<div class="chips">
              <span class="help"
                >${row.value.length.toLocaleString()} characters</span
              >
              <button
                class="chip"
                @click=${() => this.changeRow(i, { operator: 'startsWith', value: row.value.slice(0, 40) })}
              >
                Starts with first 40
              </button>
              <button
                class="chip"
                @click=${() => this.changeRow(i, { operator: 'contains', value: row.value.slice(0, 40) })}
              >
                Contains first 40
              </button>
            </div>`
          : nothing
      }
      ${field?.suggestions.length ? html`<div class="chips">${field.suggestions.slice(0, 6).map((v) => html`<button class="chip" @click=${() => this.changeRow(i, { value: v })}>${shortValue(v)}</button>`)}</div>` : nothing}
      ${
        this.rows.length > 1
          ? html`<button
              class="link"
              aria-label=${'Remove condition ' + (i + 1)}
              @click=${() => {
                this.markChanged();
                this.rows = this.rows.filter((_, index) => index !== i);
                this.pinnedPrefill = false;
              }}
            >
              Remove condition
            </button>`
          : nothing
      }
    </div>`;
  }
  private renderWhen(): TemplateResult {
    return html`<div class="options">
        <button
          class="option"
          aria-pressed=${this.mode === 'every'}
          @click=${() => {
            this.markChanged();
            this.mode = 'every';
            this.next();
          }}
        >
          Every call
        </button>
        <button
          class="option"
          aria-pressed=${this.mode === 'conditions'}
          @click=${() => {
            this.markChanged();
            this.mode = 'conditions';
            if (!this.rows.length) this.rows = [this.emptyRow()];
          }}
        >
          Match arguments
        </button>
      </div>
      ${
        this.mode === 'conditions'
          ? html`
              ${
                this.rows.length > 1
                  ? html`<label
                      >Match<select
                        @change=${(e: Event) => {
                          this.markChanged();
                          this.join = (e.target as HTMLSelectElement).value as
                            'AND' | 'OR';
                        }}
                      >
                        <option value="AND" ?selected=${this.join === 'AND'}>
                          All conditions
                        </option>
                        <option value="OR" ?selected=${this.join === 'OR'}>
                          Any condition
                        </option>
                      </select></label
                    >`
                  : nothing
              }
              ${this.rows.map((r, i) => this.row(r, i))}
              <button
                class="link"
                @click=${() => {
                  this.markChanged();
                  this.rows = [...this.rows, this.emptyRow()];
                  this.pinnedPrefill = false;
                }}
              >
                + Add condition
              </button>
            `
          : this.mode === 'raw'
            ? html`<p class="help">The custom expression is in Advanced.</p>`
            : nothing
      }
      <div class="words">
        <button
          class="link"
          aria-expanded=${this.wordsOpen}
          @click=${() => (this.wordsOpen = !this.wordsOpen)}
        >
          Describe it in words instead
        </button>
        ${
          this.wordsOpen
            ? html`<label
                  >What should happen?<textarea
                    .value=${live(this.words)}
                    @input=${(e: Event) => {
                      this.words = (e.target as HTMLTextAreaElement).value;
                      this.draftVersion++;
                      this.drafting = false;
                      this.wordsError = '';
                    }}
                  ></textarea>
                </label>
                <button
                  class="small"
                  ?disabled=${!this.words.trim() || this.drafting}
                  @click=${this.draftWords}
                >
                  ${this.drafting ? 'Drafting…' : 'Draft condition'}
                </button>
                ${this.wordsError ? html`<p role="alert">${this.wordsError}</p>` : nothing}`
            : nothing
        }
      </div>
      ${this.exampleChecks.length ? html`<div class="actions"><strong>Example checks</strong>${this.exampleChecks.map((c) => html`<span class="help">${c}</span>`)}</div>` : nothing}
      ${this.mode !== 'every' ? html`<div class="actions"><button class="small" @click=${this.next}>Use condition${this.rows.length > 1 ? 's' : ''}</button></div>` : nothing}`;
  }
  private workflowFacts(w: ApprovalWorkflow): {
    people: string;
    channel: string;
    limit: string;
  } {
    const people = (w.approver_user_ids || []).map(
      (id) => this.directory.get(id) || 'Assigned approver'
    );
    const teams = (w.approver_team_ids || []).map(
      (id) => this.directory.get(id) || 'Assigned team'
    );
    const destinations = approvalDestinations(w);
    if (w.approval_type === 'webhook' && !destinations.includes('a webhook'))
      destinations.push('a webhook');
    return {
      people:
        w.approval_mode === 'ai_driven'
          ? 'AI reviewer'
          : joinWords([...people, ...teams]) ||
            w.user ||
            'Eligible account approvers',
      channel: joinWords(destinations) + (w.channel ? ' · ' + w.channel : ''),
      limit: w.timeout_seconds
        ? formatCallDuration(w.timeout_seconds * 1000)
        : 'Workflow default',
    };
  }
  private renderWho(): TemplateResult {
    const facts = this.workflow ? this.workflowFacts(this.workflow) : null;
    return html`<label
        >Approval workflow<select
          @change=${(e: Event) => {
            this.workflowId = (e.target as HTMLSelectElement).value;
            this.error = '';
          }}
        >
          <option value="" ?selected=${!this.workflowId}>
            Choose a workflow
          </option>
          ${this.workflows.map((w) => html`<option value=${w.id} ?selected=${w.id === this.workflowId}>${w.name}</option>`)}
        </select></label
      >
      ${
        facts
          ? html`<dl class="workflow-facts">
              <dt>Who</dt>
              <dd>${facts.people}</dd>
              <dt>Channel</dt>
              <dd>${facts.channel}</dd>
              <dt>Time limit</dt>
              <dd>${facts.limit}</dd>
            </dl>`
          : nothing
      }
      <div class="actions">
        <button
          class="small"
          ?disabled=${!facts}
          @click=${() => this.advance('')}
        >
          Use workflow
        </button>
        <a target="_blank" rel="noopener" href="/console/tools?tab=workflows"
          >Manage workflows ↗</a
        >
      </div>`;
  }
  private renderPinned(call: PinnedCall): TemplateResult {
    const chips: ArgumentCondition[] = [];
    const visit = (args: Record<string, unknown>, prefix = '') => {
      for (const [key, value] of Object.entries(args)) {
        if (key.includes('.')) continue;
        const field = prefix + key;
        if (
          value &&
          typeof value === 'object' &&
          !Array.isArray(value) &&
          Object.keys(value).length
        )
          visit(value as Record<string, unknown>, field + '.');
        else chips.push(conditionFromCall(field, value));
      }
    };
    visit(call.args);
    return html`<section class="panel pinned">
      <div class="pinned-header">
        <sl-icon name="pin-angle"></sl-icon>
        <h3>Call from approval</h3>
        <a
          href=${'/console/approval/' + encodeURIComponent(call.id)}
          target="_blank"
          rel="noopener"
          >Open call ↗</a
        >
      </div>
      <p class="sub">Pick a value to start a condition.</p>
      <div class="chips">
        ${chips.map((c) => html`<button class="chip" @click=${() => this.useChip(c)} title=${c.field + ' · ' + c.value.length + ' characters'}><b>${c.field}</b><span>${shortValue(c.value, 26)}${c.value.length > 80 ? ' (' + c.value.length.toLocaleString() + ' chars)' : ''}</span></button>`)}
      </div>
    </section>`;
  }
  private move(index: number, keyboardDirection?: 'earlier' | 'later'): void {
    this.position = Math.max(0, Math.min(index, this.siblings.length));
    this.error = '';
    if (keyboardDirection)
      void this.updateComplete.then(() => {
        const available = this.renderRoot.querySelectorAll<HTMLButtonElement>(
          '.current .move:not(:disabled)'
        );
        const next =
          [...available].find((button) =>
            button.getAttribute('aria-label')?.endsWith(keyboardDirection)
          ) || available[0];
        next?.focus();
      });
  }
  private orderLabel(rule: AccessRule): string {
    const action = ruleActionLabel(rule.action);
    if (rule.description) return action + ' · ' + rule.description;
    if (
      !rule.condition_expression ||
      rule.condition_expression.trim().toLowerCase() === 'true'
    )
      return action + ' · Every call';
    const parsed = parseConditions(rule.condition_expression, this.paths);
    return (
      action +
      ' · ' +
      (parsed
        ? parsed.rows
            .map(conditionWords)
            .join(parsed.join === 'AND' ? ' and ' : ' or ')
        : 'Custom expression')
    );
  }
  private renderOrder(): TemplateResult {
    const order: (AccessRule | null)[] = [...this.siblings];
    order.splice(this.position, 0, null);
    return html`<section class="panel">
      <h3>Rule order</h3>
      <p class="sub">First match wins. Drop before a rule or use the arrows.</p>
      <ol class="order">
        ${order.map(
          (r, index) =>
            html`<li
              class=${r ? '' : 'current'}
              draggable=${r ? 'false' : 'true'}
              @dragstart=${(e: DragEvent) => {
                if (!r)
                  e.dataTransfer?.setData('application/x-tool-rule', 'draft');
              }}
              @dragover=${(e: DragEvent) => {
                if (e.dataTransfer?.types.includes('application/x-tool-rule'))
                  e.preventDefault();
              }}
              @drop=${(e: DragEvent) => {
                if (
                  e.dataTransfer?.getData('application/x-tool-rule') === 'draft'
                ) {
                  e.preventDefault();
                  this.move(index > this.position ? index - 1 : index);
                }
              }}
            >
              <span class="position">${index + 1}.</span
              ><sl-icon
                class=${r?.action || this.action}
                name=${ruleActionMeta(r?.action || this.action).icon}
              ></sl-icon>
              <span class="rule-label" title=${r?.condition_expression || ''}
                >${r ? this.orderLabel(r) : 'This rule · ' + actionNames[this.action]}${r && !r.is_enabled ? ' (disabled)' : ''}</span
              >
              ${!r ? html`<button class="move" aria-label="Move this rule earlier" ?disabled=${index === 0} @click=${() => this.move(index - 1, 'earlier')}>↑</button><button class="move" aria-label="Move this rule later" ?disabled=${index === order.length - 1} @click=${() => this.move(index + 1, 'later')}>↓</button>` : nothing}
            </li>`
        )}
      </ol>
    </section>`;
  }
  private renderAdvanced(): TemplateResult {
    let expression = '';
    try {
      expression = this.expression || '';
    } catch {}
    return html`<details class="advanced">
      <summary id="advanced-toggle">
        <sl-icon name="sliders"></sl-icon>Advanced<sl-icon
          class="chev"
          name="chevron-down"
        ></sl-icon>
      </summary>
      <div class="step-body">
        <label
          >Raw expression<textarea
            spellcheck="false"
            .value=${live(this.mode === 'raw' ? this.raw : expression)}
            @input=${(e: Event) => {
              this.markChanged();
              this.raw = (e.target as HTMLTextAreaElement).value;
              this.mode = 'raw';
            }}
          ></textarea>
        </label>
        ${
          this.mode === 'raw'
            ? html`<button
                class="small"
                @click=${() => {
                  this.readExpression(this.raw);
                  if (this.mode === 'raw')
                    this.error =
                      'This expression uses operations outside the argument builder.';
                  else {
                    this.error = '';
                    this.step = 'when';
                  }
                }}
              >
                Open in argument builder
              </button>`
            : nothing
        }
        <label
          >${this.action === 'deny' ? 'Denial message' : 'Description'}<input
            .value=${live(this.description)}
            @input=${(e: Event) => (this.description = (e.target as HTMLInputElement).value)}
        /></label>
        <label class="check"
          ><input
            type="checkbox"
            .checked=${this.enabled}
            @change=${(e: Event) => (this.enabled = (e.target as HTMLInputElement).checked)}
          />Rule enabled</label
        >
        <div>
          <strong>Redaction</strong>
          <p class="sub">
            Sensitive data policies control which argument values are retained.
            <a
              href="/console/policies?tab=sensitive-data"
              target="_blank"
              rel="noopener"
              >Open redaction settings ↗</a
            >
          </p>
        </div>
      </div>
    </details>`;
  }
  render() {
    const backLabel = this.back.startsWith('/console/approval/')
      ? 'Back to approval'
      : this.back.startsWith('/console/approvals')
        ? 'Back to approvals'
        : this.back.startsWith('/console/policies')
          ? 'Back to policies'
          : 'Back to tools';
    const nav = html`<nav>
      <a href=${this.back}>← ${backLabel}</a
      >${this.tool ? html`<span aria-hidden="true">/</span><span>${this.tool.source_name}</span>` : nothing}
    </nav>`;
    if (!this.tool)
      return html`<div class="page">
        ${nav}
        <p role=${this.loadError ? 'alert' : 'status'}>
          ${this.loadError || 'Loading rule editor…'}
        </p>
      </div>`;
    const tool = this.tool;
    const workflow = this.workflow;
    return html`<div class="page">
      ${nav}
      <header>
        <h1>${this.editing ? 'Edit rule' : 'Add rule'}</h1>
        <p class="tool-heading">
          <code>${tool.name}</code
          >${tool.description ? ' · ' + shortValue(tool.description.split('\n')[0], 100) : ''}
        </p>
      </header>
      <div class="workspace">
        <div class="editor">
          ${this.block('decision', 1, 'Decision', actionNames[this.action], this.renderDecision())}
          ${this.block('when', 2, 'When', this.whenWords, this.renderWhen())}
          ${this.action === 'require_approval' ? this.block('who', 3, 'Who decides', workflow ? workflow.name + ' · ' + this.workflowFacts(workflow).limit : 'Choose a workflow', this.renderWho()) : nothing}
          ${this.renderAdvanced()}
        </div>
        <aside class="rail" aria-label="Rule preview">
          ${this.pinned ? this.renderPinned(this.pinned) : nothing}
          <section class="panel sentence-panel">
            <span class="eyeline">Rule in words</span>
            <p class="sentence">${this.sentence}</p>
          </section>
          <section class="panel">
            <rule-call-preview
              .toolName=${tool.name}
              .server=${tool.source === 'mcp' ? tool.source_name : tool.source}
              .configId=${tool.config_id || ''}
              .ruleId=${this.editing?.id || ''}
              .position=${this.position}
              .draft=${this.draft}
              .calls=${this.calls}
              .rules=${this.siblings}
              .unavailable=${this.callMessage}
            ></rule-call-preview>
          </section>
          ${this.renderOrder()}
        </aside>
      </div>
      <footer class="savebar">
        ${this.error ? html`<p role="alert">${this.error instanceof DuplicateAccessRuleError ? html`${this.error.message} <a href=${this.error.href}>Open existing rule</a>` : this.error}</p>` : nothing}
        <div class="save-inner">
          <span class="save-copy">${this.sentence}</span
          ><a class="secondary" href=${this.back}>Cancel</a>
          <button
            class="primary"
            ?disabled=${this.saving || this.drafting}
            @click=${this.save}
          >
            ${this.saving ? 'Saving…' : 'Save rule'}
          </button>
        </div>
      </footer>
    </div>`;
  }
}
