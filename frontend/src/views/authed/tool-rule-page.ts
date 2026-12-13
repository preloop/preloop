import { LitElement, html, nothing, type TemplateResult } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { live } from 'lit/directives/live.js';
import { repeat } from 'lit/directives/repeat.js';
import { Router, type RouterLocation } from '../../router';
import {
  createAccessRule,
  createToolConfiguration,
  updateAccessRule,
  createModelIORule,
  getTools,
  getApprovalWorkflows,
  getMCPServers,
  getApprovalRequest,
  getUserProfile,
  getUsers,
  getTeams,
  getRecentToolCalls,
  getAccountGovernanceDefaults,
  listModelIORules,
  generatePolicy,
  evaluatePolicy,
  type AccessRule,
  type RecentToolCall,
  type ModelIORule,
} from '../../api';
import type { Tool, ApprovalWorkflow } from '../../components/tool-card';
import type { McpDefault } from '../../types';
import { hasPermission } from '../../permissions';
import {
  approvalRuleHref,
  isUnmatchedHookCall,
} from '../../utils/approval-question';
import { withoutApprovalMetadata } from '../../utils/approval-identity';
import { CODE_RULE_GUIDANCE } from '../../utils/rule-words';
import {
  draftThreshold,
  expressionFor,
  operatorWords,
  operatorsFor,
  ruleReturnHref,
  shortValue,
  type ArgumentCondition,
} from '../../utils/rule-page-draft';
import { ruleActionLabel, ruleActionMeta } from '../../utils/rule-actions';
import {
  approvalDestinations,
  joinWords,
} from '../../utils/approval-destinations';
import { formatCallDuration } from '../../utils/duration';
import { showToast } from '../../components/confirm-dialog';
import '../../components/code-rule-presets';
import '../../components/policy-simulator';
import '../../components/rule-call-preview';
import { ruleWords } from '../../components/tool-rule-ladder';
import { transitionRules } from '../../utils/rule-motion';
import {
  MODEL_IO_PRESETS,
  conditionTypeFor,
} from '../../utils/model-rule-options';
import {
  steps,
  initialDraft,
  toolKey,
  sharedPaths,
  classSelection,
  expressionForDraft,
  isToolDecision,
  type Step,
  type Mode,
  type Target,
  type RuleDraft,
  type Decision,
} from '../../utils/rule-journey';
import { rulePageStyles } from './tool-rule-page.styles';

const titles: Record<Step, string> = {
  scope: 'What does this rule govern?',
  when: 'When should it apply?',
  decision: 'What happens?',
  check: 'Check your rule',
};
const targets: Record<Target, string> = {
  tool: 'Tools',
  'model.request': 'Model requests',
  'model.response': 'Model responses',
};
const modes: Record<Mode, string> = {
  every: 'Every call',
  conditions: 'Conditions',
  words: 'Describe in words',
  call: 'From a past call',
  expression: 'Expression',
};
const toggle = (keys: string[], key: string): string[] =>
  keys.includes(key) ? keys.filter((k) => k !== key) : [...keys, key];
const valueOf = (event: Event): string =>
  (event.target as HTMLInputElement).value;
const serverName = (t: Tool): string =>
  t.source === 'agent' ? 'Native tools' : t.source_name || 'Built-in';
const apiServer = (t: Tool): string =>
  t.source === 'mcp' ? t.source_name : 'builtin';
const stepFrom = (params: URLSearchParams): Step | undefined =>
  steps.find((step) => step === params.get('step'));

@customElement('tool-rule-page')
export class ToolRulePage extends LitElement {
  static styles = rulePageStyles;
  @state() private draft = initialDraft();
  @state() private step: Step = 'scope';
  @state() private ready = false;
  @state() private error = '';
  @state() private saving = false;
  @state() private busy = false;
  @state() private search = '';
  @state() private server = '';
  @state() private directory = new Map<string, string>();
  @state() private calls = new Map<string, RecentToolCall[]>();
  @state() private callErrors = new Map<string, string>();
  @state() private groupPage = 0;
  private inventory: Tool[] = [];
  private byKey = new Map<string, Tool>();
  private workflows: ApprovalWorkflow[] = [];
  private models: ModelIORule[] = [];
  private canTools = false;
  private canModels = false;
  private mcpDefault: McpDefault | null = null;
  private nativeDefault: boolean | null = null;
  private back = '/console/tools';
  private editing?: AccessRule;
  private anchor?: AccessRule;
  private pinned?: RecentToolCall;
  private duplicateNames = new Set<string>();
  private loadingCalls = new Set<string>();
  private loadVersion = 0;
  private proposalVersion = 0;
  private session = '';
  private storageKey = '';
  private storageWarning = '';
  private params = new URLSearchParams();

  onAfterEnter(location: RouterLocation): void {
    this.params = location.searchParams;
    const session =
      this.params.get('draft') || this.params.get('from_approval') || '';
    const step = stepFrom(this.params);
    if (this.ready && this.session === session) {
      void this.changeStep(step || (this.pinned ? 'decision' : 'scope'));
      return;
    }
    this.session = session;
    void this.load();
  }

  disconnectedCallback(): void {
    this.loadVersion++;
    this.proposalVersion++;
    super.disconnectedCallback();
  }

  private async load(): Promise<void> {
    const version = ++this.loadVersion;
    this.ready = false;
    this.error = '';
    this.pinned = undefined;
    this.anchor = undefined;
    this.editing = undefined;
    this.calls = new Map();
    this.callErrors = new Map();
    this.loadingCalls.clear();
    const params = this.params;
    const approvalId = params.get('from_approval');
    const name = params.get('tool');
    const ruleId = params.get('rule');
    this.back = approvalId ? '/console/approvals' : ruleReturnHref(params);
    try {
      const profile = await getUserProfile();
      if (version !== this.loadVersion) return;
      this.canTools = hasPermission(profile.permissions, 'manage_tools');
      this.canModels =
        hasPermission(profile.permissions, 'manage_policies') &&
        hasPermission(profile.permissions, 'view_policies');
      if (!this.canTools && (name || approvalId || !this.canModels))
        throw new Error('You do not have permission to edit these rules.');
      const [tools, servers, flows, defaults, request, models] =
        await Promise.all([
          this.canTools ? (getTools() as Promise<Tool[]>) : [],
          this.canTools ? getMCPServers() : [],
          getApprovalWorkflows(),
          this.canTools
            ? getAccountGovernanceDefaults().catch(() => null)
            : null,
          approvalId ? getApprovalRequest(approvalId) : null,
          this.canModels && !ruleId && !approvalId ? listModelIORules() : [],
        ]);
      if (version !== this.loadVersion) return;
      this.workflows = flows;
      this.models = models;
      this.mcpDefault = defaults?.mcp_default ?? null;
      this.nativeDefault = defaults
        ? defaults.defaults.native_tool_approvals !== 'off'
        : null;
      this.directory = new Map([[profile.id, 'You']]);
      void this.loadDirectory(profile.permissions, version);
      const seen = new Set<string>();
      this.duplicateNames.clear();
      for (const tool of tools) {
        if (seen.has(tool.name)) this.duplicateNames.add(tool.name);
        seen.add(tool.name);
      }
      const writable = new Set(
        servers.filter((s) => !s.is_shared && !s.read_only).map((s) => s.id)
      );
      this.inventory = tools.filter(
        (t) =>
          !t.missing_tool &&
          !t.shadowed &&
          t.is_supported !== false &&
          (t.source !== 'mcp' || writable.has(t.source_id))
      );
      this.byKey = new Map(this.inventory.map((t) => [toolKey(t), t]));
      const matches = this.inventory.filter((t) =>
        request
          ? t.name === request.tool_name &&
            (!isUnmatchedHookCall(request) || t.source === 'agent') &&
            (request.tool_configuration_id
              ? t.config_id === request.tool_configuration_id
              : !request.server_name || t.source_name === request.server_name)
          : t.name === name &&
            (t.source_id || t.source) === params.get('source')
      );
      const tool = matches.length === 1 ? matches[0] : undefined;
      if ((name || approvalId || ruleId) && !tool)
        throw new Error('The original tool is unavailable or read-only.');
      this.editing = tool?.access_rules?.find((r) => r.id === ruleId);
      if (ruleId && !this.editing)
        throw new Error('The rule is no longer available.');
      const draft = initialDraft(tool, this.editing);
      if (!this.canTools) draft.target = 'model.request';
      if (request) {
        if (!approvalRuleHref(request))
          throw new Error('The original arguments are unavailable.');
        const context = request.rule_context;
        if (
          context?.source === 'tool_access_rule' ||
          context?.source === 'rule_evaluation_error'
        ) {
          this.anchor = tool?.access_rules?.find(
            (r) => r.id === context.rule_id && r.is_enabled
          );
          if (
            !this.anchor ||
            (context.source === 'tool_access_rule' &&
              this.anchor.action !== 'require_approval')
          )
            throw new Error('The original approval rule has changed.');
        }
        this.pinned = {
          arguments: withoutApprovalMetadata(request.tool_args),
          event_id: 'approval',
        };
        draft.callId = 'approval';
        draft.fields = Object.keys(this.pinned.arguments);
        draft.mode = draft.fields.length ? 'call' : 'every';
        draft.workflow = request.approval_workflow_id || draft.workflow;
        draft.reached = 2;
      }
      draft.workflow ||= flows.find((w) => w.is_default)?.id || '';
      this.storageKey = [
        'preloop.rule',
        profile.account_id,
        profile.id,
        this.session,
        tool && toolKey(tool),
        ruleId,
      ].join(':');
      let saved: RuleDraft | undefined;
      try {
        const raw = sessionStorage.getItem(this.storageKey);
        if (raw) saved = JSON.parse(raw);
      } catch {
        this.storageWarning = 'Draft recovery is unavailable in this tab.';
      }
      this.draft = saved || draft;
      this.groupPage = 0;
      this.step =
        stepFrom(params) || (request ? 'decision' : tool ? 'when' : 'scope');
      this.ready = true;
      this.persist();
      this.fetchCalls();
      await this.updateComplete;
      this.focusStep();
      window.dispatchEvent(
        new CustomEvent('rule-page-mounted', {
          detail: this.renderRoot.querySelector('main'),
        })
      );
    } catch (error) {
      if (version === this.loadVersion) this.error = (error as Error).message;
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
      if (!names.has(user.id))
        names.set(
          user.id,
          user.full_name || user.username || 'Assigned approver'
        );
    for (const team of teams?.teams || []) names.set(team.id, team.name);
    this.directory = names;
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
        w.approval_type === 'ai_driven'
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
  private get tools(): Tool[] {
    return this.draft.keys.flatMap((key) => this.byKey.get(key) || []);
  }
  private get paths() {
    return sharedPaths(this.tools);
  }
  private get model(): boolean {
    return this.draft.target !== 'tool';
  }
  private get workflow(): ApprovalWorkflow | undefined {
    return this.workflows.find((w) => w.id === this.draft.workflow);
  }
  private get groups(): Tool[] {
    return this.tools.slice(this.groupPage * 3, this.groupPage * 3 + 3);
  }
  private samples(tool: Tool): RecentToolCall[] {
    const calls = this.calls.get(toolKey(tool)) || [];
    return this.pinned ? [this.pinned, ...calls] : calls;
  }
  private get call(): RecentToolCall | undefined {
    const tool = this.tools[0];
    return tool && this.draft.callId
      ? this.samples(tool).find((c) => c.event_id === this.draft.callId)
      : undefined;
  }
  private fetchCalls(): void {
    if (this.model || this.step === 'scope') return;
    const version = this.loadVersion;
    for (const tool of this.groups) {
      const key = toolKey(tool);
      if (this.calls.has(key) || this.loadingCalls.has(key)) continue;
      if (this.duplicateNames.has(tool.name)) {
        this.callErrors = new Map(this.callErrors).set(
          key,
          'Recorded calls cannot distinguish tools with this name.'
        );
        continue;
      }
      this.loadingCalls.add(key);
      void getRecentToolCalls(tool.name, { recorded: true })
        .then((calls) => {
          if (version === this.loadVersion)
            this.calls = new Map(this.calls).set(key, calls);
        })
        .catch((error) => {
          if (version === this.loadVersion)
            this.callErrors = new Map(this.callErrors).set(key, error.message);
        })
        .finally(() => this.loadingCalls.delete(key));
    }
  }
  private persist(): void {
    try {
      sessionStorage.setItem(this.storageKey, JSON.stringify(this.draft));
    } catch {
      this.storageWarning =
        'This browser cannot restore your draft after reload.';
    }
  }
  private patch(change: Partial<RuleDraft>): void {
    if (this.saving) return;
    this.error = '';
    this.proposalVersion++;
    this.busy = false;
    if (change.keys) this.groupPage = 0;
    this.draft = { ...this.draft, ...change };
    this.persist();
  }
  private get expression(): string | null {
    return expressionForDraft(this.draft, this.tools, this.call);
  }
  private problem(step: Step): string {
    const d = this.draft;
    if (step === 'scope') {
      if (this.model)
        return this.canModels && !this.editing && !this.pinned
          ? ''
          : 'Model rules are unavailable.';
      if (!this.canTools || !d.keys.length) return 'Choose at least one tool.';
      if (this.tools.length !== d.keys.length)
        return 'A selected tool is unavailable. Clear the selection and choose again.';
    }
    if (step === 'when') {
      if (this.model && d.modelMode === 'conditions') {
        const missing = (['pii', 'injection', 'moderation'] as const).find(
          (name) => d.modelExpression.includes(name + '.') && !d.detectors[name]
        );
        if (missing)
          return 'Enable the ' + missing + ' detector used by this condition.';
        if (
          d.modelExpression.includes(
            d.target === 'model.request' ? 'response.text' : 'request.text'
          )
        )
          return 'Choose a condition for this model target.';
      }
      if (
        !this.model &&
        this.tools.some((t) => t.free_form_code) &&
        !this.editing &&
        !['every', 'call'].includes(d.mode)
      )
        return 'Use a code inspection preset or choose Every call.';
      try {
        if ((this.expression?.length || 0) > 10000)
          return 'Shorten the expression to 10,000 characters.';
      } catch (error) {
        return (error as Error).message;
      }
    }
    if (step === 'decision') {
      if (!this.model && !isToolDecision(d.action))
        return 'Choose a decision for tool calls.';
      if (d.action === 'require_approval' && !this.workflow)
        return 'Choose an approval workflow.';
      if (
        d.action === 'redact' &&
        (d.modelMode === 'every' || !d.detectors.pii)
      )
        return 'Redaction requires a personal data condition.';
    }
    if (step === 'check' && this.model) {
      if (!d.modelId.trim()) return 'Enter a rule ID.';
      if (this.models.some((m) => m.id === d.modelId.trim()))
        return 'This rule ID is already in use.';
    }
    return '';
  }
  private get invalid(): Step | undefined {
    return steps.find((step) => this.problem(step));
  }
  private navigate(step: Step): void {
    if (this.step === step || this.saving) return;
    const params = new URLSearchParams(this.params);
    params.set('step', step);
    Router.go('/console/rule-editor?' + params);
  }
  private focusStep(): void {
    const heading = this.renderRoot.querySelector('h2');
    heading?.focus({ preventScroll: true });
    this.renderRoot
      .querySelector('main')
      ?.scrollIntoView({ block: 'start', behavior: 'instant' });
  }
  private parts(): Record<string, HTMLElement> {
    return Object.fromEntries(
      [...this.renderRoot.querySelectorAll<HTMLElement>('[data-motion]')].map(
        (el) => [el.dataset.motion!, el]
      )
    );
  }
  private async changeStep(step: Step): Promise<void> {
    await transitionRules(this.parts(), async () => {
      this.step = step;
      this.patch({
        reached: Math.max(this.draft.reached, steps.indexOf(step)),
      });
      this.fetchCalls();
      await this.updateComplete;
      this.focusStep();
      return this.parts();
    });
  }
  private next(): void {
    const index = steps.indexOf(this.step);
    const invalid = this.invalid;
    if (invalid && steps.indexOf(invalid) <= index) {
      if (invalid !== this.step) this.navigate(invalid);
      else this.error = this.problem(invalid);
      return;
    }
    if (this.step === 'check') void this.save();
    else this.navigate(steps[index + 1]);
  }
  private changeRow(index: number, change: Partial<ArgumentCondition>): void {
    this.patch({
      rows: this.draft.rows.map((row, i) =>
        i === index ? { ...row, ...change } : row
      ),
    });
  }
  private addRow(): void {
    const path = this.paths[0];
    this.patch({
      rows: [
        ...this.draft.rows,
        {
          field: path?.path || '',
          operator: '==',
          type: path?.type || 'string',
          value: '',
        },
      ],
    });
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
        this.draft.rows.length > 1
          ? html`<button
              class="link"
              aria-label=${'Remove condition ' + (i + 1)}
              @click=${() => {
                this.patch({
                  rows: this.draft.rows.filter((_, index) => index !== i),
                });
              }}
            >
              Remove condition
            </button>`
          : nothing
      }
    </div>`;
  }
  private async propose(): Promise<void> {
    const d = this.draft;
    const tool = this.tools[0];
    if (!tool || this.busy || !d.words.trim()) return;
    const version = ++this.proposalVersion;
    this.busy = true;
    this.error = '';
    try {
      const threshold = draftThreshold(d.words, tool.name, this.paths, [], []);
      const proposalScope = JSON.stringify(d.keys);
      if (threshold) {
        const proposed = threshold.rows.map(expressionFor).join(' && ');
        const field = threshold.rows[threshold.rows.length - 1];
        const amount = Number(field.value);
        const checks = await Promise.all(
          [
            amount,
            amount + (['<', '>='].includes(field.operator) ? -1 : 1),
          ].map(async (value) => {
            const args = field.field
              .split('.')
              .reduceRight<unknown>((leaf, key) => ({ [key]: leaf }), value);
            const result = await evaluatePolicy({
              name: tool.name,
              server: apiServer(tool),
              args,
              draft_rule: {
                action: threshold.action,
                condition_expression: proposed,
                condition_type: 'auto',
              },
            });
            const rule = result.checked_rules.find((r) => r.id === 'draft-1');
            if (!rule || rule.error)
              throw new Error('The example condition could not be evaluated.');
            return (
              field.field +
              ' ' +
              value +
              ' · ' +
              (rule.matched ? 'matches' : 'does not match')
            );
          })
        );
        if (version === this.proposalVersion)
          this.patch({
            proposed,
            proposalScope,
            checks,
            action: threshold.action,
          });
        return;
      }
      if (tool.source !== 'mcp' || this.tools.length > 1)
        throw new Error('Use the condition builder for this scope.');
      const result = await generatePolicy({
        prompt: d.words,
        scopeMcpServerName: tool.source_name,
        scopeToolName: tool.name,
        includeCurrentConfig: true,
      });
      if (version !== this.proposalVersion) return;
      const changes =
        result.changes?.flatMap((c) =>
          c.rules
            .filter((r) => r.new)
            .map((rule) => ({ rule, tool: c.tool, server: c.server }))
        ) || [];
      const first = changes[0];
      if (
        changes.length !== 1 ||
        first.tool !== tool.name ||
        first.server !== tool.source_name ||
        !isToolDecision(first.rule.action as Decision)
      )
        throw new Error(
          result.already?.join(' ') ||
            'Describe a single additional rule for this tool.'
        );
      const rule = first.rule;
      this.patch({
        proposed: rule.expression,
        proposalScope,
        action: rule.action as Decision,
        workflow: rule.approval_workflow
          ? this.workflows.find((w) => w.name === rule.approval_workflow)?.id ||
            ''
          : d.workflow,
        checks: result.checks?.map(
          (c) =>
            c.label + ' · ' + c.outcome_text + (c.ok ? '' : ' · unexpected')
        ),
      });
    } catch (error) {
      if (version === this.proposalVersion)
        this.error = (error as Error).message;
    } finally {
      if (version === this.proposalVersion) this.busy = false;
    }
  }

  private get modelRule(): ModelIORule {
    const d = this.draft;
    if (d.target === 'tool') throw new Error('Choose a model target.');
    const expression = this.expression!;
    return {
      id: d.modelId.trim() || 'draft',
      target: d.target,
      enabled: d.enabled,
      description: d.description.trim() || null,
      approval_workflow:
        d.action === 'require_approval' ? this.workflow?.name : null,
      detectors: d.modelMode === 'every' ? {} : d.detectors,
      conditions: [
        {
          action: d.action,
          expression,
          condition_type: conditionTypeFor(expression),
        },
      ],
    };
  }
  private async save(): Promise<void> {
    if (this.saving || this.invalid) return;
    const d = this.draft;
    const expression = this.expression;
    const workflow = d.action === 'require_approval' ? this.workflow : null;
    const description = d.description.trim() || null;
    const completed = new Set<string>();
    this.saving = true;
    this.error = '';
    try {
      if (d.target !== 'tool') {
        await createModelIORule(this.modelRule);
      } else if (isToolDecision(d.action)) {
        for (const tool of this.tools) {
          if (!tool.config_id) {
            const config = await createToolConfiguration({
              tool_name: tool.name,
              upstream_name: tool.upstream_name,
              tool_source: tool.source,
              mcp_server_id: tool.source_id,
            });
            tool.config_id = config.id;
          }
          const payload = {
            action: d.action,
            condition_expression: expression,
            description,
            is_enabled: d.enabled,
            approval_workflow_id: workflow?.id || null,
          };
          if (this.editing) await updateAccessRule(this.editing.id, payload);
          else
            await createAccessRule(tool.config_id!, {
              ...payload,
              priority: null,
              ...(this.anchor
                ? {
                    before_approval_rule_id: this.anchor.id,
                    before_rule_action: this.anchor.action,
                  }
                : {}),
            });
          completed.add(toolKey(tool));
        }
      }
      try {
        sessionStorage.removeItem(this.storageKey);
      } catch {
        /* Storage is optional. */
      }
      showToast(
        completed.size > 1 ? completed.size + ' rules saved.' : 'Rule saved.',
        'success'
      );
      Router.go(this.back);
    } catch (error) {
      this.saving = false;
      if (completed.size) {
        this.patch({ keys: d.keys.filter((k) => !completed.has(k)) });
        this.fetchCalls();
      }
      this.error =
        (completed.size
          ? completed.size + ' saved. Only the remaining tools are selected. '
          : '') + (error as Error).message;
    } finally {
      this.saving = false;
    }
  }

  private get scopeLabel(): string {
    if (this.model) return targets[this.draft.target];
    const tools = this.tools;
    return tools.length > 1
      ? 'Applies to ' + tools.length + ' tools'
      : tools[0]?.name || 'Scope';
  }
  private get whenLabel(): string {
    if (this.problem('when')) return 'Review condition';
    if (this.model)
      return this.draft.modelMode === 'every'
        ? 'Every call'
        : this.draft.modelExpression;
    if (this.draft.mode === 'call') return 'From a past call';
    return this.expression && this.expression !== 'true'
      ? ruleWords(this.expression).replace(/^If /, '')
      : 'Every call';
  }
  private get decisionLabel(): string {
    return this.draft.action === 'require_approval'
      ? 'Ask ' + (this.workflow?.name || 'for approval')
      : ruleActionLabel(this.draft.action);
  }

  private breadcrumbs(): TemplateResult {
    const labels = {
      scope: this.scopeLabel,
      when: this.whenLabel,
      decision: this.decisionLabel,
      check: 'Check',
    };
    const tool = this.tools[0];
    return html`<nav aria-label="Rule steps">
      ${steps.map((step, i) => {
        const active = step === this.step;
        const future = i > this.draft.reached;
        const label =
          future || active
            ? ['Scope', 'When', 'Decision', 'Check'][i]
            : labels[step];
        return html`${i ? html`<sl-icon name="chevron-right"></sl-icon>` : nothing}
          <button
            title=${labels[step]}
            aria-current=${active ? 'step' : nothing}
            data-motion=${!future && !active ? step : nothing}
            ?disabled=${future || active || this.saving}
            @click=${() => this.navigate(step)}
          >
            ${step === 'scope' && !active && !this.model && this.tools.length === 1 ? html`${serverName(tool)} <sl-icon name="chevron-right"></sl-icon>` : nothing}
            ${shortValue(label, 42)}
          </button>`;
      })}
    </nav>`;
  }

  private scope(): TemplateResult {
    const d = this.draft;
    if (this.editing || this.pinned)
      return html`<p>
          ${serverName(this.tools[0])} · <b>${this.scopeLabel}</b>
        </p>
        <p class="help">
          This ${this.editing ? 'saved rule' : 'approval'} belongs to one tool.
        </p>`;
    const servers = new Map(
      this.inventory
        .filter((t) => t.source === 'mcp' && t.source_id)
        .map((t) => [t.source_id!, t.source_name])
    );
    const matching = this.inventory.filter(
      (t) =>
        (!this.server || (t.source_id || t.source) === this.server) &&
        (serverName(t) + ' ' + t.name)
          .toLowerCase()
          .includes(this.search.trim().toLowerCase())
    );
    const selected = new Set(d.keys);
    const writes = classSelection(this.inventory, this.server);
    const unknown = writes.filter(
      (t) => t.read_only_hint !== false && t.destructive_hint !== true
    ).length;
    return html`<div class="options">
        ${(Object.keys(targets) as Target[]).map(
          (target) =>
            html`<button
              aria-pressed=${d.target === target}
              ?disabled=${target === 'tool' ? !this.canTools : !this.canModels}
              @click=${() => this.patch({ target })}
            >
              ${targets[target]}
            </button>`
        )}
      </div>
      ${
        this.model
          ? html`<p>
              Applies to
              ${d.target === 'model.request' ? 'prompts sent to' : 'responses from'}
              all models in this account.
            </p>`
          : html` <div class="filters">
                <label
                  >Find tools<input
                    type="search"
                    placeholder="Search by tool or server"
                    .value=${live(this.search)}
                    @input=${(e: Event) => (this.search = valueOf(e))}
                /></label>
                <label
                  >Server<select
                    aria-label="Server"
                    @change=${(e: Event) => (this.server = valueOf(e))}
                  >
                    <option value="">All servers</option>
                    ${[...servers].map(([id, name]) => html`<option value=${id} ?selected=${this.server === id}>${name}</option>`)}
                    ${['agent', 'builtin'].map((source) => (this.inventory.some((t) => t.source === source) ? html`<option value=${source} ?selected=${this.server === source}>${source === 'agent' ? 'Native tools' : 'Built-in'}</option>` : nothing))}
                  </select></label
                >
              </div>
              ${
                servers.has(this.server)
                  ? html`<button
                        class="link"
                        ?disabled=${!writes.length}
                        @click=${() => this.patch({ keys: [...new Set([...d.keys, ...writes.map(toolKey)])] })}
                      >
                        Select tools that change data on
                        ${servers.get(this.server)} (${writes.length})
                      </button>
                      <p class="help">
                        Current inventory only.
                        ${unknown ? unknown + ' lack a read-only hint and are included for review.' : 'Read-only tools are excluded.'}
                      </p>`
                  : nothing
              }
              <div class="split">
                <b aria-live="polite">${selected.size} selected</b
                ><button class="link" @click=${() => this.patch({ keys: [] })}>
                  Clear selection
                </button>
              </div>
              <button
                class="skip"
                @click=${() => this.renderRoot.querySelector<HTMLElement>('footer .primary')?.focus()}
              >
                Skip tool list
              </button>
              <div class="list">
                ${repeat(
                  matching,
                  toolKey,
                  (t) =>
                    html`<label class="choice"
                      ><input
                        type="checkbox"
                        .checked=${selected.has(toolKey(t))}
                        @change=${() => this.patch({ keys: toggle(d.keys, toolKey(t)) })}
                      />
                      <span>${t.name}</span
                      ><small>${serverName(t)}</small></label
                    >`
                )}
                ${matching.length ? nothing : html`<p>No tools match this search.</p>`}
              </div>`
      } `;
  }

  private modelWhen(): TemplateResult {
    const d = this.draft;
    return html`<div class="options">
        ${(['every', 'conditions'] as const).map(
          (modelMode) =>
            html` <button
              aria-pressed=${d.modelMode === modelMode}
              @click=${() => this.patch({ modelMode })}
            >
              ${modes[modelMode]}
            </button>`
        )}
      </div>
      ${
        d.modelMode === 'conditions'
          ? html`
              <p>Start from a detector or enter an expression.</p>
              <div class="chips">
                ${MODEL_IO_PRESETS.filter((p) => p.target === d.target).map(
                  (p) =>
                    html` <button
                      @click=${() =>
                        this.patch({
                          modelExpression: p.expression,
                          detectors: {
                            ...(p.detectPii ? { pii: true } : {}),
                            ...(p.detectInjection ? { injection: true } : {}),
                            ...(p.detectModeration ? { moderation: true } : {}),
                          },
                          modelId: d.modelId || p.id,
                          action: p.action,
                        })}
                    >
                      ${p.label}
                    </button>`
                )}
              </div>
              <label
                >Condition<textarea
                  .value=${live(d.modelExpression)}
                  @input=${(e: Event) => this.patch({ modelExpression: valueOf(e) })}
                ></textarea>
              </label>
              ${(['pii', 'injection', 'moderation'] as const).map((name) => html`<label class="choice"><input type="checkbox" .checked=${!!d.detectors[name]} @change=${() => this.patch({ detectors: { ...d.detectors, [name]: !d.detectors[name] } })} />${name === 'pii' ? 'Personal data' : name === 'injection' ? 'Prompt injection' : 'Moderation'}</label>`)}
            `
          : nothing
      }`;
  }
  private past(): TemplateResult {
    const tool = this.tools[0];
    if (!tool || this.tools.length !== 1)
      return html`<p>Choose one tool to start from a call.</p>`;
    const calls = this.samples(tool);
    const d = this.draft;
    if (!calls.length)
      return html`<p>
        ${this.callErrors.get(toolKey(tool)) || (this.calls.has(toolKey(tool)) ? 'No recent calls with retained arguments.' : 'Loading calls…')}
      </p>`;
    return html`<label
        >Recorded call<select
          @change=${(e: Event) => {
            const call = calls.find((c) => c.event_id === valueOf(e));
            this.patch({
              callId: call?.event_id || undefined,
              fields: Object.keys(call?.arguments || {}),
            });
          }}
        >
          <option value="">Choose a call</option>
          ${calls.map((call, i) => html`<option value=${call.event_id || ''} ?selected=${call === this.call}>${call === this.pinned ? 'Approval call' : i + 1 + ' · ' + (call.called_at ? new Date(call.called_at).toLocaleString() : 'Recorded call') + ' · ' + shortValue(JSON.stringify(call.arguments), 48)}</option>`)}
        </select></label
      >
      ${
        this.call
          ? html`<p>Match these arguments exactly</p>
              ${Object.entries(this.call.arguments).map(
                ([field, value]) =>
                  html`<label class="argument"
                    ><input
                      type="checkbox"
                      .checked=${d.fields.includes(field)}
                      @change=${() => this.patch({ fields: toggle(d.fields, field) })}
                    />
                    <span
                      ><b>${field}</b>
                      ${typeof value === 'string' ? html`<small>${value.length.toLocaleString()} characters</small>` : nothing}
                      <pre tabindex="0">${JSON.stringify(value, null, 2)}</pre>
                    </span></label
                  >`
              )}`
          : nothing
      }`;
  }

  private when(): TemplateResult {
    if (this.model) return this.modelWhen();
    const d = this.draft;
    const code = this.tools.find((t) => t.free_form_code);
    const available = (Object.keys(modes) as Mode[]).filter(
      (mode) =>
        !code ||
        this.editing ||
        mode === 'every' ||
        (mode === 'call' && this.pinned)
    );
    return html`<div class="options">
        ${available.map(
          (mode) =>
            html`<button
              aria-pressed=${d.mode === mode}
              ?disabled=${mode === 'call' && this.tools.length !== 1}
              @click=${() => {
                this.patch({ mode });
                if (mode === 'conditions' && !d.rows.length) this.addRow();
              }}
            >
              ${modes[mode]}
            </button>`
        )}
      </div>
      ${
        code
          ? html`<p class="help">${CODE_RULE_GUIDANCE}</p>
              ${
                code.source_id && !this.editing && this.tools.length === 1
                  ? html`<h3>Code inspection presets</h3>
                      <code-rule-presets
                        .serverId=${code.source_id}
                        .toolName=${code.name}
                        @code-rules-added=${() => Router.go(this.back)}
                      ></code-rule-presets>`
                  : nothing
              }`
          : nothing
      }
      ${
        d.mode === 'conditions'
          ? html`
              ${
                d.rows.length > 1
                  ? html`<label
                      >Match<select
                        @change=${(e: Event) => this.patch({ join: valueOf(e) as 'AND' | 'OR' })}
                      >
                        <option value="AND">All conditions</option>
                        <option value="OR" ?selected=${d.join === 'OR'}>
                          Any condition
                        </option>
                      </select></label
                    >`
                  : nothing
              }
              ${d.rows.map((r, i) => this.row(r, i))}
              <button class="link" @click=${() => this.addRow()}>
                + Add condition
              </button>
              ${!this.paths.length ? html`<p>No shared arguments. Choose Expression to write a custom condition.</p>` : nothing}
            `
          : d.mode === 'call'
            ? this.past()
            : d.mode === 'words'
              ? html`
                  <label
                    >Describe the rule<textarea
                      rows="3"
                      placeholder="What should happen, and when?"
                      .value=${live(d.words)}
                      @input=${(e: Event) => this.patch({ words: valueOf(e), proposed: undefined, checks: [] })}
                    ></textarea>
                  </label>
                  <button
                    @click=${this.propose}
                    ?disabled=${this.busy || !d.words.trim()}
                  >
                    ${this.busy ? 'Checking…' : 'Draft and check'}
                  </button>
                  ${
                    d.proposed !== undefined
                      ? html`<p>
                            ${ruleWords(d.proposed)} → ${this.decisionLabel}
                          </p>
                          ${d.checks?.map((c) => html`<p class="help">${c}</p>`)}`
                      : nothing
                  }
                `
              : d.mode === 'expression'
                ? html`<label
                    >Expression<textarea
                      rows="4"
                      .value=${live(d.expression)}
                      @input=${(e: Event) => this.patch({ expression: valueOf(e) })}
                    ></textarea>
                  </label>`
                : html`<p class="help">
                    This rule applies to every call that reaches it.
                  </p>`
      }`;
  }
  private decision(): TemplateResult {
    const d = this.draft;
    const actions: Decision[] = ['allow', 'require_approval', 'deny'];
    if (this.model) actions.push('notify', 'redact');
    const facts = this.workflow && this.workflowFacts(this.workflow);
    return html`<div class="options decisions">
        ${actions.map(
          (action) =>
            html` <button
              class=${action}
              aria-pressed=${d.action === action}
              @click=${() => this.patch({ action })}
            >
              <sl-icon name=${ruleActionMeta(action).icon}></sl-icon>
              ${action === 'require_approval' ? 'Ask' : ruleActionLabel(action)}
            </button>`
        )}
      </div>
      <p>${ruleActionMeta(d.action).description}</p>
      ${
        d.action === 'require_approval'
          ? html`<label
                >Who decides?<select
                  @change=${(e: Event) => this.patch({ workflow: valueOf(e) })}
                >
                  <option value="">Choose a workflow</option>
                  ${this.workflows.map((w) => html`<option value=${w.id} ?selected=${w.id === d.workflow}>${w.name}</option>`)}
                </select></label
              >
              ${facts ? html`<p class="help">${facts.people} · ${facts.channel} · ${facts.limit}</p>` : html`<a href="/console/tools?tab=workflows" target="_blank" rel="noopener">Manage workflows ↗</a>`}`
          : nothing
      }`;
  }
  private check(): TemplateResult {
    const d = this.draft;
    return html`<div class="summary">
        ${(['scope', 'when', 'decision'] as const).map(
          (s, i) =>
            html` <button @click=${() => this.navigate(s)}>
              <small>${['Scope', 'When', 'Decision'][i]}</small>
              <span
                >${[this.scopeLabel, this.whenLabel, this.decisionLabel][i]}</span
              ><sl-icon name="pencil"></sl-icon>
            </button>`
        )}
      </div>
      ${
        this.model
          ? html`<label
              >Rule ID<input
                .value=${live(d.modelId)}
                @input=${(e: Event) => this.patch({ modelId: valueOf(e) })}
            /></label>`
          : this.tools.length > 1
            ? html` <details>
                  <summary>Review all ${this.tools.length} tools</summary>
                  <div class="list">
                    ${this.tools.map((t) => html`<p>${serverName(t)} · ${t.name}</p>`)}
                  </div>
                </details>
                <p class="help">
                  Saves one independent rule per selected tool, in sequence. New
                  tools will not be added automatically.
                </p>`
            : nothing
      }
      ${
        !this.problem('when') && this.expression
          ? html`<details>
              <summary>Exact condition</summary>
              <pre tabindex="0">${this.expression}</pre>
            </details>`
          : nothing
      }
      <label
        >Description (optional)<textarea
          rows="2"
          .value=${live(d.description)}
          @input=${(e: Event) => this.patch({ description: valueOf(e) })}
        ></textarea>
      </label>
      <label class="choice"
        ><input
          type="checkbox"
          .checked=${d.enabled}
          @change=${() => this.patch({ enabled: !d.enabled })}
        />Enabled</label
      >`;
  }
  private effect(tool: Tool): TemplateResult {
    const d = this.draft;
    if (!isToolDecision(d.action)) return html``;
    const expression = this.expression;
    const rule = {
      id: this.editing?.id || 'draft-1',
      priority: 0,
      description: d.description,
      action: d.action,
      condition_expression: expression,
      condition_type:
        this.editing && this.editing.condition_expression === expression
          ? this.editing.condition_type
          : 'auto',
      is_enabled: d.enabled,
      approval_workflow_id: d.action === 'require_approval' ? d.workflow : null,
    };
    const stored = [...(tool.access_rules || [])].sort(
      (a, b) => a.priority - b.priority || a.id.localeCompare(b.id)
    );
    const order = stored.filter((r) => r.id !== rule.id);
    const index = stored.findIndex(
      (r) => r.id === (this.anchor || this.editing)?.id
    );
    const ladder = [
      ...order.slice(0, index < 0 ? order.length : index),
      rule,
      ...(index < 0 ? [] : order.slice(index)),
    ].map((r, priority) => ({ ...r, priority }));
    const key = toolKey(tool);
    const samples = this.samples(tool);
    return html`<section class="effect">
      ${this.tools.length > 1 ? html`<h3>${serverName(tool)} · ${tool.name}</h3>` : nothing}
      <rule-call-preview
        .grouped=${this.tools.length > 1}
        .toolName=${tool.name}
        .server=${apiServer(tool)}
        .source=${tool.source}
        .configId=${tool.config_id || ''}
        .ruleId=${this.editing?.id || ''}
        .beforeId=${this.anchor?.id || ''}
        .draft=${{ action: rule.action, condition_expression: expression, condition_type: rule.condition_type, is_enabled: d.enabled }}
        .rules=${stored}
        .calls=${samples}
        .unavailable=${samples.length ? '' : this.callErrors.get(key) || (this.calls.has(key) ? '' : 'Loading recorded calls…')}
      >
        <tool-rule-ladder
          readOnly
          .previewId=${rule.id}
          .tool=${{ ...tool, access_rules: ladder }}
          .workflows=${this.workflows}
          .mcpDefault=${this.mcpDefault}
          .nativeDefault=${this.nativeDefault}
        ></tool-rule-ladder
      ></rule-call-preview>
      ${order.some((r, i) => i < (index < 0 ? order.length : index) && r.is_enabled && (!r.condition_expression || r.condition_expression === 'true')) ? html`<p class="warning">An earlier rule already matches every call.</p>` : nothing}
    </section>`;
  }
  private preview(): TemplateResult {
    const d = this.draft;
    const count = this.tools.length;
    const subject = this.model
      ? this.scopeLabel.toLowerCase()
      : count > 1
        ? 'calls to these ' + count + ' tools'
        : 'calls to ' + this.scopeLabel;
    const invalid = this.invalid;
    if (invalid && invalid !== 'check')
      return html`<aside>
        <h3>Rule in words</h3>
        <p>${this.problem(invalid)}</p>
      </aside>`;
    const condition =
      this.whenLabel === 'Every call'
        ? ''
        : d.mode === 'call' && !this.model
          ? ' matching the selected arguments'
          : ' when ' + this.whenLabel;
    return html`<aside>
      <h3>Rule in words</h3>
      <p class="sentence">
        ${!d.enabled ? 'This rule is disabled. ' : nothing}<b class=${d.action}
          >${this.decisionLabel}</b
        >${d.action === 'require_approval' ? ' to approve ' : d.action === 'notify' ? ' policy owners about ' : ' '}${subject}${condition}.
      </p>
      ${
        this.model
          ? html`<h3>Model policy</h3>
              <p>
                Checks ${this.scopeLabel.toLowerCase()} across all models.
                Recorded tool calls do not apply.
              </p>
              <p>
                ${this.models.filter((m) => m.target === d.target).length}
                existing rules for this target.
              </p>
              <policy-simulator
                .draftModel=${this.modelRule}
              ></policy-simulator>`
          : html`${count > 1 ? html`<h3>Effect on recent calls</h3>` : nothing}
            ${
              count > 3
                ? html`<div class="split">
                    <button
                      ?disabled=${!this.groupPage}
                      @click=${() => {
                        this.groupPage--;
                        this.fetchCalls();
                      }}
                    >
                      Previous
                    </button>
                    ${this.groupPage * 3 + 1}–${Math.min(count, this.groupPage * 3 + 3)}
                    of ${count}
                    <button
                      ?disabled=${(this.groupPage + 1) * 3 >= count}
                      @click=${() => {
                        this.groupPage++;
                        this.fetchCalls();
                      }}
                    >
                      Next
                    </button>
                  </div>`
                : nothing
            }
            ${repeat(this.groups, toolKey, (tool) => this.effect(tool))}`
      }
    </aside>`;
  }

  render() {
    const d = this.draft;
    const active = this.step;
    const showPreview =
      active === 'decision' || active === 'check' || d.reached === 3;
    const invalid = this.invalid;
    const back = html`<a class="back" href=${this.back}
      ><sl-icon name="arrow-left"></sl-icon
      >${this.back.startsWith('/console/policies') ? 'Policies' : this.pinned ? 'Approvals' : 'Tools'}</a
    >`;
    if (!this.ready)
      return html`<main>
        ${back}
        <p role="status">${this.error || 'Opening rule…'}</p>
      </main>`;
    return html`<main data-motion="page" class=${showPreview ? 'wide' : ''}>
      <header>
        ${back}<small
          >${this.editing ? 'Edit rule' : 'New rule'} ·
          ${steps.indexOf(active) + 1} of 4</small
        >
      </header>
      ${this.breadcrumbs()}
      <div class="layout">
        <section class="editor">
          <h2 tabindex="-1" data-motion=${active}>${titles[active]}</h2>
          <fieldset ?disabled=${this.saving}>
            ${active === 'scope' ? this.scope() : active === 'when' ? this.when() : active === 'decision' ? this.decision() : this.check()}
          </fieldset>
          ${this.storageWarning ? html`<p role="status">${this.storageWarning}</p>` : nothing}
          ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
          ${invalid && steps.indexOf(invalid) < steps.indexOf(active) ? html`<button class="link" @click=${() => this.navigate(invalid)}>${this.problem(invalid)} Review ${invalid}</button>` : nothing}
          <footer>
            <button
              class="link"
              ?disabled=${this.saving}
              @click=${() => Router.go(this.back)}
            >
              Cancel
            </button>
            <button
              class="primary"
              ?disabled=${this.busy || this.saving}
              @click=${this.next}
            >
              ${this.saving ? 'Saving…' : active === 'check' ? (!this.model && this.tools.length > 1 ? 'Save ' + this.tools.length + ' rules' : 'Save rule') : active === 'decision' ? 'Check rule' : 'Continue'}
              ${active === 'check' ? nothing : html`<sl-icon name="arrow-right"></sl-icon>`}
            </button>
          </footer>
        </section>
        ${showPreview ? this.preview() : nothing}
      </div>
    </main>`;
  }
}
